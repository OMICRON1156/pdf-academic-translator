"""Clean raw OCR pages into canonical cleaned.json with optional OpenCC Traditional-to-Simplified conversion."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pymupdf

from ..state import BookWorkspace, atomic_write_json, atomic_write_text

KEEP_LABELS = {
    "text",
    "paragraph_title",
    "doc_title",
    "footnote",
    "abstract",
    "reference_content",
    "references",
    "toc",
    "table_of_contents",
    "contents",
    "content",
    "figure_caption",
    "image_caption",
    "figure_title",
    "table_caption",
    "table_title",
    "chart_caption",
    "chart_title",
    "vertical_text",
}
PAGE_NUMBER_LABELS = {"number"}
DEFAULT_PAGE_SIZE = [595.0, 842.0]


def normalize_page_number(raw: str | None) -> str | None:
    s = (raw or "").strip()
    if not s:
        return None
    if re.fullmatch(r"[0-9]+", s):
        return str(int(s))
    m = re.fullmatch(r"[ivxlcdm]+", s, re.IGNORECASE)
    if m:
        return m.group(0).lower()
    return None


def clean_text(text: str | None, converter: Any = None) -> str:
    s = (text or "").replace("\u00ad", "").strip()
    s = re.sub(r"^#{1,6}\s*", "", s)
    if converter is not None:
        s = converter.convert(s)
    return s.strip()


def parse_page_size(text: str) -> list[float]:
    try:
        w, h = text.lower().split("x")
        return [round(float(w), 2), round(float(h), 2)]
    except Exception as exc:
        raise ValueError("页面尺寸格式应为 宽x高，例如 595x842") from exc


def read_pdf_sizes(pdf_path: str | Path) -> list[list[float]]:
    doc = pymupdf.open(str(pdf_path))
    try:
        return [[round(float(p.rect.width), 2), round(float(p.rect.height), 2)] for p in doc]
    finally:
        doc.close()


def clean_page(
    page: dict[str, Any],
    page_index: int,
    page_size: list[float],
    converter: Any = None,
) -> tuple[dict[str, Any], int, dict[str, int]]:
    blocks: list[dict[str, Any]] = []
    printed: str | None = None
    consumed = 0
    dropped: dict[str, int] = {}

    pruned = page.get("prunedResult") if isinstance(page.get("prunedResult"), dict) else {}
    raw_blocks = pruned.get("parsing_res_list") or []
    for blk in raw_blocks:
        if not isinstance(blk, dict):
            continue
        label = str(blk.get("block_label") or "").strip()
        text = clean_text(blk.get("block_content", ""), converter)
        if label in PAGE_NUMBER_LABELS:
            if printed is None:
                printed = normalize_page_number(text)
            consumed += 1
            continue
        if label not in KEEP_LABELS:
            dropped[label or "unknown"] = dropped.get(label or "unknown", 0) + 1
            continue
        if not text:
            dropped["empty"] = dropped.get("empty", 0) + 1
            continue
        blk_id = blk.get("block_id")
        blocks.append({
            "id": blk_id if blk_id is not None else f"auto_{len(blocks)}",
            "label": label,
            "order": blk.get("block_order"),
            "bbox": blk.get("block_bbox"),
            "text": text,
        })

    # Ensure unique block ids within the page (some OCR outputs repeat None or duplicate ids)
    seen_ids: set[str] = set()
    for idx, blk in enumerate(blocks):
        key = str(blk["id"])
        if key in seen_ids:
            blk["id"] = f"{key}_dup{idx}"
        seen_ids.add(str(blk["id"]))

    blocks.sort(key=lambda b: (b["order"] is None, b["order"] if b["order"] is not None else 0))
    return (
        {
            "page_index": page_index,
            "printed_page": printed,
            "size_pt": page_size,
            "blocks": blocks,
        },
        consumed,
        dropped,
    )


def clean_raw_pages(
    *,
    raw_pages: list[dict[str, Any]],
    source_name: str,
    pdf_path: str | Path | None = None,
    fallback_pagesize: str = "595x842",
    simplify: bool = False,
    page_offset: int = 0,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Clean raw OCR pages into canonical cleaned dict + structured report."""
    pdf_sizes = read_pdf_sizes(pdf_path) if pdf_path and Path(pdf_path).is_file() else None
    fallback_size = parse_page_size(fallback_pagesize)

    converter = None
    if simplify:
        from opencc import OpenCC
        converter = OpenCC("t2s")

    pages: list[dict[str, Any]] = []
    kept_total: dict[str, int] = {}
    dropped_total: dict[str, int] = {}
    consumed_total = 0
    blank_pages: list[int] = []
    unnumbered_pages: list[int] = []
    warnings: list[str] = []

    if pdf_sizes is not None and page_offset == 0 and len(pdf_sizes) != len(raw_pages):
        warnings.append(f"PDF 页数 ({len(pdf_sizes)}) 与识别页数 ({len(raw_pages)}) 不一致")

    for idx, page in enumerate(raw_pages):
        abs_idx = page_offset + idx
        if pdf_sizes and abs_idx < len(pdf_sizes):
            size = pdf_sizes[abs_idx]
        else:
            pruned = page.get("prunedResult") if isinstance(page.get("prunedResult"), dict) else {}
            w, h = pruned.get("width"), pruned.get("height")
            size = [round(float(w), 2), round(float(h), 2)] if (w and h) else fallback_size

        cleaned_pg, consumed, dropped = clean_page(page, abs_idx, size, converter)
        pages.append(cleaned_pg)
        consumed_total += consumed
        for label, count in dropped.items():
            dropped_total[label] = dropped_total.get(label, 0) + count
        for blk in cleaned_pg["blocks"]:
            kept_total[blk["label"]] = kept_total.get(blk["label"], 0) + 1
        if not cleaned_pg["blocks"]:
            blank_pages.append(abs_idx + 1)
        if cleaned_pg["printed_page"] is None:
            unnumbered_pages.append(abs_idx + 1)

    cleaned_doc = {
        "source": source_name,
        "page_count": len(pages),
        "simplified": simplify,
        "pages": pages,
    }
    report = {
        "source": source_name,
        "page_count": len(pages),
        "simplified": simplify,
        "kept_blocks": kept_total,
        "total_kept_blocks": sum(kept_total.values()),
        "page_number_blocks": consumed_total,
        "dropped_blocks": dropped_total,
        "blank_pages_count": len(blank_pages),
        "blank_pages_sample": blank_pages[:30],
        "unnumbered_pages_count": len(unnumbered_pages),
        "warnings": warnings,
    }
    return cleaned_doc, report


def save_cleaned_to_workspace(
    workspace: BookWorkspace,
    cleaned_doc: dict[str, Any],
    report: dict[str, Any],
) -> dict[str, Any]:
    workspace.ensure_dirs()
    atomic_write_json(workspace.cleaned_json, cleaned_doc)
    lines = [
        f"书名：{report['source']}",
        f"总页数：{report['page_count']}",
        f"繁转简：{'是' if report.get('simplified') else '否'}",
        f"保留块总数：{report['total_kept_blocks']}，分布：{report['kept_blocks']}",
        f"页码块数：{report['page_number_blocks']}",
        f"丢弃块数：{report['dropped_blocks']}",
        f"空白页数：{report['blank_pages_count']}（示例：{report['blank_pages_sample']}）",
        f"无印刷页码页数：{report['unnumbered_pages_count']}",
    ]
    if report.get("warnings"):
        lines.append("警告：" + "；".join(report["warnings"]))
    report_path = workspace.cleaned_dir / "clean_report.txt"
    atomic_write_text(report_path, "\n".join(lines) + "\n")
    workspace.update_state(
        stage="cleaned",
        page_count=cleaned_doc["page_count"],
        simplified=bool(cleaned_doc.get("simplified")),
        cleaned_json=str(workspace.cleaned_json),
    )
    return {
        "cleaned_json": str(workspace.cleaned_json),
        "report_path": str(report_path),
        "report": report,
    }
