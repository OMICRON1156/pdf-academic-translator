"""Arbitrary-range PDF stitcher: merge typeset range [start, end] with original PDF pages outside range."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pymupdf


def stitch_range_with_original(
    *,
    typeset_pdf: str | Path,
    original_pdf: str | Path,
    start_page: int,
    end_page: int,
    output_pdf: str | Path,
) -> dict[str, Any]:
    """Splice typeset pages for 1-based inclusive [start_page, end_page] back into the original PDF.

    Resulting PDF keeps exact page count and page numbers identical to the original book.
    """
    ts_path = Path(typeset_pdf).expanduser().resolve()
    orig_path = Path(original_pdf).expanduser().resolve()
    out_path = Path(output_pdf).expanduser().resolve()

    typeset = pymupdf.open(str(ts_path))
    original = pymupdf.open(str(orig_path))
    out = pymupdf.open()
    try:
        orig_total = original.page_count
        if start_page < 1 or end_page > orig_total or start_page > end_page:
            raise ValueError(f"拼接范围 {start_page}-{end_page} 超出原 PDF 页数 {orig_total}")

        expected_ts = end_page - start_page + 1
        if typeset.page_count != expected_ts:
            raise ValueError(
                f"排版 PDF 页数 ({typeset.page_count}) 与目标范围 {start_page}-{end_page} ({expected_ts} 页) 不一致"
            )

        prefix_kept = 0
        if start_page > 1:
            out.insert_pdf(original, from_page=0, to_page=start_page - 2)
            prefix_kept = start_page - 1

        out.insert_pdf(typeset)

        suffix_kept = 0
        if end_page < orig_total:
            out.insert_pdf(original, from_page=end_page, to_page=orig_total - 1)
            suffix_kept = orig_total - end_page

        meta = original.metadata or {}
        out.set_metadata({
            "title": meta.get("title") or orig_path.stem,
            "author": meta.get("author") or "",
            "producer": "pdf-academic-translator v2.0",
        })

        out_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_out = out_path.with_suffix(".stitch.tmp.pdf")
        out.save(str(tmp_out), garbage=1, deflate=True)
        final_total = out.page_count
    finally:
        out.close()
        typeset.close()
        original.close()

    if final_total != orig_total:
        tmp_out.unlink(missing_ok=True)
        raise RuntimeError(f"拼接后总页数不一致：产出 {final_total} 页，原书 {orig_total} 页")

    os.replace(tmp_out, out_path)
    return {
        "output_path": str(out_path),
        "total_pages": final_total,
        "typeset_range": [start_page, end_page],
        "prefix_original_pages": prefix_kept,
        "typeset_pages": expected_ts,
        "suffix_original_pages": suffix_kept,
        "size_bytes": out_path.stat().st_size,
    }
