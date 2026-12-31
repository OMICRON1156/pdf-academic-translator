"""Character-budget dynamic batch planner with local reference bypass and per-batch chapter context."""

from __future__ import annotations

from typing import Any

from ..state import BookWorkspace, atomic_write_json, load_json


def _chapters_for_span(chapters: list[dict[str, Any]], p_start: int, p_end: int) -> list[dict[str, Any]]:
    """Select chapters overlapping [p_start, p_end] plus the immediately preceding chapter for context."""
    if not chapters:
        return []
    ordered = sorted(chapters, key=lambda c: int(c.get("start_page", 1)))
    selected_indices: set[int] = set()
    for i, ch in enumerate(ordered):
        ch_start = int(ch.get("start_page", 1))
        ch_end = int(ordered[i + 1]["start_page"]) - 1 if i + 1 < len(ordered) else 10**9
        if ch_start <= p_end and ch_end >= p_start:
            selected_indices.add(i)
            if i > 0:
                selected_indices.add(i - 1)
    if not selected_indices:
        return ordered[:2]
    return [ordered[i] for i in sorted(selected_indices)]


def _format_chapter_context(chapters: list[dict[str, Any]]) -> str:
    if not chapters:
        return "（分析阶段未提供章节梗概）"
    lines: list[str] = []
    for ch in chapters:
        title = ch.get("title_zh") or ch.get("title") or ""
        sp = ch.get("start_page", "")
        summary = ch.get("summary") or ""
        lines.append(f"【{title}（第 {sp} 页起）】{summary}")
    return "\n".join(lines)


def _filter_glossary_for_text(terms: list[dict[str, str]], batch_text: str, *, full_threshold: int = 120) -> list[dict[str, str]]:
    """Include full glossary for compact glossaries; for large glossaries keep matched terms + top core terms."""
    if len(terms) <= full_threshold:
        return terms
    lower_text = batch_text.lower()
    matched = [t for t in terms if t["source"].lower() in lower_text]
    matched_keys = {t["source"].lower() for t in matched}
    # Also keep first 40 core terms so global concepts stay anchored even under inflection
    core = [t for t in terms[:40] if t["source"].lower() not in matched_keys]
    return matched + core


def plan_translation_batches(
    workspace: BookWorkspace,
    *,
    target_chars: int = 14000,
    max_chars: int = 20000,
) -> dict[str, Any]:
    """Pack book-level merged units into character-budgeted batches, bypassing references locally."""
    merged = load_json(workspace.merged_units_json)
    if not merged:
        raise FileNotFoundError(f"未找到全书合并单元文件: {workspace.merged_units_json}")

    chapters_doc = load_json(workspace.chapters_json, default={}) or {}
    chapters = chapters_doc.get("chapters") or []
    glossary_doc = load_json(workspace.glossary_json, default={}) or {}
    glossary_terms = glossary_doc.get("terms") or []

    chapter_start_pages = {int(c.get("start_page", 1)) for c in chapters if c.get("start_page")}

    bypass_blocks: dict[str, str] = {}
    bypass_unit_ids: list[str] = []
    translatable: list[dict[str, Any]] = []

    for unit in merged.get("units") or []:
        if unit.get("kind") == "bypass":
            bypass_unit_ids.append(unit["unit_id"])
            for m in unit.get("members") or []:
                bypass_blocks[m["key"]] = m["text"]
        else:
            translatable.append(unit)

    # Clear stale batch json files before writing the new plan (preserve translation results if compatible? No, new plan writes fresh B*.json)
    workspace.ensure_dirs()
    for old in workspace.batches_dir.glob("B*.json"):
        old.unlink(missing_ok=True)

    # Pack translatable units dynamically while NEVER splitting any unit (cross-page units stay intact)
    raw_batches: list[list[dict[str, Any]]] = []
    cur_units: list[dict[str, Any]] = []
    cur_chars = 0

    for unit in translatable:
        u_len = max(1, int(unit.get("char_len") or len(unit.get("text", ""))))
        prev_page_end = cur_units[-1]["page_end"] if cur_units else None
        at_page_boundary = prev_page_end is not None and unit["page_start"] > prev_page_end
        at_chapter_boundary = at_page_boundary and unit["page_start"] in chapter_start_pages

        should_flush = False
        if cur_units:
            if cur_chars + u_len > max_chars:
                should_flush = True
            elif cur_chars >= target_chars and (at_page_boundary or at_chapter_boundary):
                should_flush = True
            elif cur_chars >= int(target_chars * 0.70) and at_chapter_boundary:
                should_flush = True

        if should_flush:
            raw_batches.append(cur_units)
            cur_units = []
            cur_chars = 0

        cur_units.append(unit)
        cur_chars += u_len

    if cur_units:
        raw_batches.append(cur_units)

    manifest_batches: list[dict[str, Any]] = []
    for idx, b_units in enumerate(raw_batches, 1):
        bid = f"B{idx:03d}"
        p_start = min(u["page_start"] for u in b_units)
        p_end = max(u["page_end"] for u in b_units)
        b_chars = sum(int(u.get("char_len") or len(u.get("text", ""))) for u in b_units)
        batch_full_text = "\n".join(u["text"] for u in b_units)

        rel_chapters = _chapters_for_span(chapters, p_start, p_end)
        rel_glossary = _filter_glossary_for_text(glossary_terms, batch_full_text)

        payload_units = [
            {
                "unit_id": u["unit_id"],
                "kind": u["kind"],
                "label": u["label"],
                "pages": f"{u['page_start']}-{u['page_end']}" if u["page_end"] != u["page_start"] else str(u["page_start"]),
                "text": u["text"],
            }
            for u in b_units
        ]

        batch_path = workspace.batches_dir / f"{bid}.json"
        batch_obj = {
            "batch_id": bid,
            "source": merged.get("source", workspace.stem),
            "page_start": p_start,
            "page_end": p_end,
            "char_count": b_chars,
            "unit_count": len(payload_units),
            "crosspage_count": sum(1 for u in payload_units if u["kind"] == "crosspage"),
            "chapter_context": _format_chapter_context(rel_chapters),
            "glossary": rel_glossary,
            "units": payload_units,
        }
        atomic_write_json(batch_path, batch_obj)
        manifest_batches.append({
            "batch_id": bid,
            "path": str(batch_path),
            "page_start": p_start,
            "page_end": p_end,
            "char_count": b_chars,
            "unit_count": len(payload_units),
            "crosspage_count": batch_obj["crosspage_count"],
            "unit_ids": [u["unit_id"] for u in payload_units],
        })

    bypass_path = workspace.batches_dir / "bypass_blocks.json"
    atomic_write_json(bypass_path, {"unit_ids": bypass_unit_ids, "blocks": bypass_blocks})

    manifest = {
        "source": merged.get("source", workspace.stem),
        "page_range": merged.get("page_range"),
        "target_chars": target_chars,
        "max_chars": max_chars,
        "total_translatable_units": len(translatable),
        "bypass_unit_count": len(bypass_unit_ids),
        "bypass_block_count": len(bypass_blocks),
        "batch_count": len(manifest_batches),
        "bypass_path": str(bypass_path),
        "batches": manifest_batches,
    }
    atomic_write_json(workspace.batches_manifest, manifest)
    workspace.update_state(
        stage="batches_planned",
        batch_count=len(manifest_batches),
        bypass_block_count=len(bypass_blocks),
    )
    return {
        "manifest_path": str(workspace.batches_manifest),
        "batch_count": len(manifest_batches),
        "total_translatable_units": len(translatable),
        "bypass_block_count": len(bypass_blocks),
        "avg_chars_per_batch": round(
            sum(b["char_count"] for b in manifest_batches) / max(1, len(manifest_batches)), 1
        ),
    }
