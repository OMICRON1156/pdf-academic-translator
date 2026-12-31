"""Chapter-organized EPUB builder with bidirectional clickable chapter-end footnotes."""

from __future__ import annotations

import html
import re
import uuid
from pathlib import Path
from typing import Any

from ebooklib import epub

from ..pipeline.crosspage import parse_page_range, select_pages_in_range
from ..state import block_key, load_json
from .pdf_typeset import SUP_RE, normalize_block_text_for_render

# Parse leading footnote number such as "12. Text", "12) Text", "^{12} Text", "[12] Text", "〔12〕Text"
_NOTE_LEAD_RE = re.compile(
    r"^(?:(?:\^\{([0-9]{1,4})\}|\[([0-9]{1,4})\]|〔([0-9]{1,4})〕)\s*[\.\)）、:]?\s*|([0-9]{1,4})\s*[\.\)）、:]?\s+)(.+)$",
    re.DOTALL,
)


def _parse_footnote_text(raw_text: str) -> tuple[str | None, str]:
    cleaned = normalize_block_text_for_render(raw_text, convert_brackets=False).strip()
    m = _NOTE_LEAD_RE.match(cleaned)
    if m:
        num = m.group(1) or m.group(2) or m.group(3) or m.group(4)
        body = (m.group(5) or "").strip()
        if num and body:
            return num, body
    return None, cleaned


def _collect_items(pages: list[dict[str, Any]], blocks: dict[str, str]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for page in pages:
        for blk in page.get("blocks") or []:
            key = block_key(page["page_index"], blk["id"])
            raw = blocks.get(key)
            text = raw if raw is not None else "【缺译文】"
            items.append({
                "page_index": page["page_index"],
                "label": blk["label"],
                "key": key,
                "text": text,
            })
    return items


def _build_chapters_with_file(
    items: list[dict[str, Any]],
    pages: list[dict[str, Any]],
    chapters_path: str | Path,
) -> list[dict[str, Any]]:
    data = load_json(chapters_path) or {}
    chs = data.get("chapters") or []
    valid: list[tuple[int, int, str]] = []

    page_index_set = {pg["page_index"] for pg in pages}
    for i, ch in enumerate(chs):
        sp = str(ch.get("start_page", "")).strip()
        try:
            idx = int(sp) - 1
        except Exception:
            idx = next((pg["page_index"] for pg in pages if str(pg.get("printed_page")) == sp), None)
        if idx is not None and idx in page_index_set:
            valid.append((i, idx, str(ch.get("title") or "")))

    if not valid:
        return _build_chapters_fallback(items)

    valid.sort(key=lambda t: t[1])
    chapters: list[dict[str, Any]] = []

    # Preserve front matter before the first chapter rather than dropping it
    first_start = valid[0][1]
    front = [it for it in items if it["page_index"] < first_start]
    if front:
        chapters.append({"title": "卷首", "items": front})

    for k, (orig_i, start, fallback_title) in enumerate(valid):
        end = valid[k + 1][1] if k + 1 < len(valid) else 10**9
        ch = chs[orig_i]
        seg = [it for it in items if start <= it["page_index"] < end]
        title = str(ch.get("title_zh") or fallback_title or f"第 {k + 1} 章").strip()
        if seg and seg[0]["label"] in ("doc_title", "paragraph_title"):
            seg.pop(0)
        if seg or title:
            chapters.append({"title": title, "items": seg})

    return chapters


def _build_chapters_fallback(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    chapters: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for it in items:
        if it["label"] == "doc_title":
            current = {"title": it["text"], "items": []}
            chapters.append(current)
        elif current is None:
            if it["label"] == "paragraph_title":
                current = {"title": it["text"], "items": []}
                chapters.append(current)
            else:
                current = {"title": "正文", "items": [it]}
                chapters.append(current)
        else:
            current["items"].append(it)
    return chapters or [{"title": "正文", "items": items}]


def _render_chapter_xhtml(chap_idx: int, ch: dict[str, Any]) -> tuple[str, int, int]:
    """Render one chapter XHTML with chapter-end footnotes and bidirectional body↔note links."""
    body_items = [it for it in ch["items"] if it["label"] != "footnote"]
    fn_items = [it for it in ch["items"] if it["label"] == "footnote"]

    # Build footnote records for this chapter
    notes: list[dict[str, Any]] = []
    by_page_num: dict[tuple[int, str], list[dict[str, Any]]] = {}
    by_chap_num: dict[str, list[dict[str, Any]]] = {}

    for seq, fn in enumerate(fn_items, 1):
        parsed_num, note_body = _parse_footnote_text(fn["text"])
        note_id = f"fn-c{chap_idx:03d}-n{seq:03d}"
        ref_id = f"fnref-c{chap_idx:03d}-n{seq:03d}"
        rec = {
            "seq": seq,
            "num": parsed_num or str(seq),
            "parsed_num": parsed_num,
            "page_index": fn["page_index"],
            "note_id": note_id,
            "ref_id": ref_id,
            "body": note_body,
            "linked": False,
        }
        notes.append(rec)
        if parsed_num:
            by_page_num.setdefault((fn["page_index"], parsed_num), []).append(rec)
            by_chap_num.setdefault(parsed_num, []).append(rec)

    def _match_note(page_index: int, num_str: str) -> dict[str, Any] | None:
        # 1. Exact page + number match (unlinked)
        for rec in by_page_num.get((page_index, num_str), ()):
            if not rec["linked"]:
                rec["linked"] = True
                return rec
        # 2. Adjacent page (+1) fallback for footnotes pushed onto next page
        for rec in by_page_num.get((page_index + 1, num_str), ()):
            if not rec["linked"]:
                rec["linked"] = True
                return rec
        # 3. Chapter-wide unique number match (common in chapter-numbered endnotes)
        for rec in by_chap_num.get(num_str, ()):
            if not rec["linked"] and abs(rec["page_index"] - page_index) <= 2:
                rec["linked"] = True
                return rec
        return None

    def _render_text_with_links(raw_text: str, page_index: int, *, allow_brackets: bool) -> str:
        normed = normalize_block_text_for_render(raw_text, convert_brackets=allow_brackets)
        escaped = html.escape(normed)

        def _repl(match: re.Match[str]) -> str:
            content = match.group(1).strip()
            rec = _match_note(page_index, content)
            if rec is not None:
                return (
                    f'<sup class="fn-ref">'
                    f'<a id="{rec["ref_id"]}" href="#{rec["note_id"]}" epub:type="noteref">{content}</a>'
                    f"</sup>"
                )
            return f"<sup>{content}</sup>"

        return SUP_RE.sub(_repl, escaped)

    parts: list[str] = [f"<h1>{html.escape(ch['title'])}</h1>"]
    for it in body_items:
        lbl = it["label"]
        is_ref = lbl in ("reference_content", "references")
        rendered = _render_text_with_links(it["text"], it["page_index"], allow_brackets=not is_ref)
        if lbl == "paragraph_title":
            parts.append(f"<h2>{rendered}</h2>")
        elif is_ref:
            parts.append(f'<p class="ref">{rendered}</p>')
        elif "caption" in lbl or "figure" in lbl or "table" in lbl or "chart" in lbl:
            parts.append(f'<p class="caption">{rendered}</p>')
        else:
            parts.append(f"<p>{rendered}</p>")

    linked_count = sum(1 for n in notes if n["linked"])
    if notes:
        parts.append('<section class="footnotes" epub:type="footnotes">')
        parts.append('<hr class="fn-sep"/>')
        parts.append('<h2 class="fn-heading">注释</h2>')
        parts.append('<ol class="fn-list">')
        for rec in notes:
            body_html = html.escape(rec["body"])
            back_html = (
                f' <a class="fn-back" href="#{rec["ref_id"]}" title="返回正文">&#8617;</a>'
                if rec["linked"]
                else ""
            )
            parts.append(
                f'<li id="{rec["note_id"]}" epub:type="footnote">'
                f'<span class="fn-num">[{html.escape(rec["num"])}]</span> {body_html}{back_html}'
                f"</li>"
            )
        parts.append("</ol>")
        parts.append("</section>")

    xhtml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
        f"<head><title>{html.escape(ch['title'])}</title></head>"
        "<body>" + "".join(parts) + "</body></html>"
    )
    return xhtml, len(notes), linked_count


def build_epub(
    *,
    cleaned_path: str | Path,
    typeset_input_path: str | Path,
    output_path: str | Path,
    chapters_path: str | Path | None = None,
    page_range_str: str | None = None,
    title: str | None = None,
    author: str | None = None,
    language: str = "zh-CN",
    publisher: str | None = None,
    date: str | None = None,
    description: str | None = None,
) -> dict[str, Any]:
    """Generate a chapter-structured EPUB with chapter-end footnotes and bidirectional links."""
    cleaned = load_json(cleaned_path)
    trans = load_json(typeset_input_path)
    if not cleaned or not trans:
        raise FileNotFoundError("缺少 cleaned.json 或 typeset_input.json")

    blocks = trans.get("blocks") or {}
    all_pages = cleaned.get("pages") or []
    source = cleaned.get("source", "book")

    if page_range_str:
        rng = parse_page_range(page_range_str, len(all_pages))
        pages = select_pages_in_range(cleaned, rng)
    else:
        tr_rng = trans.get("page_range")
        if isinstance(tr_rng, list) and len(tr_rng) == 2:
            pages = select_pages_in_range(cleaned, (int(tr_rng[0]), int(tr_rng[1])))
        else:
            pages = all_pages

    items = _collect_items(pages, blocks)
    if chapters_path and Path(chapters_path).is_file():
        chapters = _build_chapters_with_file(items, pages, chapters_path)
    else:
        chapters = _build_chapters_fallback(items)

    book = epub.EpubBook()
    book.set_identifier(str(uuid.uuid4()))
    book.set_title(title or source)
    book.set_language(language)
    if author:
        book.add_author(author)
    if publisher:
        book.add_metadata("DC", "publisher", publisher)
    if date:
        book.add_metadata("DC", "date", date)
    if description:
        book.add_metadata("DC", "description", description)

    css = (
        "body { font-family: serif; line-height: 1.6; text-align: justify; margin: 1em; }\n"
        "h1 { font-size: 1.45em; margin: 1.2em 0 0.8em; }\n"
        "h2 { font-size: 1.2em; margin: 1.0em 0 0.5em; }\n"
        "p { text-indent: 2em; margin: 0.45em 0; }\n"
        "p.ref { text-indent: -1.5em; padding-left: 1.5em; font-size: 0.9em; }\n"
        "p.caption { text-indent: 0; font-size: 0.9em; font-style: italic; color: #555; }\n"
        "sup.fn-ref a { text-decoration: none; font-size: 0.75em; padding: 0 1px; }\n"
        "section.footnotes { margin-top: 2em; font-size: 0.88em; }\n"
        "hr.fn-sep { border: 0; border-top: 1px solid #ccc; margin: 1.5em 0 0.8em; }\n"
        "h2.fn-heading { font-size: 1.05em; margin: 0.5em 0; }\n"
        "ol.fn-list { list-style: none; padding-left: 0; }\n"
        "ol.fn-list li { margin: 0.35em 0; text-indent: 0; }\n"
        "span.fn-num { font-weight: bold; margin-right: 0.3em; }\n"
        "a.fn-back { text-decoration: none; margin-left: 0.3em; }\n"
    )
    style = epub.EpubItem(uid="style", file_name="style.css", media_type="text/css", content=css.encode("utf-8"))
    book.add_item(style)

    chapter_items: list[epub.EpubHtml] = []
    footnotes_total = 0
    footnotes_linked = 0

    for idx, ch in enumerate(chapters, 1):
        xhtml, fn_cnt, linked_cnt = _render_chapter_xhtml(idx, ch)
        footnotes_total += fn_cnt
        footnotes_linked += linked_cnt
        item = epub.EpubHtml(title=ch["title"], file_name=f"chap_{idx:03d}.xhtml", lang=language)
        item.content = xhtml
        item.add_item(style)
        book.add_item(item)
        chapter_items.append(item)

    book.toc = chapter_items
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav"] + chapter_items

    out = Path(output_path).expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    epub.write_epub(str(out), book)
    return {
        "output_path": str(out),
        "chapters_count": len(chapter_items),
        "footnotes_total": footnotes_total,
        "footnotes_linked": footnotes_linked,
        "size_bytes": out.stat().st_size,
    }
