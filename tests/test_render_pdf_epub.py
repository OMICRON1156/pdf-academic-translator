"""End-to-end rendering tests: same-page PDF, arbitrary-range stitching, EPUB bidirectional footnotes, and Chinese re-typeset."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pymupdf
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen

from pdf_translator.pipeline.assembler import assemble_retypeset, assemble_translation
from pdf_translator.pipeline.chunker import plan_translation_batches
from pdf_translator.pipeline.cleaner import clean_raw_pages, save_cleaned_to_workspace
from pdf_translator.pipeline.crosspage import save_boundary_plan
from pdf_translator.pipeline.validator import submit_batch_translation
from pdf_translator.render.epub_builder import build_epub
from pdf_translator.render.pdf_stitch import stitch_range_with_original
from pdf_translator.render.pdf_typeset import typeset_pdf
from pdf_translator.state import atomic_write_json, resolve_book_workspace


def _make_minimal_test_ttf(dst_dir: Path, chars: str) -> Path:
    """Build lightweight valid TrueType fonts offline so PDF typesetting tests need zero network."""
    dst_dir.mkdir(parents=True, exist_ok=True)
    unique_chars = sorted(set(chars + " \u30000123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz，。！？；：（）《》“”‘’—…〔〕【】缺译文待人工复核"))
    glyph_order = [".notdef"] + [f"u{ord(c):04X}" for c in unique_chars]
    cmap = {ord(c): f"u{ord(c):04X}" for c in unique_chars}

    def _box_glyph(w: int) -> object:
        pen = TTGlyphPen(None)
        pen.moveTo((50, 0))
        pen.lineTo((w - 50, 0))
        pen.lineTo((w - 50, 700))
        pen.lineTo((50, 700))
        pen.closePath()
        return pen.glyph()

    glyphs = {".notdef": _box_glyph(500)}
    metrics = {".notdef": (500, 50)}
    for c in unique_chars:
        gname = f"u{ord(c):04X}"
        adv = 1000 if ord(c) >= 0x2E80 else 550
        glyphs[gname] = _box_glyph(adv)
        metrics[gname] = (adv, 40)

    for fname in ("SourceHanSerifSC-Regular.ttf", "SourceHanSerifSC-Heavy.ttf"):
        fb = FontBuilder(1000, isTTF=True)
        fb.setupGlyphOrder(glyph_order)
        fb.setupCharacterMap(cmap)
        fb.setupGlyf(glyphs)
        fb.setupHorizontalMetrics(metrics)
        fb.setupHorizontalHeader(ascent=880, descent=-120)
        fb.setupNameTable({"familyName": fname, "styleName": "Regular"})
        fb.setupOS2(sTypoAscender=880, sTypoDescender=-120, usWinAscent=880, usWinDescent=120)
        fb.setupPost()
        fb.save(str(dst_dir / fname))
    return dst_dir


def _make_original_6p_pdf(path: Path) -> Path:
    doc = pymupdf.open()
    for i in range(1, 7):
        pg = doc.new_page(width=500, height=700)
        pg.insert_text((72, 100), f"ORIGINAL_PAGE_{i}", fontsize=14)
    doc.save(str(path))
    doc.close()
    return path


def test_end_to_end_translation_pdf_stitch_and_epub_footnotes(tmp_path: Path) -> None:
    orig_pdf = _make_original_6p_pdf(tmp_path / "academic_book.pdf")
    ws = resolve_book_workspace(workdir=tmp_path / "ws", source_path=orig_pdf)
    ws.ensure_dirs()
    ws.update_state(source_pdf=str(orig_pdf))

    # Build 6-page cleaned book; translate pages 2-4 to verify both full layout & arbitrary-range stitching!
    pages = []
    for i in range(6):
        blocks = []
        if i == 1:
            blocks = [
                {"id": 0, "label": "doc_title", "order": 0, "bbox": None, "text": "Chapter 1: State and Religion"},
                {"id": 1, "label": "text", "order": 1, "bbox": None, "text": "The modern state reshaped local temple life^{1} and continued across the page boundary without ending"},
                {"id": 2, "label": "footnote", "order": 2, "bbox": None, "text": "1. Archival dossier No. 42, Nanjing 1928."},
            ]
        elif i == 2:
            blocks = [
                {"id": 0, "label": "text", "order": 0, "bbox": None, "text": "into the institutional reforms of the early twentieth century^{2}."},
                {"id": 1, "label": "footnote", "order": 1, "bbox": None, "text": "2. Municipal Gazette, vol. 3, p. 18."},
                {"id": 2, "label": "footnote", "order": 2, "bbox": None, "text": "99. An orphan footnote whose body marker was missed by OCR."},
            ]
        elif i == 3:
            blocks = [
                {"id": 0, "label": "reference_content", "order": 0, "bbox": None, "text": "Smith, Alice. 2010. Institutional Change in Modern History. Academic Press."},
            ]
        else:
            blocks = [{"id": 0, "label": "text", "order": 0, "bbox": None, "text": f"Outside page {i + 1}."}]
        pages.append({"page_index": i, "printed_page": str(i + 1), "size_pt": [500.0, 700.0], "blocks": blocks})

    atomic_write_json(ws.cleaned_json, {"source": "academic_book", "page_count": 6, "pages": pages})
    atomic_write_json(
        ws.chapters_json,
        {"chapters": [{"title": "Chapter 1: State and Religion", "title_zh": "第一章 国家与宗教", "start_page": 2, "summary": "讨论现代国家与宗教空间转型。"}]},
    )

    save_boundary_plan(ws, page_range=(2, 4), force_min_len=30)
    plan_translation_batches(ws)

    # Submit translated units for range 2-4 (u00001 title, u00002 crosspage p2-p3, u00003 fn1, u00004 fn2, u00005 fn99; ref bypassed!)
    zh_samples = [
        ("u00001", "第一章 国家与宗教"),
        ("u00002", "现代国家重塑了地方庙宇生活^{1}，这一制度性转型一直延续到二十世纪初的现代行政改革之中^{2}。"),
        ("u00003", "1. 南京档案第42号，1928年。"),
        ("u00004", "2. 《市政公报》第3卷，第18页。"),
        ("u00005", "99. 一条正文上标缺失但仍应完整保留的孤立脚注。"),
    ]
    sub = submit_batch_translation(ws, "B001", {"translations": [{"unit_id": u, "text": t} for u, t in zh_samples]})
    assert sub["status"] == "ok"

    asm = assemble_translation(ws, output_dir=tmp_path)
    assert asm["crosspage_units"] == 1
    assert Path(asm["proofread_md"]).is_file()

    # Create synthetic TTF fonts covering all translated characters
    all_chars = "".join(t for _, t in zh_samples) + "SmithAlice2010InstitutionalChangeinModernHistoryAcademicPress"
    fonts_dir = _make_minimal_test_ttf(tmp_path / "test_fonts", all_chars)

    # Typeset pages 2-4 only, then stitch back into 6-page original PDF!
    range_pdf = ws.typeset_dir / "range_2_4.pdf"
    ts_res = typeset_pdf(
        cleaned_path=ws.cleaned_json,
        typeset_input_path=ws.typeset_input_json,
        output_path=range_pdf,
        fonts_dir=fonts_dir,
        subset_dir=ws.font_subset_dir,
        page_range_str="2-4",
    )
    assert ts_res["page_count"] == 3
    assert ts_res["missing_blocks"] == 0
    assert ts_res["truncated_pages"] == []

    stitched_pdf = tmp_path / "academic_book_中文翻译.pdf"
    st_res = stitch_range_with_original(
        typeset_pdf=range_pdf,
        original_pdf=orig_pdf,
        start_page=2,
        end_page=4,
        output_pdf=stitched_pdf,
    )
    assert st_res["total_pages"] == 6
    assert st_res["prefix_original_pages"] == 1
    assert st_res["suffix_original_pages"] == 2

    # Verify page 1, 5, 6 remain original and page 2 has Chinese translation
    check_doc = pymupdf.open(str(stitched_pdf))
    assert "ORIGINAL_PAGE_1" in check_doc[0].get_text()
    assert "国家与宗教" in check_doc[1].get_text()
    assert "ORIGINAL_PAGE_5" in check_doc[4].get_text()
    assert "ORIGINAL_PAGE_6" in check_doc[5].get_text()
    check_doc.close()

    # Build EPUB and verify bidirectional chapter-end footnotes!
    epub_path = tmp_path / "academic_book_中文翻译.epub"
    epub_res = build_epub(
        cleaned_path=ws.cleaned_json,
        typeset_input_path=ws.typeset_input_json,
        output_path=epub_path,
        chapters_path=ws.chapters_json,
        title="国家与宗教",
    )
    assert epub_res["chapters_count"] == 1
    assert epub_res["footnotes_total"] == 3
    assert epub_res["footnotes_linked"] == 2  # fn 1 & fn 2 linked, orphan fn 99 preserved unlinked!

    with zipfile.ZipFile(epub_path, "r") as zf:
        chap_xml = zf.read("EPUB/chap_001.xhtml").decode("utf-8")
    assert 'class="footnotes"' in chap_xml
    assert 'href="#fn-c001-n001"' in chap_xml
    assert 'id="fn-c001-n001"' in chap_xml
    assert 'href="#fnref-c001-n001"' in chap_xml  # back-link
    assert 'href="#fn-c001-n002"' in chap_xml
    assert 'href="#fnref-c001-n002"' in chap_xml
    assert "孤立脚注" in chap_xml  # orphan footnote preserved!


def test_chinese_vertical_traditional_retypeset_mode(tmp_path: Path) -> None:
    ws = resolve_book_workspace(workdir=tmp_path / "ws_zh", book_id="trad_zh_test")
    raw_pages = [{
        "prunedResult": {
            "width": 500,
            "height": 700,
            "parsing_res_list": [
                {"block_id": 0, "block_label": "doc_title", "block_order": 0, "block_content": "第一編 宗教與現代性"},
                {"block_id": 1, "block_label": "vertical_text", "block_order": 1, "block_content": "民國時期之國家體制與社會轉型，實為歷史研究之關鍵問題。"},
                {"block_id": 2, "block_label": "number", "block_order": 2, "block_content": "1"},
            ],
        },
        "markdown": None,
    }]
    cleaned_doc, report = clean_raw_pages(raw_pages=raw_pages, source_name="TradBook", simplify=True)
    save_cleaned_to_workspace(ws, cleaned_doc, report)

    texts = [b["text"] for b in cleaned_doc["pages"][0]["blocks"]]
    assert "第一编 宗教与现代性" in texts[0]
    assert "民国时期之国家体制与社会转型" in texts[1]

    assemble_retypeset(ws)
    fonts_dir = _make_minimal_test_ttf(tmp_path / "zh_fonts", "".join(texts))
    out_pdf = tmp_path / "TradBook_重排版.pdf"
    res = typeset_pdf(
        cleaned_path=ws.cleaned_json,
        typeset_input_path=ws.typeset_input_json,
        output_path=out_pdf,
        fonts_dir=fonts_dir,
        subset_dir=ws.font_subset_dir,
    )
    assert res["page_count"] == 1
    assert res["truncated_pages"] == []
    doc = pymupdf.open(str(out_pdf))
    extracted = doc[0].get_text()
    doc.close()
    assert "宗教与现代性" in extracted
    assert "民国时期" in extracted
