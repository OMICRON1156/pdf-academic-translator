"""Book-level cross-page boundary detection and logical paragraph merging BEFORE chunking.

Eliminates the v1 bug where fixed 40-page batch splits severed cross-page paragraphs at every
batch boundary.
"""

from __future__ import annotations

import re
from typing import Any

from ..state import BookWorkspace, atomic_write_json, block_key, load_json

SENTENCE_END = set(".!?\u3002\uFF01\uFF1F")
SOFT_END = set(":;—–-")
BYPASS_LABELS = {"reference_content", "references"}
BARRIER_LABELS = {
    "doc_title",
    "paragraph_title",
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
}

# Common academic abbreviations whose trailing period does NOT reliably terminate a sentence
_ABBREV_END_RE = re.compile(
    r"(?:\b(?:Mr|Mrs|Ms|Dr|Prof|Rev|St|Jr|Sr|vs|etc|al|vol|vols|no|nos|ch|chs|pp|p|ed|eds|trans|fig|figs|cf|e\.g|i\.e|U\.S|U\.K|A\.D|B\.C|ca|approx|ibid|op|cit)\.|[A-Z]\.)$"
)
_HAS_WORD_RE = re.compile(r"[A-Za-z\u00C0-\u024F\u0370-\u03FF\u0400-\u04FF\u3040-\u30FF\u4E00-\u9FFF\uAC00-\uD7AF]")


def parse_page_range(page_range: str | None, total_pages: int) -> tuple[int, int]:
    """Parse 1-based inclusive page range string like '10-80' (or None for full book)."""
    if not page_range or str(page_range).strip().lower() in ("", "all", "全书"):
        return 1, total_pages
    m = re.fullmatch(r"\s*(\d+)\s*[-–—~:]\s*(\d+)\s*", str(page_range))
    if not m:
        raise ValueError(f"页码范围格式应为 '起始页-结束页'（如 10-80），收到：{page_range}")
    start, end = int(m.group(1)), int(m.group(2))
    if start < 1 or end > total_pages or start > end:
        raise ValueError(f"页码范围 {start}-{end} 超出全书总页数 {total_pages}")
    return start, end


def select_pages_in_range(cleaned: dict[str, Any], page_range: tuple[int, int] | None) -> list[dict[str, Any]]:
    pages = cleaned.get("pages") or []
    if not page_range:
        return pages
    start, end = page_range
    return [pg for pg in pages if start <= (pg["page_index"] + 1) <= end]


def is_sentence_final(text: str) -> bool:
    s = (text or "").strip()
    s = re.sub(r"[\u201d\u2019\)\]}\"\u300b\u300d\u300f]+$", "", s).rstrip()
    return bool(s) and s[-1] in SENTENCE_END


def join_texts(a: str, b: str) -> str:
    a = (a or "").strip()
    b = (b or "").strip()
    if not a:
        return b
    if not b:
        return a
    if a.endswith("-") and re.match(r"^[a-z]", b):
        return a[:-1] + b
    # Avoid adding an ASCII space between CJK characters
    if ord(a[-1]) >= 0x2E80 and ord(b[0]) >= 0x2E80:
        return a + b
    return a + " " + b


def _tail_body_block(page: dict[str, Any]) -> dict[str, Any] | None:
    """Return the last body text block on page if no structural barrier follows it."""
    blocks = page.get("blocks") or []
    for blk in reversed(blocks):
        lbl = blk.get("label", "")
        if lbl == "footnote":
            continue
        if lbl in ("text", "vertical_text"):
            return blk
        if lbl in BARRIER_LABELS:
            return None
    return None


def _head_body_block(page: dict[str, Any]) -> dict[str, Any] | None:
    """Return the first body text block on page if no structural barrier precedes it."""
    blocks = page.get("blocks") or []
    for blk in blocks:
        lbl = blk.get("label", "")
        if lbl == "footnote":
            continue
        if lbl in ("text", "vertical_text"):
            return blk
        if lbl in BARRIER_LABELS:
            return None
    return None


def extract_boundary_candidates(
    cleaned: dict[str, Any],
    *,
    page_range: tuple[int, int] | None = None,
    force_min_len: int = 60,
) -> dict[str, Any]:
    """Scan every adjacent page pair in the selected range and classify cross-page boundaries."""
    pages = select_pages_in_range(cleaned, page_range)
    all_pairs: list[dict[str, Any]] = []
    ambiguous_pairs: list[dict[str, Any]] = []
    forced_count = 0
    auto_separate_count = 0

    for i in range(len(pages) - 1):
        pg_a = pages[i]
        pg_b = pages[i + 1]
        # Only inspect consecutive physical pages
        if pg_b["page_index"] != pg_a["page_index"] + 1:
            continue
        last_a = _tail_body_block(pg_a)
        first_b = _head_body_block(pg_b)
        if not last_a or not first_b:
            continue

        text_a = (last_a.get("text") or "").strip()
        text_b = (first_b.get("text") or "").strip()
        if not text_a or not text_b:
            continue

        sent_final = is_sentence_final(text_a)
        hyphen_cont = text_a.endswith("-") and bool(re.match(r"^[a-z]", text_b))
        lower_start = bool(re.match(r"^[a-z]", text_b))
        abbrev_end = bool(_ABBREV_END_RE.search(text_a))
        soft_end = text_a[-1] in SOFT_END

        if hyphen_cont or (not sent_final and len(text_a) >= force_min_len):
            decision = "forced_merge"
            forced_count += 1
        elif (not sent_final and len(text_a) < force_min_len) or abbrev_end or soft_end or lower_start:
            decision = "ambiguous"
        else:
            decision = "auto_separate"
            auto_separate_count += 1

        pair_record = {
            "pair_id": f"p{pg_a['page_index'] + 1:03d}_{last_a['id']}__p{pg_b['page_index'] + 1:03d}_{first_b['id']}",
            "page_a": pg_a["page_index"] + 1,
            "block_a": last_a["id"],
            "key_a": block_key(pg_a["page_index"], last_a["id"]),
            "page_b": pg_b["page_index"] + 1,
            "block_b": first_b["id"],
            "key_b": block_key(pg_b["page_index"], first_b["id"]),
            "text_a_tail": text_a[-320:],
            "text_b_head": text_b[:320:],
            "decision": decision,
        }
        all_pairs.append(pair_record)
        if decision == "ambiguous":
            ambiguous_pairs.append({
                "pair_id": pair_record["pair_id"],
                "page_a": pair_record["page_a"],
                "page_b": pair_record["page_b"],
                "text_a_tail": pair_record["text_a_tail"],
                "text_b_head": pair_record["text_b_head"],
            })

    return {
        "page_range": list(page_range) if page_range else [1, cleaned.get("page_count", len(pages))],
        "total_adjacent_pairs": len(all_pairs),
        "forced_merge_count": forced_count,
        "ambiguous_count": len(ambiguous_pairs),
        "auto_separate_count": auto_separate_count,
        "pairs": all_pairs,
        "ambiguous_pairs": ambiguous_pairs,
    }


def is_bypass_block(label: str, text: str) -> bool:
    """Return True for references or non-lexical blocks that bypass LLM translation verbatim."""
    if label in BYPASS_LABELS:
        return True
    s = (text or "").strip()
    if not s:
        return True
    return not bool(_HAS_WORD_RE.search(s))


def build_merged_units(
    cleaned: dict[str, Any],
    boundaries_data: dict[str, Any],
    judged_map: dict[str, bool] | None = None,
) -> dict[str, Any]:
    """Apply forced and model-judged merges across the full range to emit ordered logical units."""
    rng_raw = boundaries_data.get("page_range")
    page_range = (int(rng_raw[0]), int(rng_raw[1])) if rng_raw and len(rng_raw) == 2 else None
    pages = select_pages_in_range(cleaned, page_range)
    judged = judged_map or {}

    items: list[dict[str, Any]] = []
    for page in pages:
        page_no = page["page_index"] + 1
        for blk in page.get("blocks") or []:
            key = block_key(page["page_index"], blk["id"])
            items.append({
                "members": [{
                    "key": key,
                    "page": page_no,
                    "page_index": page["page_index"],
                    "block_id": blk["id"],
                    "label": blk["label"],
                    "text": blk["text"],
                }],
                "text": blk["text"],
            })

    merged_count = 0
    for pair in boundaries_data.get("pairs") or []:
        decision = pair.get("decision")
        if decision == "forced_merge":
            should_merge = True
        elif decision == "ambiguous":
            should_merge = bool(judged.get(pair["pair_id"], False))
        else:
            should_merge = False

        if not should_merge:
            continue

        key_a = pair["key_a"]
        key_b = pair["key_b"]
        idx_a = next((i for i, it in enumerate(items) if it["members"][-1]["key"] == key_a), None)
        idx_b = next((i for i, it in enumerate(items) if it["members"][0]["key"] == key_b), None)
        if idx_a is None or idx_b is None or idx_a >= idx_b:
            continue
        item_b = items.pop(idx_b)
        items[idx_a]["members"] = items[idx_a]["members"] + item_b["members"]
        items[idx_a]["text"] = join_texts(items[idx_a]["text"], item_b["text"])
        merged_count += 1

    units: list[dict[str, Any]] = []
    bypass_count = 0
    crosspage_count = 0
    normal_count = 0

    for seq, it in enumerate(items, 1):
        members = it["members"]
        uid = f"u{seq:05d}"
        if len(members) > 1:
            kind = "crosspage"
            crosspage_count += 1
        elif is_bypass_block(members[0]["label"], it["text"]):
            kind = "bypass"
            bypass_count += 1
        else:
            kind = "normal"
            normal_count += 1

        units.append({
            "unit_id": uid,
            "kind": kind,
            "label": members[0]["label"],
            "page_start": members[0]["page"],
            "page_end": members[-1]["page"],
            "members": members,
            "text": it["text"],
            "char_len": len(it["text"]),
        })

    return {
        "source": cleaned.get("source", "book"),
        "page_range": list(page_range) if page_range else [1, cleaned.get("page_count", len(pages))],
        "total_units": len(units),
        "normal_units": normal_count,
        "crosspage_units": crosspage_count,
        "bypass_units": bypass_count,
        "merged_boundary_count": merged_count,
        "units": units,
    }


def save_boundary_plan(
    workspace: BookWorkspace,
    *,
    page_range: tuple[int, int] | None = None,
    force_min_len: int = 60,
) -> dict[str, Any]:
    cleaned = load_json(workspace.cleaned_json)
    if not cleaned:
        raise FileNotFoundError(f"未找到清理文件: {workspace.cleaned_json}")
    bdata = extract_boundary_candidates(cleaned, page_range=page_range, force_min_len=force_min_len)
    atomic_write_json(workspace.boundaries_json, bdata)
    if bdata["ambiguous_count"] == 0:
        merged = build_merged_units(cleaned, bdata, {})
        atomic_write_json(workspace.merged_units_json, merged)
        workspace.update_state(stage="boundaries_resolved", page_range=bdata["page_range"])
        return {"boundaries": bdata, "merged_ready": True, "merged_summary": {k: v for k, v in merged.items() if k != "units"}}
    workspace.update_state(stage="boundaries_pending", page_range=bdata["page_range"])
    return {"boundaries": bdata, "merged_ready": False}


def apply_boundary_judgments(workspace: BookWorkspace, judgments: list[dict[str, Any]]) -> dict[str, Any]:
    cleaned = load_json(workspace.cleaned_json)
    bdata = load_json(workspace.boundaries_json)
    if not cleaned or not bdata:
        raise FileNotFoundError("缺少 cleaned.json 或 boundaries.json，请先执行边界准备。")

    judged_map: dict[str, bool] = {}
    for item in judgments:
        pid = str(item.get("pair_id") or "").strip()
        if pid:
            judged_map[pid] = bool(item.get("same_paragraph", False))

    bdata["judged"] = judged_map
    atomic_write_json(workspace.boundaries_json, bdata)
    merged = build_merged_units(cleaned, bdata, judged_map)
    atomic_write_json(workspace.merged_units_json, merged)
    workspace.update_state(stage="boundaries_resolved", page_range=merged["page_range"])
    return {
        "merged_units_json": str(workspace.merged_units_json),
        "total_units": merged["total_units"],
        "normal_units": merged["normal_units"],
        "crosspage_units": merged["crosspage_units"],
        "bypass_units": merged["bypass_units"],
        "merged_boundary_count": merged["merged_boundary_count"],
    }
