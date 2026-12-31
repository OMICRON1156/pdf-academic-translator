"""Tests for safe cross-page split-back (protecting superscripts/quotes/Latin terms) and batch validator."""

from __future__ import annotations

from pathlib import Path

from pdf_translator.pipeline.assembler import shift_crosspage_punct, split_by_ratio_safe
from pdf_translator.pipeline.chunker import plan_translation_batches
from pdf_translator.pipeline.crosspage import save_boundary_plan
from pdf_translator.pipeline.validator import (
    mark_batch_manual_review,
    submit_batch_translation,
    verify_all_batches,
)
from pdf_translator.state import atomic_write_json, load_json, resolve_book_workspace


def test_split_by_ratio_safe_never_slices_superscript_or_quotes() -> None:
    full_zh = (
        "十九世纪末的国家治理转型并非孤立事件，马克斯·韦伯（Weber 1922）在《经济与社会》中对此已有经典论述^{12}。"
        "地方庙宇与宗教团体面对现代行政体制的扩张，既采取了制度性顺应，也通过礼仪重组保存了社群自主空间——"
        "这一双重张力构成了近代宗教政策史的核心线索^{13}。"
    )
    # Test multiple split ratios, including ones that land directly on ^{12}, (Weber 1922), and ——
    for ratio in [(45, 55), (50, 50), (52, 48), (55, 45), (30, 35, 35)]:
        src_dummies = ["a" * r for r in ratio]
        parts = split_by_ratio_safe(full_zh, src_dummies)
        assert len(parts) == len(ratio)
        # 100% lossless invariant
        assert "".join(parts) == full_zh
        # Superscript tokens & em-dash must remain completely intact inside a single fragment
        assert any("^{12}" in p for p in parts)
        assert any("^{13}" in p for p in parts)
        assert any("——" in p for p in parts)
        assert any("Weber" in p for p in parts)
        # No fragment should begin with an orphaned closing brace or forbidden punctuation
        for p in parts[1:]:
            assert not p.startswith("}")
            assert not p.startswith("^{")


def test_shift_crosspage_punct_moves_leading_comma() -> None:
    blocks = {"p001_b1": "现代国家试图重塑宗教空间", "p002_b1": "，但地方社群仍保持相当弹性。"}
    units = [{"members": ["p001_b1", "p002_b1"]}]
    shift_crosspage_punct(blocks, units)
    assert blocks["p001_b1"].endswith("，")
    assert not blocks["p002_b1"].startswith("，")


def test_validator_refill_and_manual_review(tmp_path: Path) -> None:
    ws = resolve_book_workspace(workdir=tmp_path, book_id="book_val_test")
    ws.ensure_dirs()
    cleaned = {
        "source": "ValBook",
        "page_count": 2,
        "pages": [
            {
                "page_index": 0,
                "printed_page": "1",
                "size_pt": [595.0, 842.0],
                "blocks": [
                    {"id": 0, "label": "doc_title", "order": 0, "bbox": None, "text": "Introduction"},
                    {"id": 1, "label": "text", "order": 1, "bbox": None, "text": "First complete sentence on page one."},
                    {"id": 2, "label": "text", "order": 2, "bbox": None, "text": "Second complete sentence on page one."},
                ],
            },
            {
                "page_index": 1,
                "printed_page": "2",
                "size_pt": [595.0, 842.0],
                "blocks": [
                    {"id": 0, "label": "text", "order": 0, "bbox": None, "text": "Third complete sentence on page two."},
                ],
            },
        ],
    }
    atomic_write_json(ws.cleaned_json, cleaned)
    save_boundary_plan(ws)
    plan_translation_batches(ws)

    # Submit partial batch (deliberately omit u00003)
    sub1 = submit_batch_translation(
        ws,
        "B001",
        {
            "translations": [
                {"unit_id": "u00001", "text": "导论"},
                {"unit_id": "u00002", "text": "第一页的第一句完整译文。"},
                {"unit_id": "u00004", "text": "第二页的第三句完整译文。"},
            ]
        },
    )
    assert sub1["status"] == "partial"
    assert sub1["missing_ids"] == ["u00003"]

    # Verify builds context-windowed refill task for u00003
    ver1 = verify_all_batches(ws)
    assert ver1["ok"] is False
    assert ver1["missing_units"] == 1
    assert len(ver1["refill_tasks"]) == 1
    refill_u = ver1["refill_tasks"][0]["units"][0]
    assert refill_u["unit_id"] == "u00003"
    assert "First complete sentence" in refill_u["prev_context"]
    assert "Third complete sentence" in refill_u["next_context"]

    # Submit refill only for u00003 -> prior units preserved, status becomes ok!
    sub2 = submit_batch_translation(
        ws,
        "B001",
        {"translations": [{"unit_id": "u00003", "text": "第一页的第二句完整译文。"}]},
        expected_unit_ids=["u00003"],
    )
    assert sub2["status"] == "ok"
    assert sub2["missing_ids"] == []

    ver2 = verify_all_batches(ws)
    assert ver2["ok"] is True

    # Test safety-block manual review marker on a separate unit
    mark_batch_manual_review(ws, "B001", "PROHIBITED_CONTENT", only_unit_ids=["u00004"])
    # Existing good translation isn't clobbered; mark a truly missing one instead:
    res_obj = load_json(ws.translation_dir / "B001.result.json")
    del res_obj["translations"]["u00004"]
    atomic_write_json(ws.translation_dir / "B001.result.json", res_obj)
    mark_batch_manual_review(ws, "B001", "PROHIBITED_CONTENT", only_unit_ids=["u00004"])
    res_after = load_json(ws.translation_dir / "B001.result.json")
    assert res_after["translations"]["u00004"].startswith("【待人工复核】")
    reviews = load_json(ws.manual_review_json)
    assert len(reviews) == 1 and reviews[0]["unit_id"] == "u00004"
