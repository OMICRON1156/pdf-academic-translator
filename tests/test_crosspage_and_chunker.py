"""Tests for book-level cross-page merging (no 40-page cutoff), reference bypass, dynamic chunking, and Map-Reduce prep."""

from __future__ import annotations

from pathlib import Path

from pdf_translator.pipeline.analysis import prepare_analysis_inputs
from pdf_translator.pipeline.chunker import plan_translation_batches
from pdf_translator.pipeline.crosspage import (
    apply_boundary_judgments,
    build_merged_units,
    extract_boundary_candidates,
    save_boundary_plan,
)
from pdf_translator.state import atomic_write_json, resolve_book_workspace


def _make_45_page_cleaned() -> dict:
    pages = []
    for i in range(45):
        blocks = []
        if i in (0, 20):
            blocks.append({"id": 0, "label": "doc_title", "order": 0, "bbox": None, "text": f"Chapter {1 if i == 0 else 2}"})
        if i == 39:
            # Page 40 (index 39): unfinished sentence crossing into Page 41 (classic v1 bug!)
            blocks.append({
                "id": 1,
                "label": "text",
                "order": 1,
                "bbox": None,
                "text": "On page forty, the constitutional commission drafted a sweeping regulatory framework that explicitly sought to moder-",
            })
        elif i == 40:
            # Page 41 (index 40): continuation of page 40 + a bibliography block
            blocks.append({
                "id": 1,
                "label": "text",
                "order": 1,
                "bbox": None,
                "text": "nize temple governance across every provincial jurisdiction in the republic.",
            })
            blocks.append({
                "id": 2,
                "label": "reference_content",
                "order": 2,
                "bbox": None,
                "text": "Weber, Max. 1922. Economy and Society. Berkeley: University of California Press.",
            })
        elif i == 10:
            # Abbreviation period -> should be classified as ambiguous, not auto_separate!
            blocks.append({
                "id": 1,
                "label": "text",
                "order": 1,
                "bbox": None,
                "text": "Diplomatic cables reached the U.S.",
            })
        elif i == 11:
            blocks.append({
                "id": 1,
                "label": "text",
                "order": 1,
                "bbox": None,
                "text": "Legation in Beijing before sunrise.",
            })
        else:
            blocks.append({
                "id": 1,
                "label": "text",
                "order": 1,
                "bbox": None,
                "text": f"Complete academic paragraph on page {i + 1} discussing historiography and institutional change. " * 4,
            })
        pages.append({"page_index": i, "printed_page": str(i + 1), "size_pt": [595.0, 842.0], "blocks": blocks})
    return {"source": "TestMonograph", "page_count": 45, "pages": pages}


def test_book_level_crosspage_catches_page_40_to_41_and_abbreviations() -> None:
    cleaned = _make_45_page_cleaned()
    bdata = extract_boundary_candidates(cleaned, force_min_len=60)

    by_pages = {(p["page_a"], p["page_b"]): p for p in bdata["pairs"]}
    # Page 40 -> 41 hyphenated break MUST be forced_merge!
    assert by_pages[(40, 41)]["decision"] == "forced_merge"
    # Page 11 -> 12 ("U.S." -> "Legation") MUST be ambiguous for model verification!
    assert by_pages[(11, 12)]["decision"] == "ambiguous"
    # Clean complete sentences auto-separate without burning tokens
    assert by_pages[(1, 2)]["decision"] == "auto_separate"

    # Apply judgment merging (11, 12) too
    amb_id = by_pages[(11, 12)]["pair_id"]
    merged = build_merged_units(cleaned, bdata, {amb_id: True})

    # Verify hyphen join worked cleanly across page 40 -> 41
    cross_40_41 = [u for u in merged["units"] if u["page_start"] == 40 and u["page_end"] == 41]
    assert len(cross_40_41) == 1
    assert "modernize temple governance" in cross_40_41[0]["text"]
    assert cross_40_41[0]["kind"] == "crosspage"

    # Verify reference_content was marked bypass
    bypass = [u for u in merged["units"] if u["kind"] == "bypass"]
    assert len(bypass) == 1
    assert "Weber, Max." in bypass[0]["text"]


def test_dynamic_chunker_never_splits_crosspage_and_bypasses_references(tmp_path: Path) -> None:
    ws = resolve_book_workspace(workdir=tmp_path, book_id="book_chunk_test")
    ws.ensure_dirs()
    cleaned = _make_45_page_cleaned()
    atomic_write_json(ws.cleaned_json, cleaned)

    save_boundary_plan(ws, force_min_len=60)
    bdata = extract_boundary_candidates(cleaned, force_min_len=60)
    amb_pairs = [{"pair_id": p["pair_id"], "same_paragraph": True} for p in bdata["ambiguous_pairs"]]
    apply_boundary_judgments(ws, amb_pairs)

    # Save chapters so chunker attaches scoped chapter context
    atomic_write_json(
        ws.chapters_json,
        {
            "chapters": [
                {"title": "Chapter 1", "title_zh": "第一章", "start_page": 1, "summary": "第一章梗概"},
                {"title": "Chapter 2", "title_zh": "第二章", "start_page": 21, "summary": "第二章梗概"},
            ]
        },
    )

    plan = plan_translation_batches(ws, target_chars=3500, max_chars=5000)
    assert plan["batch_count"] >= 3
    assert plan["bypass_block_count"] == 1

    # Inspect all planned batches: NO reference_content inside any batch, and cross-page unit 40-41 intact!
    from pdf_translator.state import load_json
    manifest = load_json(ws.batches_manifest)
    found_cross_40_41 = False
    for bmeta in manifest["batches"]:
        bobj = load_json(bmeta["path"])
        for u in bobj["units"]:
            assert u["label"] != "reference_content"
            if u["kind"] == "crosspage" and u["pages"] == "40-41":
                found_cross_40_41 = True
                assert "modernize temple governance" in u["text"]
    assert found_cross_40_41 is True


def test_long_book_triggers_map_reduce_analysis(tmp_path: Path) -> None:
    ws = resolve_book_workspace(workdir=tmp_path, book_id="book_mr_test")
    ws.ensure_dirs()
    cleaned = _make_45_page_cleaned()
    atomic_write_json(ws.cleaned_json, cleaned)

    # Set small threshold to verify Map-Reduce chunk creation
    plan = prepare_analysis_inputs(ws, long_book_threshold=4000, map_chunk_chars=3000)
    assert plan["strategy"] == "map_reduce"
    assert plan["map_chunks_count"] >= 3
    assert (ws.analysis_dir / "map_chunks.json").is_file()
