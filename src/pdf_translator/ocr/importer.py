"""Auto-detect and import existing OCR results (PaddleOCR Web JSON, API JSONL, unSCAN JSON, or cleaned JSON)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def _ocr_results_to_parsing_list(pruned: dict[str, Any]) -> list[dict[str, Any]]:
    """Fallback converter when OCR payload only has rec_texts/rec_boxes instead of parsing_res_list."""
    if isinstance(pruned.get("parsing_res_list"), list):
        return pruned["parsing_res_list"]

    rec_texts = pruned.get("rec_texts")
    if not isinstance(rec_texts, list):
        return []
    rec_boxes = pruned.get("rec_boxes") or pruned.get("dt_polys") or []
    items: list[dict[str, Any]] = []
    for idx, text in enumerate(rec_texts):
        s = str(text or "").strip()
        if not s:
            continue
        bbox = None
        if idx < len(rec_boxes):
            box = rec_boxes[idx]
            if isinstance(box, list) and len(box) == 4 and all(isinstance(v, (int, float)) for v in box):
                bbox = [float(v) for v in box]
            elif isinstance(box, list) and box and isinstance(box[0], list):
                xs = [float(pt[0]) for pt in box if len(pt) >= 2]
                ys = [float(pt[1]) for pt in box if len(pt) >= 2]
                if xs and ys:
                    bbox = [min(xs), min(ys), max(xs), max(ys)]
        items.append({
            "block_id": idx,
            "block_label": "text",
            "block_order": idx,
            "block_bbox": bbox,
            "block_content": s,
        })
    return items


def _normalize_raw_page(page_obj: dict[str, Any]) -> dict[str, Any]:
    pruned = page_obj.get("prunedResult")
    if not isinstance(pruned, dict):
        pruned = {}
    if "parsing_res_list" not in pruned:
        parsing_list = _ocr_results_to_parsing_list(pruned)
        pruned = dict(pruned)
        pruned["parsing_res_list"] = parsing_list
    return {
        "prunedResult": pruned,
        "markdown": page_obj.get("markdown"),
    }


def _extract_pages_from_jsonl_lines(lines: list[str]) -> list[dict[str, Any]]:
    pages: list[dict[str, Any]] = []
    for line in lines:
        s = line.strip()
        if not s:
            continue
        obj = json.loads(s)
        if not isinstance(obj, dict):
            continue
        result = obj.get("result") if isinstance(obj.get("result"), dict) else obj
        raw_list = result.get("layoutParsingResults")
        if raw_list is None:
            raw_list = result.get("ocrResults")
        if isinstance(raw_list, list):
            for page_obj in raw_list:
                if isinstance(page_obj, dict):
                    pages.append(_normalize_raw_page(page_obj))
        elif "prunedResult" in obj:
            pages.append(_normalize_raw_page(obj))
    return pages


def import_ocr_sources(paths: list[str | Path]) -> tuple[list[dict[str, Any]] | dict[str, Any], str]:
    """Import one or more OCR JSON/JSONL files or a directory of segment JSONLs.

    Returns:
      - (raw_pages_list, format_name) where raw_pages_list is compatible with cleaner.clean_raw_pages
      - OR (cleaned_dict, "cleaned_json") if a single already-cleaned JSON was supplied.
    """
    resolved_files: list[Path] = []
    for raw_p in paths:
        p = Path(raw_p).expanduser().resolve()
        if p.is_dir():
            jsonl_files = sorted(f for f in p.iterdir() if f.is_file() and f.suffix.lower() == ".jsonl")
            if not jsonl_files:
                raise FileNotFoundError(f"目录中未找到 .jsonl 识别分段文件: {p}")
            resolved_files.extend(jsonl_files)
        elif p.is_file():
            resolved_files.append(p)
        else:
            raise FileNotFoundError(f"未找到 OCR 输入文件: {p}")

    if not resolved_files:
        raise ValueError("未提供任何 OCR 输入文件。")

    all_pages: list[dict[str, Any]] = []
    detected_formats: set[str] = set()

    for fpath in resolved_files:
        text = fpath.read_text(encoding="utf-8-sig")
        if fpath.suffix.lower() == ".jsonl":
            pages = _extract_pages_from_jsonl_lines(text.splitlines())
            if not pages:
                raise ValueError(f"JSONL 文件未解析出任何页面: {fpath}")
            all_pages.extend(pages)
            detected_formats.add("paddle_jsonl")
            continue

        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            # Some .json files are actually newline-delimited JSONL
            pages = _extract_pages_from_jsonl_lines(text.splitlines())
            if not pages:
                raise ValueError(f"无法解析为有效 JSON 或 JSONL: {fpath}")
            all_pages.extend(pages)
            detected_formats.add("paddle_jsonl")
            continue

        if isinstance(data, list):
            if not data:
                raise ValueError(f"JSON 页面数组为空: {fpath}")
            first = data[0]
            if isinstance(first, dict) and "prunedResult" in first:
                # Could be PaddleOCR Web JSON or unSCAN page list
                fmt = "unscan_json" if "engine" in first or "page_index" in first else "paddle_web_json"
                detected_formats.add(fmt)
                sorted_items = (
                    sorted(data, key=lambda x: x.get("page_index", 0))
                    if all(isinstance(x, dict) and isinstance(x.get("page_index"), int) for x in data)
                    else data
                )
                all_pages.extend(_normalize_raw_page(item) for item in sorted_items if isinstance(item, dict))
            elif isinstance(first, dict) and "blocks" in first:
                # List of already-cleaned pages
                detected_formats.add("cleaned_pages_list")
                if len(resolved_files) == 1:
                    return (
                        {"source": fpath.stem, "page_count": len(data), "pages": data},
                        "cleaned_json",
                    )
                raise ValueError("不支持混合导入已清理页面数组与其他格式，请单独提供。")
            else:
                raise ValueError(f"未识别的 JSON 数组页面结构: {fpath}")
        elif isinstance(data, dict):
            # Case A: Already cleaned JSON {source, page_count, pages: [{page_index, blocks}]}
            if (
                isinstance(data.get("pages"), list)
                and data["pages"]
                and isinstance(data["pages"][0], dict)
                and "blocks" in data["pages"][0]
            ):
                if len(resolved_files) == 1:
                    return data, "cleaned_json"
                raise ValueError("已清理 JSON 不支持与多个文件混导，请先合并或单文件导入。")

            # Case B: unSCAN cache/export JSON {pages: [{page_index, prunedResult, ...}]}
            if isinstance(data.get("pages"), list) and data["pages"]:
                pages_list = data["pages"]
                if isinstance(pages_list[0], dict) and "prunedResult" in pages_list[0]:
                    sorted_items = (
                        sorted(pages_list, key=lambda x: x.get("page_index", 0))
                        if all(isinstance(x, dict) and isinstance(x.get("page_index"), int) for x in pages_list)
                        else pages_list
                    )
                    all_pages.extend(_normalize_raw_page(item) for item in sorted_items if isinstance(item, dict))
                    detected_formats.add("unscan_json")
                    continue

            # Case C: Single PaddleOCR API response JSON {result: {layoutParsingResults: [...]}}
            result_obj = data.get("result") if isinstance(data.get("result"), dict) else data
            raw_list = result_obj.get("layoutParsingResults") or result_obj.get("ocrResults")
            if isinstance(raw_list, list) and raw_list:
                all_pages.extend(_normalize_raw_page(item) for item in raw_list if isinstance(item, dict))
                detected_formats.add("paddle_api_json")
                continue

            raise ValueError(f"未识别的 OCR JSON 对象结构: {fpath}")
        else:
            raise ValueError(f"JSON 顶层类型不受支持: {type(data).__name__}")

    fmt_label = "+".join(sorted(detected_formats)) if detected_formats else "unknown"
    return all_pages, fmt_label
