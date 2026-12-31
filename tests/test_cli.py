"""Subprocess end-to-end CLI smoke test for skills/pdf-academic-translator/scripts/translator.py."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pymupdf

from tests.test_render_pdf_epub import _make_minimal_test_ttf

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
CLI_SCRIPT = PLUGIN_ROOT / "skills" / "pdf-academic-translator" / "scripts" / "translator.py"


def _run_cli(args: list[str], env: dict[str, str]) -> dict:
    proc = subprocess.run(
        [sys.executable, str(CLI_SCRIPT), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=True,
    )
    return json.loads(proc.stdout)


def test_cli_full_pipeline_smoke(tmp_path: Path) -> None:
    home_dir = tmp_path / "home"
    env = dict(os.environ)
    env["PDF_TRANSLATOR_HOME"] = str(home_dir)

    # 1. init
    init_res = _run_cli(["init"], env)
    assert Path(init_res["config_path"]).is_file()

    # 2. Create 2-page digital PDF and probe it
    pdf_path = tmp_path / "cli_demo.pdf"
    doc = pymupdf.open()
    for idx, body in enumerate([
        "Modern historiography emphasizes archival precision and local agency across East Asia. " * 6,
        "Consequently, scholars reexamined temple networks and civic institutions in detail. " * 6,
    ], 1):
        pg = doc.new_page(width=500, height=700)
        pg.insert_text((60, 80), f"Chapter {idx}", fontsize=16)
        pg.insert_textbox(pymupdf.Rect(60, 120, 440, 560), body, fontsize=11)
        pg.insert_text((240, 660), str(idx), fontsize=9)
    doc.save(str(pdf_path))
    doc.close()

    probe_res = _run_cli(["probe", "--pdf", str(pdf_path)], env)
    assert probe_res["page_count"] == 2
    assert probe_res["is_digital_clean"] is True
    book_dir = probe_res["book_dir"]

    # 3. extract-digital + prep
    dig_res = _run_cli(["ocr", "extract-digital", "--pdf", str(pdf_path)], env)
    assert dig_res["page_count"] == 2
    prep_res = _run_cli(["prep", "--book-dir", book_dir], env)
    assert prep_res["report"]["page_count"] == 2

    # 4. boundaries + analyze prepare/save + batch plan/submit + verify
    bnd_res = _run_cli(["boundaries", "prepare", "--book-dir", book_dir], env)
    assert bnd_res["merged_ready"] is True

    ana_prep = _run_cli(["analyze", "prepare", "--book-dir", book_dir], env)
    assert ana_prep["strategy"] == "direct"

    ch_file = tmp_path / "ch.json"
    gl_file = tmp_path / "gl.json"
    ch_file.write_text(
        json.dumps({"chapters": [{"title": "Chapter 1", "title_zh": "第一章", "start_page": 1, "summary": "导论梗概。"}]}),
        encoding="utf-8",
    )
    gl_file.write_text(
        json.dumps({"terms": [{"source": "historiography", "target": "史学史"}]}),
        encoding="utf-8",
    )
    ana_save = _run_cli(
        ["analyze", "save", "--book-dir", book_dir, "--chapters-file", str(ch_file), "--glossary-file", str(gl_file)],
        env,
    )
    assert ana_save["chapters_count"] == 1
    assert ana_save["glossary_count"] == 1

    plan_res = _run_cli(["batch", "plan", "--book-dir", book_dir], env)
    assert plan_res["batch_count"] == 1

    batch_data = json.loads((Path(book_dir) / "batches" / "B001.json").read_text(encoding="utf-8"))
    payload_file = tmp_path / "b1_pay.json"
    zh_lines = [{"unit_id": u["unit_id"], "text": f"测试译文：{u['unit_id']}。"} for u in batch_data["units"]]
    payload_file.write_text(json.dumps({"translations": zh_lines}, ensure_ascii=False), encoding="utf-8")

    sub_res = _run_cli(
        ["batch", "submit", "--book-dir", book_dir, "--batch-id", "B001", "--payload-file", str(payload_file)],
        env,
    )
    assert sub_res["status"] == "ok"

    ver_res = _run_cli(["verify", "--book-dir", book_dir], env)
    assert ver_res["ok"] is True

    # 5. assemble + build all (PDF + EPUB next to source PDF!)
    asm_res = _run_cli(["assemble", "--book-dir", book_dir, "--mode", "translate"], env)
    assert Path(asm_res["proofread_md"]).parent == tmp_path

    fonts_dir = _make_minimal_test_ttf(tmp_path / "cli_fonts", "第一章测试译文：u0000123456789。")
    bld_res = _run_cli(
        ["build", "--book-dir", book_dir, "--target", "all", "--fonts-dir", str(fonts_dir)],
        env,
    )
    assert Path(bld_res["pdf"]["output_path"]).is_file()
    assert Path(bld_res["epub"]["output_path"]).is_file()
    assert Path(bld_res["pdf"]["output_path"]).parent == tmp_path

    st_res = _run_cli(["status", "--book-dir", book_dir], env)
    assert st_res["state"]["stage"] == "built"
