"""Analysis input preparation (direct & Map-Reduce for long books) and validated output persistence."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..ocr.digital_pdf import extract_embedded_toc
from ..state import BookWorkspace, atomic_write_json, atomic_write_text, load_json
from .crosspage import parse_page_range, select_pages_in_range

TITLE_LABELS = {"doc_title", "paragraph_title"}
TEXT_LABELS = {"text", "vertical_text"}


def _build_text_for_pages(pages: list[dict[str, Any]]) -> tuple[list[str], str]:
    candidates: list[str] = []
    full_lines: list[str] = []
    for page in pages:
        marker = str(page["page_index"] + 1)
        full_lines.append("")
        full_lines.append(f"⟦{marker}⟧")
        full_lines.append("")
        for blk in page.get("blocks") or []:
            lbl = blk.get("label", "")
            text = (blk.get("text") or "").strip()
            if not text:
                continue
            if lbl in TITLE_LABELS:
                candidates.append(f"⟦{marker}⟧ {text}")
                full_lines.append(f"## {text}")
                full_lines.append("")
            elif lbl in TEXT_LABELS:
                full_lines.append(text)
                full_lines.append("")
    return candidates, "\n".join(full_lines).strip()


def prepare_analysis_inputs(
    workspace: BookWorkspace,
    *,
    pdf_path: str | Path | None = None,
    page_range_str: str | None = None,
    long_book_threshold: int = 120000,
    map_chunk_chars: int = 80000,
) -> dict[str, Any]:
    """Build analysis inputs; automatically choose direct vs Map-Reduce for large monographs."""
    cleaned = load_json(workspace.cleaned_json)
    if not cleaned:
        raise FileNotFoundError(f"未找到清理文件: {workspace.cleaned_json}")

    total_pages = cleaned.get("page_count", len(cleaned.get("pages") or []))
    page_range = parse_page_range(page_range_str, total_pages)
    pages = select_pages_in_range(cleaned, page_range)

    candidates, full_text = _build_text_for_pages(pages)
    total_chars = len(full_text)

    state = workspace.load_state()
    resolved_pdf = pdf_path or state.get("source_pdf")
    embedded_toc = extract_embedded_toc(resolved_pdf) if resolved_pdf else []
    # Restrict embedded TOC entries to selected page range
    toc_in_range = [
        item for item in embedded_toc
        if page_range[0] <= item["page"] <= page_range[1]
    ]

    strategy = "map_reduce" if total_chars > long_book_threshold else "direct"
    map_chunks: list[dict[str, Any]] = []

    if strategy == "map_reduce":
        buf_pages: list[dict[str, Any]] = []
        buf_chars = 0
        chunk_idx = 1
        for pg in pages:
            pg_chars = sum(len(b.get("text", "")) for b in pg.get("blocks") or [] if b.get("label") in TITLE_LABELS | TEXT_LABELS)
            if buf_pages and buf_chars + pg_chars > map_chunk_chars:
                cands, txt = _build_text_for_pages(buf_pages)
                map_chunks.append({
                    "chunk_id": f"M{chunk_idx:02d}",
                    "page_start": buf_pages[0]["page_index"] + 1,
                    "page_end": buf_pages[-1]["page_index"] + 1,
                    "char_count": len(txt),
                    "candidates": "\n".join(cands),
                    "text": txt,
                })
                chunk_idx += 1
                buf_pages = []
                buf_chars = 0
            buf_pages.append(pg)
            buf_chars += pg_chars
        if buf_pages:
            cands, txt = _build_text_for_pages(buf_pages)
            map_chunks.append({
                "chunk_id": f"M{chunk_idx:02d}",
                "page_start": buf_pages[0]["page_index"] + 1,
                "page_end": buf_pages[-1]["page_index"] + 1,
                "char_count": len(txt),
                "candidates": "\n".join(cands),
                "text": txt,
            })

    workspace.ensure_dirs()
    cand_path = workspace.analysis_dir / "candidates.txt"
    text_path = workspace.analysis_dir / "full_text.txt"
    atomic_write_text(cand_path, "\n".join(candidates) + ("\n" if candidates else ""))
    atomic_write_text(text_path, full_text + "\n")

    plan_payload = {
        "source": cleaned.get("source", workspace.stem),
        "page_range": list(page_range),
        "total_pages_selected": len(pages),
        "total_chars": total_chars,
        "candidate_count": len(candidates),
        "embedded_toc": toc_in_range,
        "strategy": strategy,
        "map_chunks_count": len(map_chunks),
        "candidates_path": str(cand_path),
        "full_text_path": str(text_path),
    }
    atomic_write_json(workspace.analysis_dir / "analysis_input.json", plan_payload)
    if map_chunks:
        atomic_write_json(workspace.analysis_dir / "map_chunks.json", {"chunks": map_chunks})

    return plan_payload


def save_analysis_results(
    workspace: BookWorkspace,
    *,
    chapters_data: dict[str, Any] | None = None,
    glossary_data: dict[str, Any] | None = None,
    max_glossary_terms: int = 250,
) -> dict[str, Any]:
    """Validate, normalize, deduplicate, and persist chapter structure and glossary."""
    cleaned = load_json(workspace.cleaned_json, default={}) or {}
    total_pages = int(cleaned.get("page_count") or 0)
    out: dict[str, Any] = {}

    if chapters_data is not None:
        raw_chapters = chapters_data.get("chapters") if isinstance(chapters_data, dict) else chapters_data
        cleaned_chapters: list[dict[str, Any]] = []
        if isinstance(raw_chapters, list):
            for ch in raw_chapters:
                if not isinstance(ch, dict):
                    continue
                title = str(ch.get("title") or "").strip()
                title_zh = str(ch.get("title_zh") or "").strip()
                summary = str(ch.get("summary") or "").strip()
                try:
                    sp = int(ch.get("start_page"))
                except Exception:
                    continue
                if total_pages > 0:
                    sp = max(1, min(sp, total_pages))
                if not title and not title_zh:
                    continue
                cleaned_chapters.append({
                    "title": title or title_zh,
                    "title_zh": title_zh or title,
                    "start_page": sp,
                    "summary": summary,
                })
        cleaned_chapters.sort(key=lambda c: c["start_page"])
        chapters_obj = {"chapters": cleaned_chapters}
        atomic_write_json(workspace.chapters_json, chapters_obj)

        md_lines = [f"# {workspace.stem} — 章节结构与梗概", ""]
        for i, ch in enumerate(cleaned_chapters, 1):
            t_disp = ch["title_zh"] if ch["title_zh"] != ch["title"] else ch["title"]
            orig_note = f" / {ch['title']}" if ch["title_zh"] != ch["title"] else ""
            md_lines.append(f"## {i}. {t_disp}{orig_note}（起始页码 {ch['start_page']}）")
            md_lines.append("")
            md_lines.append(ch["summary"] or "（无梗概）")
            md_lines.append("")
        chapters_md = workspace.analysis_dir / "chapters.md"
        atomic_write_text(chapters_md, "\n".join(md_lines))
        out["chapters_count"] = len(cleaned_chapters)
        out["chapters_json"] = str(workspace.chapters_json)
        out["chapters_md"] = str(chapters_md)

    if glossary_data is not None:
        raw_terms = glossary_data.get("terms") if isinstance(glossary_data, dict) else glossary_data
        seen: set[str] = set()
        deduped: list[dict[str, str]] = []
        if isinstance(raw_terms, list):
            for t in raw_terms:
                if not isinstance(t, dict):
                    continue
                src = str(t.get("source") or "").strip()
                tgt = str(t.get("target") or "").strip()
                if not src or not tgt:
                    continue
                key = src.lower()
                if key in seen:
                    continue
                seen.add(key)
                deduped.append({"source": src, "target": tgt})
        truncated = len(deduped) > max_glossary_terms
        if truncated:
            deduped = deduped[:max_glossary_terms]

        glossary_obj = {"terms": deduped, "truncated": truncated}
        atomic_write_json(workspace.glossary_json, glossary_obj)

        md_lines = [f"# {workspace.stem} — 术语表（共 {len(deduped)} 条）", "", "| 原文 | 建议译文 |", "| --- | --- |"]
        for term in deduped:
            s_esc = term["source"].replace("|", "\\|")
            t_esc = term["target"].replace("|", "\\|")
            md_lines.append(f"| {s_esc} | {t_esc} |")
        glossary_md = workspace.analysis_dir / "glossary.md"
        atomic_write_text(glossary_md, "\n".join(md_lines) + "\n")
        out["glossary_count"] = len(deduped)
        out["glossary_truncated"] = truncated
        out["glossary_json"] = str(workspace.glossary_json)
        out["glossary_md"] = str(glossary_md)

    if workspace.chapters_json.is_file() and workspace.glossary_json.is_file():
        workspace.update_state(stage="analyzed")
    return out
