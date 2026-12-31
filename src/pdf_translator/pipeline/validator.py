"""Deterministic batch translation validator, atomic persistence, safety-block recorder, and refill planner."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from ..state import BookWorkspace, atomic_write_json, load_json, now_iso

_WS_RE = re.compile(r"\s+")
_SUP_MARKER_RE = re.compile(r"(?:\$?\^\{([0-9]{1,4})\}\$?|[⁰¹²³⁴⁵⁶⁷⁸⁹]+|〔([0-9]{1,4})〕|\[([0-9]{1,4})\])")


def _norm_for_repeat(s: str) -> str:
    return _WS_RE.sub("", s or "")


def _detect_repetitions(translations: dict[str, str]) -> list[str]:
    counts: dict[str, int] = {}
    for val in translations.values():
        n = _norm_for_repeat(val)
        if len(n) > 12:
            counts[n] = counts.get(n, 0) + 1
    return [v[:40] for v, c in counts.items() if c >= 3]


def _parse_translation_payload(raw: Any) -> dict[str, str]:
    """Normalize either [{unit_id, text}] or {translations: ...} or {unit_id: text}."""
    if isinstance(raw, dict):
        if "translations" in raw:
            raw = raw["translations"]
        else:
            return {str(k).strip(): str(v or "").strip() for k, v in raw.items() if str(k).strip()}

    out: dict[str, str] = {}
    if isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            uid = str(item.get("unit_id") or item.get("id") or "").strip()
            txt = str(item.get("text") or item.get("translation") or "").strip()
            if uid:
                out[uid] = txt
    return out


def batch_result_path(workspace: BookWorkspace, batch_id: str) -> Path:
    return workspace.translation_dir / f"{batch_id}.result.json"


def submit_batch_translation(
    workspace: BookWorkspace,
    batch_id: str,
    raw_payload: Any,
    *,
    expected_unit_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Validate structured subagent output and merge atomically into batch result JSON."""
    batch_file = workspace.batches_dir / f"{batch_id}.json"
    batch_data = load_json(batch_file)
    if not batch_data:
        raise FileNotFoundError(f"未找到批次文件: {batch_file}")

    all_units = {u["unit_id"]: u for u in batch_data.get("units") or []}
    target_ids = list(expected_unit_ids) if expected_unit_ids else list(all_units.keys())
    incoming = _parse_translation_payload(raw_payload)

    res_path = batch_result_path(workspace, batch_id)
    existing = load_json(res_path, default={}) or {}
    saved_map: dict[str, str] = dict(existing.get("translations") or {})
    manual_ids: set[str] = set(existing.get("manual_review_ids") or [])

    missing_ids: list[str] = []
    empty_ids: list[str] = []
    warnings: list[str] = []

    for uid in target_ids:
        if uid not in incoming:
            if not saved_map.get(uid):
                missing_ids.append(uid)
            continue
        val = incoming[uid].strip()
        if not val:
            empty_ids.append(uid)
            continue
        saved_map[uid] = val
        manual_ids.discard(uid)

        # Light sanity check: warn (never fail) if source had clear superscript markers dropped
        src_text = all_units.get(uid, {}).get("text", "")
        if _SUP_MARKER_RE.search(src_text) and not _SUP_MARKER_RE.search(val):
            warnings.append(f"{uid}: 原文含上标/编号标记但译文未见对应标记")

    repeated = _detect_repetitions({uid: saved_map[uid] for uid in target_ids if uid in saved_map})
    if repeated:
        warnings.append(f"检测到疑似重复译文片段: {repeated[:3]}")

    overall_missing = [uid for uid in all_units if not (saved_map.get(uid) or "").strip()]
    status = "ok" if not overall_missing and not repeated else "partial"

    result_obj = {
        "batch_id": batch_id,
        "status": status,
        "updated_at": now_iso(),
        "total_units": len(all_units),
        "translated_count": len(all_units) - len(overall_missing),
        "missing_ids": overall_missing,
        "manual_review_ids": sorted(manual_ids),
        "warnings": warnings,
        "translations": saved_map,
    }
    atomic_write_json(res_path, result_obj)
    workspace.log(
        "translate",
        f"[{batch_id}] 校验落盘完成：状态={status}，已译 {result_obj['translated_count']}/{len(all_units)}，缺漏 {len(overall_missing)}",
    )
    return {
        "batch_id": batch_id,
        "status": status,
        "translated_count": result_obj["translated_count"],
        "total_units": len(all_units),
        "missing_ids": overall_missing,
        "empty_ids": empty_ids,
        "repeated": repeated,
        "warnings": warnings,
    }


def mark_batch_manual_review(
    workspace: BookWorkspace,
    batch_id: str,
    reason: str,
    *,
    only_unit_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Preserve original text with manual-review marker when safety filters block a batch/unit."""
    batch_data = load_json(workspace.batches_dir / f"{batch_id}.json")
    if not batch_data:
        raise FileNotFoundError(f"未找到批次文件: {batch_id}")

    all_units = batch_data.get("units") or []
    target_set = set(only_unit_ids) if only_unit_ids else {u["unit_id"] for u in all_units}

    res_path = batch_result_path(workspace, batch_id)
    existing = load_json(res_path, default={}) or {}
    saved_map: dict[str, str] = dict(existing.get("translations") or {})
    manual_ids: set[str] = set(existing.get("manual_review_ids") or [])

    review_records: list[dict[str, Any]] = load_json(workspace.manual_review_json, default=[]) or []
    existing_keys = {(r.get("batch_id"), r.get("unit_id")) for r in review_records}

    marked = 0
    for u in all_units:
        uid = u["unit_id"]
        if uid not in target_set:
            continue
        if saved_map.get(uid) and not saved_map[uid].startswith("【待人工复核】"):
            continue
        saved_map[uid] = f"【待人工复核】{u['text']}"
        manual_ids.add(uid)
        marked += 1
        if (batch_id, uid) not in existing_keys:
            review_records.append({
                "batch_id": batch_id,
                "unit_id": uid,
                "pages": u.get("pages", ""),
                "reason": reason,
                "source_preview": u["text"][:160],
                "recorded_at": now_iso(),
            })

    overall_missing = [u["unit_id"] for u in all_units if not (saved_map.get(u["unit_id"]) or "").strip()]
    result_obj = {
        "batch_id": batch_id,
        "status": "manual_review",
        "updated_at": now_iso(),
        "total_units": len(all_units),
        "translated_count": len(all_units) - len(overall_missing),
        "missing_ids": overall_missing,
        "manual_review_ids": sorted(manual_ids),
        "warnings": [f"人工复核标记: {reason}"],
        "translations": saved_map,
    }
    atomic_write_json(res_path, result_obj)
    atomic_write_json(workspace.manual_review_json, review_records)
    workspace.log("translate", f"[{batch_id}] 已标记 {marked} 个单元为待人工复核（原因：{reason}）")
    return {"batch_id": batch_id, "marked_count": marked, "reason": reason}


def verify_all_batches(workspace: BookWorkspace) -> dict[str, Any]:
    """Audit all planned batches and build context-windowed refill tasks for any missing units."""
    manifest = load_json(workspace.batches_manifest)
    if not manifest:
        raise FileNotFoundError(f"未找到批次清单: {workspace.batches_manifest}")

    total_units = 0
    translated_units = 0
    missing_total = 0
    manual_review_total = 0
    batch_reports: list[dict[str, Any]] = []
    refill_tasks: list[dict[str, Any]] = []

    for bmeta in manifest.get("batches") or []:
        bid = bmeta["batch_id"]
        bdata = load_json(bmeta["path"]) or {}
        units = bdata.get("units") or []
        total_units += len(units)

        res = load_json(batch_result_path(workspace, bid), default={}) or {}
        trans_map = res.get("translations") or {}
        manual_ids = set(res.get("manual_review_ids") or [])
        missing_ids = [u["unit_id"] for u in units if not (trans_map.get(u["unit_id"]) or "").strip()]

        translated_units += len(units) - len(missing_ids)
        missing_total += len(missing_ids)
        manual_review_total += len(manual_ids)

        batch_reports.append({
            "batch_id": bid,
            "status": res.get("status", "pending"),
            "total": len(units),
            "translated": len(units) - len(missing_ids),
            "missing": len(missing_ids),
            "manual_review": len(manual_ids),
        })

        if missing_ids:
            missing_set = set(missing_ids)
            items_with_ctx = []
            for idx, u in enumerate(units):
                if u["unit_id"] not in missing_set:
                    continue
                prev_ctx = units[idx - 1]["text"][-260:] if idx > 0 else ""
                next_ctx = units[idx + 1]["text"][:260] if idx + 1 < len(units) else ""
                items_with_ctx.append({
                    "unit_id": u["unit_id"],
                    "kind": u["kind"],
                    "label": u["label"],
                    "pages": u["pages"],
                    "prev_context": prev_ctx,
                    "text": u["text"],
                    "next_context": next_ctx,
                })
            refill_tasks.append({
                "batch_id": bid,
                "missing_ids": missing_ids,
                "chapter_context": bdata.get("chapter_context", ""),
                "glossary": bdata.get("glossary", []),
                "units": items_with_ctx,
            })

    ok = missing_total == 0
    report = {
        "ok": ok,
        "total_translatable_units": total_units,
        "bypass_block_count": manifest.get("bypass_block_count", 0),
        "translated_units": translated_units,
        "missing_units": missing_total,
        "manual_review_units": manual_review_total,
        "batches": batch_reports,
        "refill_tasks": refill_tasks,
    }
    workspace.update_state(
        stage="verified" if ok else "translate_partial",
        missing_units=missing_total,
        manual_review_units=manual_review_total,
    )
    return report
