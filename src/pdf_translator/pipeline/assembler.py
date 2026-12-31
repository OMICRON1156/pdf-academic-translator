"""Safe cross-page split-back (protecting superscripts/quotes/terms) and deliverable assembly."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from ..state import BookWorkspace, atomic_write_json, atomic_write_text, block_key, default_output_dir, load_json

HEAD_FORBIDDEN = "，。、；：！？）】》〉」』〕〗〙〛”’….,;:!?)]}"
TAIL_FORBIDDEN = "（〔［｛〈《「『“‘([{<\""
STRONG_BREAK = set("。！？!?")
CLAUSE_BREAK = set("；：，、,;:")
CLOSING_QUOTES = set("”’」』）》）】")

# Atomic tokens that must NEVER be split mid-token when distributing cross-page translations
_ATOMIC_TOKEN_RE = re.compile(
    r"\$?\^\{[^}]*\}\$?"          # ^{12} or $^{12}$ superscript
    r"|〔[0-9]{1,4}〕"             # 〔12〕 annotation marker
    r"|\[[0-9]{1,4}\]"             # [12] annotation marker
    r"|[⁰¹²³⁴⁵⁶⁷⁸⁹]+"             # Unicode superscript digits
    r"|——|……"                      # paired em-dash / ellipsis
    r"|[A-Za-z0-9]+(?:[.\-'][A-Za-z0-9]+)*"  # intact Latin word / number / year
    r"|."                          # any single char
    ,
    re.DOTALL,
)


def tokenize_atomic(text: str) -> list[str]:
    return _ATOMIC_TOKEN_RE.findall(text or "")


def split_by_ratio_safe(full_text: str, member_source_texts: list[str]) -> list[str]:
    """Split a merged cross-page translation across member pages by source-length ratio.

    Guarantees:
    1. Concatenating returned fragments equals `full_text` losslessly.
    2. Atomic markers (`^{12}`, `——`, `……`, Latin words/numbers) are never sliced in half.
    3. Prefers Chinese sentence/clause boundaries near the proportional target offset.
    4. Avoids splitting right after an opening quote/bracket or right before closing punctuation.
    """
    n_members = len(member_source_texts)
    if n_members <= 1:
        return [full_text]
    if not full_text:
        return [""] * n_members

    tokens = tokenize_atomic(full_text)
    if len(tokens) <= n_members:
        # Degenerate ultra-short text: distribute tokens left-to-right
        out = [tokens[i] if i < len(tokens) else "" for i in range(n_members - 1)]
        out.append("".join(tokens[n_members - 1:]))
        return out

    # Cumulative character offsets at each token boundary (0..len(tokens))
    cum = [0]
    for tok in tokens:
        cum.append(cum[-1] + len(tok))
    total_len = cum[-1]

    weights = [max(1, len(t or "")) for t in member_source_texts]
    total_w = sum(weights)

    # Ideal cumulative char targets for each internal split point
    targets: list[float] = []
    acc_w = 0
    for w in weights[:-1]:
        acc_w += w
        targets.append(total_len * acc_w / total_w)

    window = max(14, int(total_len * 0.15))
    split_tok_indices: list[int] = []
    prev_tok_idx = 0

    for split_no, target_char in enumerate(targets):
        remaining_splits = len(targets) - split_no
        min_tok = prev_tok_idx + 1
        max_tok = len(tokens) - remaining_splits
        if min_tok >= max_tok:
            split_tok_indices.append(min_tok)
            prev_tok_idx = min_tok
            continue

        best_idx = min_tok
        best_score = -1e18

        # Search candidates inside window; fall back to full valid range if window has none
        in_window = [
            ti for ti in range(min_tok, max_tok + 1)
            if abs(cum[ti] - target_char) <= window
        ]
        candidates = in_window if in_window else list(range(min_tok, max_tok + 1))

        for ti in candidates:
            dist = abs(cum[ti] - target_char)
            prev_tok = tokens[ti - 1]
            next_tok = tokens[ti] if ti < len(tokens) else ""

            # Determine punctuation quality at boundary ti
            tier_bonus = 0.0
            prev_char = prev_tok[-1] if prev_tok else ""
            prev2_char = tokens[ti - 2][-1] if ti >= 2 and tokens[ti - 2] else ""

            if prev_char in STRONG_BREAK:
                tier_bonus = 40.0
            elif prev_char in CLOSING_QUOTES and prev2_char in STRONG_BREAK:
                tier_bonus = 44.0
            elif prev_char in CLAUSE_BREAK:
                tier_bonus = 24.0
            elif prev_char in CLOSING_QUOTES:
                tier_bonus = 18.0
            elif prev_tok.startswith(("^{", "$^{", "〔", "[")):
                # Safe right after a superscript attached to the preceding clause
                tier_bonus = 10.0

            # Penalize bad typographic breaks
            penalty = 0.0
            if prev_char in TAIL_FORBIDDEN:
                penalty += 60.0
            if next_tok and next_tok[0] in HEAD_FORBIDDEN:
                penalty += 35.0
            if next_tok.startswith(("^{", "$^{", "〔", "[")):
                # Keep superscript bound to the character before it
                penalty += 55.0

            score = tier_bonus - penalty - (dist * 1.2)
            if score > best_score:
                best_score = score
                best_idx = ti

        split_tok_indices.append(best_idx)
        prev_tok_idx = best_idx

    parts: list[str] = []
    start_ti = 0
    for ti in split_tok_indices:
        parts.append("".join(tokens[start_ti:ti]))
        start_ti = ti
    parts.append("".join(tokens[start_ti:]))
    return parts


def shift_crosspage_punct(blocks: dict[str, str], units: list[dict[str, Any]]) -> None:
    """Move any forbidden leading punctuation at a continuation page back onto the previous page."""
    for unit in units:
        members = unit.get("members") or []
        prev_key = None
        for key in members:
            if prev_key is None:
                prev_key = key
                continue
            text = blocks.get(key, "")
            moved = ""
            while text and text[0] in HEAD_FORBIDDEN:
                moved += text[0]
                text = text[1:]
            if moved:
                blocks[prev_key] = blocks.get(prev_key, "") + moved
                blocks[key] = text
            prev_key = key


def assemble_retypeset(workspace: BookWorkspace) -> dict[str, Any]:
    """Assemble typeset_input.json directly from cleaned.json for Chinese re-typesetting mode."""
    cleaned = load_json(workspace.cleaned_json)
    if not cleaned:
        raise FileNotFoundError(f"未找到清理文件: {workspace.cleaned_json}")

    blocks: dict[str, str] = {}
    for pg in cleaned.get("pages") or []:
        for blk in pg.get("blocks") or []:
            blocks[block_key(pg["page_index"], blk["id"])] = blk["text"]

    payload = {"mode": "retypeset", "blocks": blocks, "units": []}
    atomic_write_json(workspace.typeset_input_json, payload)
    workspace.update_state(stage="assembled", mode="retypeset")
    return {
        "typeset_input_json": str(workspace.typeset_input_json),
        "total_blocks": len(blocks),
    }


def assemble_translation(
    workspace: BookWorkspace,
    *,
    output_dir: str | Path | None = None,
    allow_partial: bool = False,
) -> dict[str, Any]:
    """Combine translated batches + bypassed references via safe cross-page split and emit proofread MD."""
    cleaned = load_json(workspace.cleaned_json)
    merged = load_json(workspace.merged_units_json)
    manifest = load_json(workspace.batches_manifest)
    if not cleaned or not merged or not manifest:
        raise FileNotFoundError("缺少 cleaned.json / merged_units.json / batches/manifest.json。")

    # Collect all unit translations from batch result files
    unit_translations: dict[str, str] = {}
    for bmeta in manifest.get("batches") or []:
        bid = bmeta["batch_id"]
        res = load_json(workspace.translation_dir / f"{bid}.result.json", default={}) or {}
        for uid, val in (res.get("translations") or {}).items():
            if val:
                unit_translations[uid] = val

    # Distribute into page-level blocks
    blocks: dict[str, str] = {}
    crosspage_units_meta: list[dict[str, Any]] = []
    missing_units: list[str] = []

    for unit in merged.get("units") or []:
        uid = unit["unit_id"]
        members = unit["members"]
        if unit["kind"] == "bypass":
            for m in members:
                blocks[m["key"]] = m["text"]
            continue

        translated = (unit_translations.get(uid) or "").strip()
        if not translated:
            missing_units.append(uid)
            if not allow_partial:
                continue
            translated = f"【缺译文】{unit['text']}"

        if len(members) == 1:
            blocks[members[0]["key"]] = translated
        else:
            src_texts = [m["text"] for m in members]
            parts = split_by_ratio_safe(translated, src_texts)
            member_keys = []
            for m, part in zip(members, parts):
                blocks[m["key"]] = part
                member_keys.append(m["key"])
            crosspage_units_meta.append({"unit_id": uid, "members": member_keys})

    if missing_units and not allow_partial:
        raise RuntimeError(f"仍有 {len(missing_units)} 个缺失单元未译（示例：{missing_units[:10]}），请先补译。")

    shift_crosspage_punct(blocks, crosspage_units_meta)

    # Save translation summary & typeset_input.json
    page_range = merged.get("page_range") or [1, cleaned.get("page_count", 0)]
    summary_payload = {
        "source": cleaned.get("source", workspace.stem),
        "page_range": page_range,
        "blocks": blocks,
        "units": crosspage_units_meta,
    }
    atomic_write_json(workspace.translation_summary_json, summary_payload)

    # Fill out-of-range pages with original OCR text in typeset_input.json for full-book consistency
    typeset_blocks = dict(blocks)
    for pg in cleaned.get("pages") or []:
        for blk in pg.get("blocks") or []:
            k = block_key(pg["page_index"], blk["id"])
            if k not in typeset_blocks:
                typeset_blocks[k] = blk["text"]

    typeset_payload = {
        "mode": "translate",
        "page_range": page_range,
        "blocks": typeset_blocks,
        "units": crosspage_units_meta,
    }
    atomic_write_json(workspace.typeset_input_json, typeset_payload)

    # Emit clean proofreading Markdown to output_dir (next to source PDF by default)
    state = workspace.load_state()
    out_dir = Path(output_dir).expanduser().resolve() if output_dir else default_output_dir(state.get("source_pdf"), workspace)
    out_dir.mkdir(parents=True, exist_ok=True)
    proof_path = out_dir / f"{workspace.stem}_校对.md"

    p_start, p_end = int(page_range[0]), int(page_range[1])
    md_lines: list[str] = [f"# {workspace.stem}（校对稿）", ""]
    for pg in cleaned.get("pages") or []:
        pno = pg["page_index"] + 1
        if not (p_start <= pno <= p_end):
            continue
        marker = pg.get("printed_page") or str(pno)
        md_lines.extend(["", f"〔{marker}〕", ""])
        for blk in pg.get("blocks") or []:
            lbl = blk["label"]
            if lbl == "footnote":
                continue
            k = block_key(pg["page_index"], blk["id"])
            txt = blocks.get(k) or "【缺译文】"
            if lbl == "doc_title":
                md_lines.append(f"# {txt}")
            elif lbl == "paragraph_title":
                md_lines.append(f"## {txt}")
            else:
                md_lines.append(txt)
            md_lines.append("")

    atomic_write_text(proof_path, "\n".join(md_lines).rstrip() + "\n")
    workspace.update_state(
        stage="assembled",
        mode="translate",
        proofread_md=str(proof_path),
    )
    return {
        "summary_json": str(workspace.translation_summary_json),
        "typeset_input_json": str(workspace.typeset_input_json),
        "proofread_md": str(proof_path),
        "translated_blocks": len(blocks),
        "crosspage_units": len(crosspage_units_meta),
        "missing_units": len(missing_units),
    }
