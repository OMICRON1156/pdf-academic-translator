"""Chunked PaddleOCR cloud runner with permanent per-segment resume cache and multi-token failover."""

from __future__ import annotations

import asyncio
import json
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx
import pymupdf

from ..config import DEFAULT_OCR_ENGINE, sanitize_secrets
from ..state import BookWorkspace, atomic_write_json, load_json
from .paddle_http import (
    AuthError,
    PaddleCloudClient,
    PaddleOCRAPIError,
    PollTimeoutError,
    RateLimitError,
    RequestTimeoutError,
    ServiceUnavailableError,
    build_optional_payload,
    extract_pages_from_jsonl,
)
from .token_pool import AllTokensExhaustedError, TokenPool

MAX_ATTEMPTS_PER_SEGMENT = 3


def extract_pdf_chunk(pdf_path: Path, start_page: int, end_page: int, out_path: Path) -> None:
    """Extract 1-based inclusive [start_page, end_page] into a chunk PDF."""
    src = pymupdf.open(str(pdf_path))
    out = pymupdf.open()
    try:
        out.insert_pdf(src, from_page=start_page - 1, to_page=end_page - 1)
        out.save(str(out_path))
    finally:
        out.close()
        src.close()


def _count_jsonl_pages(path: Path) -> int:
    if not path.is_file():
        return 0
    try:
        lines = [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        return len(extract_pages_from_jsonl(lines))
    except Exception:
        return 0


def _write_jsonl_lines(path: Path, jsonl_data: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as fh:
        for item in jsonl_data:
            fh.write(json.dumps(item, ensure_ascii=False) + "\n")
    tmp.replace(path)


async def run_ocr_for_pdf(
    *,
    pdf_path: str | Path,
    workspace: BookWorkspace,
    tokens: list[str],
    engine: str = DEFAULT_OCR_ENGINE,
    start_page: int = 1,
    end_page: int = 0,
    chunk_pages: int = 40,
    concurrency: int = 2,
    rerun: bool = False,
    base_url: str | None = None,
    request_timeout: float = 120.0,
    poll_timeout: float = 300.0,
    cooldown_sec: float = 60.0,
    retry_delay_sec: float = 3.0,
    initial_poll_interval: float = 3.0,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """Run chunked cloud OCR with permanent segment caching and multi-token failover.

    Already-completed segments are reused automatically unless `rerun=True`.
    """
    pdf = Path(pdf_path).expanduser().resolve()
    if not pdf.is_file():
        raise FileNotFoundError(f"未找到原 PDF 文件: {pdf}")
    if chunk_pages <= 0:
        raise ValueError("chunk_pages 必须为正整数")
    if concurrency <= 0:
        raise ValueError("concurrency 必须为正整数")

    doc = pymupdf.open(str(pdf))
    total_pdf_pages = doc.page_count
    doc.close()

    s = max(1, start_page)
    e = end_page if 0 < end_page <= total_pdf_pages else total_pdf_pages
    if s > e:
        raise ValueError(f"页码范围无效: {s}-{e}（PDF 共 {total_pdf_pages} 页）")

    workspace.ensure_dirs()
    raw_dir = workspace.raw_ocr_dir
    state_file = raw_dir / "ocr_state.json"

    segments: list[tuple[int, int, int]] = []
    seg_no = 1
    for p_start in range(s, e + 1, chunk_pages):
        p_end = min(p_start + chunk_pages - 1, e)
        segments.append((seg_no, p_start, p_end))
        seg_no += 1

    # Check cached segments; never wipe existing valid caches unless rerun=True
    cached_hits = 0
    pending: list[tuple[int, int, int]] = []
    for idx, ps, pe in segments:
        expected_pages = pe - ps + 1
        seg_path = raw_dir / f"seg_{idx:03d}_p{ps:04d}-{pe:04d}.jsonl"
        if not rerun and _count_jsonl_pages(seg_path) == expected_pages:
            cached_hits += 1
        else:
            pending.append((idx, ps, pe))

    workspace.log(
        "ocr",
        f"开始云端识别：{pdf.name}，范围 {s}-{e}（共 {e - s + 1} 页，{len(segments)} 段，"
        f"复用缓存 {cached_hits} 段，待识别 {len(pending)} 段），引擎 {engine}",
        secrets=tokens,
    )

    pool = TokenPool(tokens, default_cooldown_sec=cooldown_sec)
    payload_opts = build_optional_payload(engine)
    sem = asyncio.Semaphore(concurrency)
    failed_segments: list[dict[str, Any]] = []

    async def process_segment(tmp_dir: Path, idx: int, ps: int, pe: int) -> bool:
        expected_pages = pe - ps + 1
        seg_path = raw_dir / f"seg_{idx:03d}_p{ps:04d}-{pe:04d}.jsonl"
        chunk_pdf = tmp_dir / f"chunk_{idx:03d}.pdf"
        extract_pdf_chunk(pdf, ps, pe, chunk_pdf)

        last_error = ""
        # Allow enough rotations across multiple tokens + transient retries
        max_loops = max(MAX_ATTEMPTS_PER_SEGMENT, pool.count * MAX_ATTEMPTS_PER_SEGMENT)
        transient_failures = 0

        async with sem:
            for loop_idx in range(1, max_loops + 1):
                try:
                    slot = await pool.acquire()
                except AllTokensExhaustedError as exc:
                    last_error = str(exc)
                    workspace.log("ocr", f"第 {idx} 段停止：{last_error}", secrets=tokens)
                    break

                t0 = time.monotonic()
                try:
                    async with PaddleCloudClient(
                        token=slot.token,
                        base_url=base_url,
                        request_timeout=request_timeout,
                        poll_timeout=poll_timeout,
                        initial_poll_interval=initial_poll_interval,
                        transport=transport,
                    ) as client:
                        job_id = await client.submit_file(engine, str(chunk_pdf), payload_opts)
                        jsonl_data = await client.poll_until_done(job_id)

                    pages = extract_pages_from_jsonl(jsonl_data)
                    if len(pages) != expected_pages:
                        raise PaddleOCRAPIError(
                            f"返回页数不一致：预期 {expected_pages} 页，实际 {len(pages)} 页"
                        )
                    _write_jsonl_lines(seg_path, jsonl_data)
                    await pool.mark_success(slot)
                    cost = round(time.monotonic() - t0, 1)
                    workspace.log(
                        "ocr",
                        f"第 {idx} 段成功（页 {ps}-{pe}，{len(pages)} 页，耗时 {cost}s，令牌 {slot.mask}）",
                        secrets=tokens,
                    )
                    return True
                except AuthError as exc:
                    last_error = sanitize_secrets(str(exc), tokens)
                    await pool.mark_invalid(slot)
                    workspace.log(
                        "ocr",
                        f"第 {idx} 段鉴权失败（令牌 {slot.mask} 已隔离）：{last_error}",
                        secrets=tokens,
                    )
                except RateLimitError as exc:
                    last_error = sanitize_secrets(str(exc), tokens)
                    await pool.mark_exhausted(slot)
                    workspace.log(
                        "ocr",
                        f"第 {idx} 段触发额度上限（令牌 {slot.mask} 已标记耗尽并切换）：{last_error}",
                        secrets=tokens,
                    )
                except (ServiceUnavailableError, RequestTimeoutError, PollTimeoutError) as exc:
                    last_error = sanitize_secrets(str(exc), tokens)
                    transient_failures += 1
                    await pool.mark_cooldown(slot)
                    workspace.log(
                        "ocr",
                        f"第 {idx} 段临时异常（第 {loop_idx} 次，令牌 {slot.mask} 冷却）：{last_error}",
                        secrets=tokens,
                    )
                    if transient_failures >= MAX_ATTEMPTS_PER_SEGMENT and pool.count == 1:
                        break
                    await asyncio.sleep(retry_delay_sec)
                except Exception as exc:
                    last_error = sanitize_secrets(f"{type(exc).__name__}: {exc}", tokens)
                    transient_failures += 1
                    workspace.log(
                        "ocr",
                        f"第 {idx} 段异常（第 {loop_idx} 次，令牌 {slot.mask}）：{last_error}",
                        secrets=tokens,
                    )
                    if transient_failures >= MAX_ATTEMPTS_PER_SEGMENT:
                        break
                    await asyncio.sleep(retry_delay_sec)

        failed_segments.append({
            "segment": idx,
            "start_page": ps,
            "end_page": pe,
            "error": last_error or "未知错误",
        })
        return False

    if pending:
        with tempfile.TemporaryDirectory(dir=raw_dir) as tmp:
            tmp_dir = Path(tmp)
            await asyncio.gather(*(process_segment(tmp_dir, idx, ps, pe) for idx, ps, pe in pending))

    # Persist segment status regardless of partial failure so resume always works
    seg_records = []
    merged_pages: list[dict[str, Any]] = []
    for idx, ps, pe in segments:
        seg_path = raw_dir / f"seg_{idx:03d}_p{ps:04d}-{pe:04d}.jsonl"
        cnt = _count_jsonl_pages(seg_path)
        done = cnt == (pe - ps + 1)
        seg_records.append({
            "segment": idx,
            "start_page": ps,
            "end_page": pe,
            "file": seg_path.name,
            "pages": cnt,
            "done": done,
        })
        if done and not failed_segments:
            lines = [json.loads(ln) for ln in seg_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
            merged_pages.extend(extract_pages_from_jsonl(lines))

    ocr_state = {
        "pdf": str(pdf),
        "engine": engine,
        "range": [s, e],
        "chunk_pages": chunk_pages,
        "segments": seg_records,
        "failed_segments": failed_segments,
        "tokens_summary": pool.summary(),
    }
    atomic_write_json(state_file, ocr_state)

    if failed_segments:
        workspace.update_state(source_pdf=str(pdf), stage="ocr_partial", ocr_engine=engine)
        return {
            "ok": False,
            "total_pages": e - s + 1,
            "segments_total": len(segments),
            "cached_segments": cached_hits,
            "failed_segments": failed_segments,
            "state_file": str(state_file),
            "log_file": str(workspace.logs_dir / "ocr.log"),
        }

    # Merge normalized raw pages JSON for downstream cleaner
    merged_raw_json = raw_dir / "merged_raw.json"
    atomic_write_json(merged_raw_json, merged_pages, indent=0)
    workspace.update_state(
        source_pdf=str(pdf),
        source_type="cloud_ocr",
        ocr_engine=engine,
        ocr_raw_json=str(merged_raw_json),
        ocr_page_range=[s, e],
        stage="ocr_done",
    )
    workspace.log(
        "ocr",
        f"云端识别全部完成：{len(merged_pages)} 页，{len(segments)} 段（复用 {cached_hits} 段），输出 {merged_raw_json}",
        secrets=tokens,
    )
    return {
        "ok": True,
        "total_pages": len(merged_pages),
        "segments_total": len(segments),
        "cached_segments": cached_hits,
        "merged_raw_json": str(merged_raw_json),
        "state_file": str(state_file),
        "tokens_summary": pool.summary(),
    }
