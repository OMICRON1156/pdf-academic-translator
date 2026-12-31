"""Tests for pure-HTTP PaddleOCR client, multi-token rotation, resume cache, importers, and digital PDF."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pymupdf
import pytest

from pdf_translator.ocr.digital_pdf import extract_digital_pages, probe_pdf
from pdf_translator.ocr.importer import import_ocr_sources
from pdf_translator.ocr.paddle_http import probe_token_connection
from pdf_translator.ocr.runner import run_ocr_for_pdf
from pdf_translator.state import resolve_book_workspace


def _make_sample_pdf(path: Path, pages_text: list[str], *, with_toc: bool = False) -> Path:
    doc = pymupdf.open()
    for i, body in enumerate(pages_text, 1):
        pg = doc.new_page(width=595, height=842)
        pg.insert_text((72, 90), f"Chapter {i}: Academic Heading", fontsize=16)
        pg.insert_textbox(pymupdf.Rect(72, 130, 520, 620), body, fontsize=11)
        pg.insert_textbox(pymupdf.Rect(72, 690, 520, 760), f"{i}. Sample footnote on page {i}.", fontsize=8.5)
        pg.insert_text((290, 810), str(i), fontsize=9)
    if with_toc:
        doc.set_toc([[1, f"Chapter {i}", i] for i in range(1, len(pages_text) + 1)])
    doc.save(str(path))
    doc.close()
    return path


def _fake_jsonl_for_pages(n_pages: int) -> str:
    lines = []
    for i in range(n_pages):
        obj = {
            "result": {
                "layoutParsingResults": [{
                    "prunedResult": {
                        "width": 595,
                        "height": 842,
                        "parsing_res_list": [
                            {"block_id": 0, "block_label": "text", "block_order": 0, "block_content": f"OCR page {i + 1}"},
                            {"block_id": 1, "block_label": "number", "block_order": 1, "block_content": str(i + 1)},
                        ],
                    },
                    "markdown": {"text": f"OCR page {i + 1}"},
                }]
            }
        }
        lines.append(json.dumps(obj))
    return "\n".join(lines) + "\n"


@pytest.mark.asyncio
async def test_paddle_http_token_rotation_and_resume_cache(tmp_path: Path) -> None:
    pdf_path = _make_sample_pdf(
        tmp_path / "sample.pdf",
        ["First page content. " * 20, "Second page content. " * 20, "Third page content. " * 20],
    )
    ws = resolve_book_workspace(workdir=tmp_path / "ws", source_path=pdf_path)

    calls = {"submit": 0, "poll": 0, "fetch": 0, "presigned_had_auth": False}
    job_pages: dict[str, int] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        auth = request.headers.get("authorization", "")

        if url.startswith("https://cdn.example.test/result/"):
            calls["fetch"] += 1
            if "authorization" in {k.lower() for k in request.headers.keys()}:
                calls["presigned_had_auth"] = True
            jid = url.rsplit("/", 1)[-1].replace(".jsonl", "")
            return httpx.Response(200, text=_fake_jsonl_for_pages(job_pages[jid]))

        if request.method == "POST" and url.endswith("/api/v2/ocr/jobs"):
            calls["submit"] += 1
            # Simulate token_1 hitting HTTP 429 quota exceeded
            if auth == "Bearer secret_token_exhausted_111":
                return httpx.Response(429, json={"code": 429, "msg": "Daily quota reached"})
            # Inspect uploaded chunk PDF page count dynamically
            body = request.content
            marker = b"application/pdf\r\n\r\n"
            pdf_start = body.find(marker) + len(marker)
            pdf_end = body.rfind(b"\r\n--")
            chunk_doc = pymupdf.open(stream=body[pdf_start:pdf_end], filetype="pdf")
            n_pg = chunk_doc.page_count
            chunk_doc.close()
            jid = f"job_{calls['submit']}"
            job_pages[jid] = n_pg
            return httpx.Response(200, json={"code": 0, "data": {"jobId": jid}})

        if request.method == "GET" and "/api/v2/ocr/jobs/" in url:
            calls["poll"] += 1
            jid = url.rsplit("/", 1)[-1]
            if calls["poll"] % 2 == 1:
                return httpx.Response(200, json={"code": 0, "data": {"state": "running"}})
            return httpx.Response(
                200,
                json={"code": 0, "data": {"state": "done", "resultUrl": {"jsonUrl": f"https://cdn.example.test/result/{jid}.jsonl"}}},
            )

        return httpx.Response(404, json={"msg": "not found"})

    transport = httpx.MockTransport(handler)
    tokens = ["secret_token_exhausted_111", "secret_token_healthy_222"]

    # Run 1: token 1 hits 429, rotates to token 2, completes 2 segments (chunk_pages=2 -> 2+1 pages)
    res1 = await run_ocr_for_pdf(
        pdf_path=pdf_path,
        workspace=ws,
        tokens=tokens,
        chunk_pages=2,
        concurrency=1,
        base_url="https://api.example.test",
        initial_poll_interval=0.01,
        retry_delay_sec=0.01,
        transport=transport,
    )
    assert res1["ok"] is True
    assert res1["total_pages"] == 3
    assert res1["cached_segments"] == 0
    assert calls["presigned_had_auth"] is False

    # Verify secrets never leaked into ocr.log
    log_text = (ws.logs_dir / "ocr.log").read_text(encoding="utf-8")
    assert "secret_token_exhausted_111" not in log_text
    assert "secret_token_healthy_222" not in log_text

    # Run 2: resume cache hits 100% -> zero additional HTTP submits!
    submits_after_run1 = calls["submit"]
    res2 = await run_ocr_for_pdf(
        pdf_path=pdf_path,
        workspace=ws,
        tokens=tokens,
        chunk_pages=2,
        concurrency=1,
        base_url="https://api.example.test",
        initial_poll_interval=0.01,
        transport=transport,
    )
    assert res2["ok"] is True
    assert res2["cached_segments"] == 2
    assert calls["submit"] == submits_after_run1


@pytest.mark.asyncio
async def test_zero_quota_token_probe() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        auth = request.headers.get("authorization", "")
        if "valid" in auth:
            return httpx.Response(404, json={"msg": "job not found"})
        if "exhausted" in auth:
            return httpx.Response(429, json={"msg": "limit exceeded"})
        return httpx.Response(401, json={"msg": "unauthorized"})

    transport = httpx.MockTransport(handler)
    r_ok = await probe_token_connection("tok_valid_123456", base_url="https://api.test", transport=transport)
    r_429 = await probe_token_connection("tok_exhausted_123", base_url="https://api.test", transport=transport)
    r_401 = await probe_token_connection("tok_bad_123456", base_url="https://api.test", transport=transport)

    assert r_ok["ok"] is True and r_ok["status"] == "ready"
    assert r_429["ok"] is False and r_429["status"] == "exhausted"
    assert r_401["ok"] is False and r_401["status"] == "invalid"


def test_import_all_ocr_formats(tmp_path: Path) -> None:
    # 1. PaddleOCR Web JSON
    web_json = tmp_path / "web.json"
    web_json.write_text(
        json.dumps([{"prunedResult": {"parsing_res_list": [{"block_id": 0, "block_label": "text", "block_content": "Web A"}]}, "markdown": None}]),
        encoding="utf-8",
    )
    pages_web, fmt_web = import_ocr_sources([web_json])
    assert fmt_web == "paddle_web_json"
    assert isinstance(pages_web, list) and len(pages_web) == 1

    # 2. PaddleOCR API JSONL
    api_jsonl = tmp_path / "seg_001.jsonl"
    api_jsonl.write_text(_fake_jsonl_for_pages(2), encoding="utf-8")
    pages_jsonl, fmt_jsonl = import_ocr_sources([api_jsonl])
    assert fmt_jsonl == "paddle_jsonl"
    assert isinstance(pages_jsonl, list) and len(pages_jsonl) == 2

    # 3. unSCAN JSON (out-of-order page_index sorted automatically)
    unscan_json = tmp_path / "unscan_cache.json"
    unscan_json.write_text(
        json.dumps({
            "pages": [
                {"page_index": 1, "engine": "PP-StructureV3", "prunedResult": {"parsing_res_list": [{"block_id": 0, "block_label": "text", "block_content": "P2"}]}},
                {"page_index": 0, "engine": "PP-StructureV3", "prunedResult": {"parsing_res_list": [{"block_id": 0, "block_label": "text", "block_content": "P1"}]}},
            ]
        }),
        encoding="utf-8",
    )
    pages_unscan, fmt_unscan = import_ocr_sources([unscan_json])
    assert fmt_unscan == "unscan_json"
    assert isinstance(pages_unscan, list) and len(pages_unscan) == 2
    assert pages_unscan[0]["prunedResult"]["parsing_res_list"][0]["block_content"] == "P1"

    # 4. Already-cleaned JSON
    cleaned_json = tmp_path / "cleaned.json"
    cleaned_json.write_text(
        json.dumps({"source": "Demo", "page_count": 1, "pages": [{"page_index": 0, "printed_page": "1", "size_pt": [595, 842], "blocks": []}]}),
        encoding="utf-8",
    )
    cleaned_obj, fmt_cleaned = import_ocr_sources([cleaned_json])
    assert fmt_cleaned == "cleaned_json"
    assert isinstance(cleaned_obj, dict) and cleaned_obj["page_count"] == 1


def test_digital_pdf_probe_and_extract(tmp_path: Path) -> None:
    pdf_path = _make_sample_pdf(
        tmp_path / "digital_monograph.pdf",
        [
            "Modern historical scholarship examines the institutional transformation of religion and statecraft across nineteenth-century East Asia. " * 6,
            "Furthermore, archival evidence demonstrates how local temples negotiated with municipal reformers over property rights and ritual autonomy. " * 6,
        ],
        with_toc=True,
    )
    info = probe_pdf(pdf_path)
    assert info["page_count"] == 2
    assert info["is_digital_clean"] is True
    assert info["recommended_source"] == "digital_or_ocr"
    assert info["embedded_toc_count"] == 2

    raw_pages = extract_digital_pages(pdf_path)
    assert len(raw_pages) == 2
    labels_p1 = {b["block_label"] for b in raw_pages[0]["prunedResult"]["parsing_res_list"]}
    assert "doc_title" in labels_p1
    assert "text" in labels_p1
    assert "footnote" in labels_p1
    assert "number" in labels_p1
