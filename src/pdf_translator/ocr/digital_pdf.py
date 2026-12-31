"""Native digital PDF text-layer probe and optional direct layout extraction (zero OCR cost)."""

from __future__ import annotations

import re
import statistics
from pathlib import Path
from typing import Any

import pymupdf

_PAGE_NUM_RE = re.compile(r"^(?:[0-9]{1,5}|[ivxlcdmIVXLCDM]{1,10}|[-—–]\s*[0-9]{1,5}\s*[-—–])$")


def _garbled_ratio(text: str) -> float:
    if not text:
        return 0.0
    bad = 0
    total = 0
    for ch in text:
        if ch.isspace():
            continue
        total += 1
        code = ord(ch)
        if ch == "\ufffd" or (0xE000 <= code <= 0xF8FF) or (code < 0x20):
            bad += 1
    return (bad / total) if total else 0.0


def probe_pdf(pdf_path: str | Path, sample_limit: int = 20) -> dict[str, Any]:
    """Inspect a PDF's page count, embedded TOC, dimensions, and selectable text layer quality."""
    p = Path(pdf_path).expanduser().resolve()
    if not p.is_file():
        raise FileNotFoundError(f"未找到 PDF 文件: {p}")

    doc = pymupdf.open(str(p))
    try:
        total_pages = doc.page_count
        file_size = p.stat().st_size
        toc = doc.get_toc() or []

        if total_pages == 0:
            return {
                "path": str(p),
                "size_bytes": file_size,
                "page_count": 0,
                "is_digital_clean": False,
                "recommended_source": "cloud_ocr",
                "embedded_toc_count": 0,
            }

        step = max(1, total_pages // sample_limit)
        sample_indices = list(range(0, total_pages, step))[:sample_limit]
        non_empty_pages = 0
        total_chars = 0
        garbled_ratios: list[float] = []
        fullpage_image_pages = 0

        for idx in sample_indices:
            page = doc[idx]
            text = (page.get_text("text") or "").strip()
            chars = len(re.sub(r"\s+", "", text))
            total_chars += chars
            if chars >= 40:
                non_empty_pages += 1
                garbled_ratios.append(_garbled_ratio(text))

            # Check whether page is dominated by a single scanned image
            page_area = max(1.0, page.rect.width * page.rect.height)
            img_info = page.get_image_info()
            if img_info:
                max_cov = 0.0
                for info in img_info:
                    bbox = info.get("bbox")
                    if bbox and len(bbox) == 4:
                        area = max(0.0, (bbox[2] - bbox[0]) * (bbox[3] - bbox[1]))
                        max_cov = max(max_cov, area / page_area)
                if max_cov >= 0.70:
                    fullpage_image_pages += 1

        sampled = len(sample_indices)
        non_empty_ratio = non_empty_pages / sampled
        avg_chars = total_chars / sampled
        avg_garbled = statistics.mean(garbled_ratios) if garbled_ratios else 0.0
        scanned_image_ratio = fullpage_image_pages / sampled

        is_digital_clean = (
            non_empty_ratio >= 0.80
            and avg_chars >= 180
            and avg_garbled < 0.02
            and scanned_image_ratio < 0.50
        )

        toc_preview = [
            {"level": int(lv), "title": str(title).strip(), "page": int(pg)}
            for lv, title, pg in toc[:30]
            if str(title).strip()
        ]

        return {
            "path": str(p),
            "size_bytes": file_size,
            "page_count": total_pages,
            "sampled_pages": sampled,
            "non_empty_text_ratio": round(non_empty_ratio, 3),
            "avg_chars_per_page": round(avg_chars, 1),
            "garbled_ratio": round(avg_garbled, 4),
            "scanned_image_ratio": round(scanned_image_ratio, 3),
            "is_digital_clean": is_digital_clean,
            "recommended_source": "digital_or_ocr" if is_digital_clean else "cloud_ocr",
            "embedded_toc_count": len(toc),
            "embedded_toc_preview": toc_preview,
        }
    finally:
        doc.close()


def extract_embedded_toc(pdf_path: str | Path) -> list[dict[str, Any]]:
    """Return embedded PDF bookmarks as normalized [{level, title, page}] list."""
    p = Path(pdf_path).expanduser().resolve()
    if not p.is_file():
        return []
    doc = pymupdf.open(str(p))
    try:
        out: list[dict[str, Any]] = []
        for lv, title, pg in doc.get_toc() or []:
            t = str(title or "").strip()
            if t and isinstance(pg, int) and pg >= 1:
                out.append({"level": int(lv), "title": t, "page": int(pg)})
        return out
    finally:
        doc.close()


def _join_block_lines(lines: list[dict[str, Any]]) -> tuple[str, float, bool]:
    """Join spans inside a PyMuPDF text block, returning (text, weighted_size, mostly_bold)."""
    line_texts: list[str] = []
    size_weights: list[tuple[float, int]] = []
    bold_chars = 0
    total_chars = 0

    for line in lines:
        parts: list[str] = []
        for span in line.get("spans", []):
            txt = span.get("text") or ""
            if not txt:
                continue
            parts.append(txt)
            n = len(txt.strip())
            if n:
                sz = float(span.get("size") or 10.0)
                size_weights.append((sz, n))
                flags = int(span.get("flags") or 0)
                font_name = str(span.get("font") or "").lower()
                if (flags & 16) or "bold" in font_name or "heavy" in font_name:
                    bold_chars += n
                total_chars += n
        joined_line = "".join(parts).strip()
        if joined_line:
            line_texts.append(joined_line)

    out = ""
    for ln in line_texts:
        ln = ln.replace("\u00ad", "")
        if not out:
            out = ln
        elif out.endswith("-") and re.match(r"^[a-z]", ln):
            out = out[:-1] + ln
        else:
            out += " " + ln
    out = re.sub(r"\s{2,}", " ", out).strip()

    if size_weights:
        weighted_size = sum(sz * w for sz, w in size_weights) / max(1, sum(w for _, w in size_weights))
    else:
        weighted_size = 10.0
    mostly_bold = total_chars > 0 and (bold_chars / total_chars) >= 0.70
    return out, weighted_size, mostly_bold


def extract_digital_pages(
    pdf_path: str | Path,
    *,
    start_page: int = 1,
    end_page: int = 0,
) -> list[dict[str, Any]]:
    """Extract structured blocks from a clean digital PDF into PaddleOCR-compatible raw pages."""
    p = Path(pdf_path).expanduser().resolve()
    doc = pymupdf.open(str(p))
    try:
        total = doc.page_count
        s = max(1, start_page)
        e = end_page if 0 < end_page <= total else total
        if s > e:
            raise ValueError(f"页码范围无效: {s}-{e}（共 {total} 页）")

        # First pass: estimate global body font size across sampled/selected pages
        size_histogram: dict[float, int] = {}
        page_blocks_cache: list[tuple[float, float, list[dict[str, Any]]]] = []
        for idx in range(s - 1, e):
            page = doc[idx]
            pw, ph = float(page.rect.width), float(page.rect.height)
            pdict = page.get_text("dict")
            extracted: list[dict[str, Any]] = []
            for blk in pdict.get("blocks", []):
                if blk.get("type") != 0:
                    continue
                text, sz, is_bold = _join_block_lines(blk.get("lines", []))
                if not text:
                    continue
                bbox = [round(float(v), 2) for v in blk.get("bbox", [0, 0, pw, ph])]
                bucket = round(sz * 2) / 2.0
                if len(text) >= 20:
                    size_histogram[bucket] = size_histogram.get(bucket, 0) + len(text)
                extracted.append({
                    "text": text,
                    "size": sz,
                    "bold": is_bold,
                    "bbox": bbox,
                })
            page_blocks_cache.append((pw, ph, extracted))

        body_size = (
            max(size_histogram.items(), key=lambda kv: kv[1])[0]
            if size_histogram
            else 10.5
        )

        # Second pass: classify blocks & order in natural reading sequence
        raw_pages: list[dict[str, Any]] = []
        for pw, ph, blks in page_blocks_cache:
            # Sort top-to-bottom, left-to-right (simple column-aware heuristic)
            blks.sort(key=lambda b: (round(b["bbox"][1] / 6.0), b["bbox"][0]))
            parsing_list: list[dict[str, Any]] = []
            for order_idx, b in enumerate(blks):
                x0, y0, x1, y1 = b["bbox"]
                text = b["text"]
                sz = b["size"]
                is_bold = b["bold"]

                in_top_margin = y1 <= ph * 0.085
                in_bottom_margin = y0 >= ph * 0.915

                if (in_top_margin or in_bottom_margin) and _PAGE_NUM_RE.fullmatch(text):
                    label = "number"
                    text = re.sub(r"^[-—–]\s*|\s*[-—–]$", "", text).strip()
                elif in_top_margin and len(text) <= 90 and sz <= body_size * 1.05:
                    label = "header"
                elif in_bottom_margin and len(text) <= 90 and sz <= body_size * 0.95:
                    label = "footer"
                elif sz >= body_size * 1.38 and len(text) <= 180:
                    label = "doc_title"
                elif (sz >= body_size * 1.15 or (is_bold and sz >= body_size * 0.98)) and len(text) <= 140 and not text.endswith((".", "。", "!", "?", "！", "？")):
                    label = "paragraph_title"
                elif y0 >= ph * 0.62 and sz <= body_size * 0.88:
                    label = "footnote"
                else:
                    label = "text"

                parsing_list.append({
                    "block_id": order_idx,
                    "block_label": label,
                    "block_order": order_idx,
                    "block_bbox": b["bbox"],
                    "block_content": text,
                })

            raw_pages.append({
                "prunedResult": {
                    "width": pw,
                    "height": ph,
                    "parsing_res_list": parsing_list,
                },
                "markdown": None,
            })
        return raw_pages
    finally:
        doc.close()
