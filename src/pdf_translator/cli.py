"""Unified CLI entry point for pdf-academic-translator v2.0 Antigravity plugin."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from .config import (
    ensure_default_config,
    load_config,
    load_paddle_tokens,
    resolve_fonts_dir,
    resolve_python,
    save_paddle_tokens,
)
from .ocr.digital_pdf import extract_digital_pages, probe_pdf
from .ocr.importer import import_ocr_sources
from .ocr.paddle_http import probe_token_connection
from .ocr.runner import run_ocr_for_pdf
from .pipeline.analysis import prepare_analysis_inputs, save_analysis_results
from .pipeline.assembler import assemble_retypeset, assemble_translation
from .pipeline.chunker import plan_translation_batches
from .pipeline.cleaner import clean_raw_pages, save_cleaned_to_workspace
from .pipeline.crosspage import apply_boundary_judgments, parse_page_range, save_boundary_plan
from .pipeline.validator import mark_batch_manual_review, submit_batch_translation, verify_all_batches
from .render.epub_builder import build_epub
from .render.fonts import download_source_han_serif
from .render.pdf_stitch import stitch_range_with_original
from .render.pdf_typeset import typeset_pdf
from .state import (
    BookWorkspace,
    atomic_write_json,
    default_output_dir,
    load_json,
    resolve_book_workspace,
)


def _emit(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _ws_from_args(args: argparse.Namespace, cfg: Any) -> BookWorkspace:
    return resolve_book_workspace(
        workdir=cfg.workdir,
        source_path=getattr(args, "pdf", None) or getattr(args, "input", None),
        book_id=getattr(args, "book_id", None),
        book_dir=getattr(args, "book_dir", None),
    )


def _cmd_init(args: argparse.Namespace) -> None:
    cfg = load_config()
    cfg_path, secrets_path = ensure_default_config(cfg.home_dir)

    if args.set_tokens:
        save_paddle_tokens(args.set_tokens, cfg.home_dir)

    fonts_dir = resolve_fonts_dir(args.fonts_dir, cfg)
    downloaded_fonts = None
    if not fonts_dir and args.download_fonts:
        target_fonts = Path(args.fonts_dir).expanduser().resolve() if args.fonts_dir else (cfg.home_dir / "fonts")
        downloaded_fonts = download_source_han_serif(target_fonts)
        fonts_dir = target_fonts

    tokens = load_paddle_tokens(home_dir=cfg.home_dir)
    _emit({
        "home_dir": str(cfg.home_dir),
        "config_path": str(cfg_path),
        "secrets_path": str(secrets_path),
        "workdir": str(cfg.workdir),
        "python": resolve_python(cfg),
        "fonts_ready": fonts_dir is not None,
        "fonts_dir": str(fonts_dir) if fonts_dir else None,
        "downloaded_fonts": downloaded_fonts,
        "paddle_tokens_count": len(tokens),
        "models": {
            "analysis": cfg.models.analysis,
            "translation": cfg.models.translation,
            "translation_fallback": cfg.models.translation_fallback,
        },
        "translation": {
            "target_batch_chars": cfg.translation.target_batch_chars,
            "max_batch_chars": cfg.translation.max_batch_chars,
            "concurrency": cfg.translation.concurrency,
            "max_glossary_terms": cfg.translation.max_glossary_terms,
        },
        "ocr_engine": cfg.ocr.engine,
    })


def _cmd_probe(args: argparse.Namespace) -> None:
    cfg = load_config()
    info = probe_pdf(args.pdf)
    ws = resolve_book_workspace(workdir=cfg.workdir, source_path=args.pdf)
    info["book_id"] = ws.book_id
    info["book_dir"] = str(ws.root)
    info["has_existing_workspace"] = ws.state_path.is_file()
    if ws.state_path.is_file():
        info["existing_state"] = ws.load_state()
    _emit(info)


def _cmd_ocr_test(args: argparse.Namespace) -> None:
    cfg = load_config()
    tokens = load_paddle_tokens(args.token, home_dir=cfg.home_dir)
    if not tokens:
        raise SystemExit("未找到任何 PaddleOCR 访问令牌，请先配置 secrets.yaml 或环境变量 PADDLE_OCR_TOKENS。")

    async def _run() -> list[dict[str, Any]]:
        return list(await asyncio.gather(*(probe_token_connection(t, base_url=cfg.ocr.base_url) for t in tokens)))

    results = asyncio.run(_run())
    _emit({"total": len(results), "ready": sum(1 for r in results if r["ok"]), "results": results})


def _cmd_ocr_run(args: argparse.Namespace) -> None:
    cfg = load_config()
    tokens = load_paddle_tokens(args.token, home_dir=cfg.home_dir)
    if not tokens:
        raise SystemExit("未配置 PaddleOCR 访问令牌：请通过 `init --set-tokens` 写入 secrets.yaml。")
    ws = _ws_from_args(args, cfg)
    res = asyncio.run(
        run_ocr_for_pdf(
            pdf_path=args.pdf,
            workspace=ws,
            tokens=tokens,
            engine=args.engine or cfg.ocr.engine,
            start_page=args.start,
            end_page=args.end,
            chunk_pages=args.pages or cfg.ocr.chunk_pages,
            concurrency=args.concurrency or cfg.ocr.concurrency,
            rerun=args.rerun,
            base_url=cfg.ocr.base_url,
            request_timeout=cfg.ocr.request_timeout_sec,
            poll_timeout=cfg.ocr.poll_timeout_sec,
        )
    )
    res["book_id"] = ws.book_id
    res["book_dir"] = str(ws.root)
    _emit(res)
    if not res.get("ok"):
        raise SystemExit(1)


def _cmd_ocr_import(args: argparse.Namespace) -> None:
    cfg = load_config()
    source_ref = args.pdf or args.files[0]
    ws = resolve_book_workspace(
        workdir=cfg.workdir,
        source_path=source_ref,
        book_id=args.book_id,
        book_dir=args.book_dir,
    )
    ws.ensure_dirs()
    imported, fmt = import_ocr_sources(args.files)

    if fmt == "cleaned_json":
        assert isinstance(imported, dict)
        atomic_write_json(ws.cleaned_json, imported)
        ws.update_state(
            source_pdf=str(Path(args.pdf).resolve()) if args.pdf else ws.load_state().get("source_pdf"),
            source_type="imported_cleaned",
            stage="cleaned",
            page_count=imported.get("page_count", len(imported.get("pages") or [])),
            cleaned_json=str(ws.cleaned_json),
        )
        _emit({
            "book_id": ws.book_id,
            "book_dir": str(ws.root),
            "format": fmt,
            "page_count": len(imported.get("pages") or []),
            "cleaned_json": str(ws.cleaned_json),
        })
        return

    assert isinstance(imported, list)
    merged_raw = ws.raw_ocr_dir / "merged_raw.json"
    atomic_write_json(merged_raw, imported, indent=0)
    ws.update_state(
        source_pdf=str(Path(args.pdf).resolve()) if args.pdf else ws.load_state().get("source_pdf"),
        source_type=f"imported_{fmt}",
        ocr_raw_json=str(merged_raw),
        stage="ocr_done",
    )
    _emit({
        "book_id": ws.book_id,
        "book_dir": str(ws.root),
        "format": fmt,
        "page_count": len(imported),
        "merged_raw_json": str(merged_raw),
    })


def _cmd_ocr_digital(args: argparse.Namespace) -> None:
    cfg = load_config()
    ws = _ws_from_args(args, cfg)
    ws.ensure_dirs()
    raw_pages = extract_digital_pages(args.pdf, start_page=args.start, end_page=args.end)
    merged_raw = ws.raw_ocr_dir / "merged_raw.json"
    atomic_write_json(merged_raw, raw_pages, indent=0)
    ws.update_state(
        source_pdf=str(Path(args.pdf).resolve()),
        source_type="digital_pdf",
        ocr_raw_json=str(merged_raw),
        ocr_page_range=[args.start, args.end or len(raw_pages)],
        stage="ocr_done",
    )
    _emit({
        "book_id": ws.book_id,
        "book_dir": str(ws.root),
        "source_type": "digital_pdf",
        "page_count": len(raw_pages),
        "merged_raw_json": str(merged_raw),
    })


def _cmd_prep(args: argparse.Namespace) -> None:
    cfg = load_config()
    ws = _ws_from_args(args, cfg)
    state = ws.load_state()
    raw_path = Path(args.raw_json).expanduser().resolve() if args.raw_json else Path(state.get("ocr_raw_json") or (ws.raw_ocr_dir / "merged_raw.json"))
    if not raw_path.is_file():
        raise FileNotFoundError(f"未找到原始识别文件 {raw_path}，请先执行 ocr run / ocr import / ocr extract-digital。")
    raw_pages = load_json(raw_path)
    pdf_path = args.pdf or state.get("source_pdf")
    ocr_rng = state.get("ocr_page_range")
    page_offset = (int(ocr_rng[0]) - 1) if (isinstance(ocr_rng, list) and len(ocr_rng) == 2 and int(ocr_rng[0]) > 1) else 0

    cleaned_doc, report = clean_raw_pages(
        raw_pages=raw_pages,
        source_name=args.source or ws.stem,
        pdf_path=pdf_path,
        fallback_pagesize=args.pagesize,
        simplify=args.simplify,
        page_offset=page_offset,
    )
    saved = save_cleaned_to_workspace(ws, cleaned_doc, report)
    saved["book_id"] = ws.book_id
    saved["book_dir"] = str(ws.root)
    _emit(saved)


def _cmd_boundaries_prepare(args: argparse.Namespace) -> None:
    cfg = load_config()
    ws = _ws_from_args(args, cfg)
    cleaned = load_json(ws.cleaned_json)
    if not cleaned:
        raise FileNotFoundError(f"未找到 {ws.cleaned_json}")
    rng = parse_page_range(args.range, cleaned["page_count"]) if args.range else None
    res = save_boundary_plan(ws, page_range=rng, force_min_len=args.force_min_len or cfg.translation.force_merge_min_len)
    b = res["boundaries"]
    _emit({
        "book_id": ws.book_id,
        "book_dir": str(ws.root),
        "boundaries_json": str(ws.boundaries_json),
        "page_range": b["page_range"],
        "total_adjacent_pairs": b["total_adjacent_pairs"],
        "forced_merge_count": b["forced_merge_count"],
        "ambiguous_count": b["ambiguous_count"],
        "auto_separate_count": b["auto_separate_count"],
        "merged_ready": res["merged_ready"],
    })


def _cmd_boundaries_apply(args: argparse.Namespace) -> None:
    cfg = load_config()
    ws = _ws_from_args(args, cfg)
    raw = load_json(args.judgments_file)
    judgments = raw.get("pairs", raw) if isinstance(raw, dict) else raw
    res = apply_boundary_judgments(ws, judgments or [])
    res["book_id"] = ws.book_id
    _emit(res)


def _cmd_analyze_prepare(args: argparse.Namespace) -> None:
    cfg = load_config()
    ws = _ws_from_args(args, cfg)
    res = prepare_analysis_inputs(
        ws,
        pdf_path=args.pdf,
        page_range_str=args.range,
        long_book_threshold=args.long_threshold or cfg.translation.long_book_char_threshold,
        map_chunk_chars=args.map_chunk_chars or cfg.translation.map_chunk_chars,
    )
    res["book_id"] = ws.book_id
    res["book_dir"] = str(ws.root)
    _emit(res)


def _cmd_analyze_save(args: argparse.Namespace) -> None:
    cfg = load_config()
    ws = _ws_from_args(args, cfg)
    chapters_data = load_json(args.chapters_file) if args.chapters_file else None
    glossary_data = load_json(args.glossary_file) if args.glossary_file else None
    res = save_analysis_results(
        ws,
        chapters_data=chapters_data,
        glossary_data=glossary_data,
        max_glossary_terms=args.max_terms or cfg.translation.max_glossary_terms,
    )
    res["book_id"] = ws.book_id
    _emit(res)


def _cmd_batch_plan(args: argparse.Namespace) -> None:
    cfg = load_config()
    ws = _ws_from_args(args, cfg)
    res = plan_translation_batches(
        ws,
        target_chars=args.target_chars or cfg.translation.target_batch_chars,
        max_chars=args.max_chars or cfg.translation.max_batch_chars,
    )
    res["book_id"] = ws.book_id
    res["book_dir"] = str(ws.root)
    _emit(res)


def _cmd_batch_submit(args: argparse.Namespace) -> None:
    cfg = load_config()
    ws = _ws_from_args(args, cfg)
    payload = load_json(args.payload_file)
    res = submit_batch_translation(
        ws,
        args.batch_id,
        payload,
        expected_unit_ids=args.expected_ids or None,
    )
    _emit(res)


def _cmd_batch_mark_review(args: argparse.Namespace) -> None:
    cfg = load_config()
    ws = _ws_from_args(args, cfg)
    res = mark_batch_manual_review(
        ws,
        args.batch_id,
        args.reason,
        only_unit_ids=args.unit_ids or None,
    )
    _emit(res)


def _cmd_verify(args: argparse.Namespace) -> None:
    cfg = load_config()
    ws = _ws_from_args(args, cfg)
    report = verify_all_batches(ws)
    _emit(report)


def _cmd_assemble(args: argparse.Namespace) -> None:
    cfg = load_config()
    ws = _ws_from_args(args, cfg)
    if args.mode == "retypeset":
        res = assemble_retypeset(ws)
    else:
        res = assemble_translation(ws, output_dir=args.output_dir, allow_partial=args.allow_partial)
    res["book_id"] = ws.book_id
    _emit(res)


def _cmd_build(args: argparse.Namespace) -> None:
    cfg = load_config()
    ws = _ws_from_args(args, cfg)
    state = ws.load_state()
    ts_input = load_json(ws.typeset_input_json)
    if not ts_input:
        raise FileNotFoundError(f"未找到 {ws.typeset_input_json}，请先执行 assemble。")

    mode = ts_input.get("mode") or state.get("mode") or "translate"
    source_pdf = args.pdf or state.get("source_pdf")
    out_dir = Path(args.output_dir).expanduser().resolve() if args.output_dir else default_output_dir(source_pdf, ws)
    out_dir.mkdir(parents=True, exist_ok=True)

    results: dict[str, Any] = {"book_id": ws.book_id, "mode": mode, "output_dir": str(out_dir)}
    page_range_str = args.range
    if not page_range_str and isinstance(ts_input.get("page_range"), list) and len(ts_input["page_range"]) == 2:
        cleaned = load_json(ws.cleaned_json) or {}
        total_p = cleaned.get("page_count", 0)
        r0, r1 = int(ts_input["page_range"][0]), int(ts_input["page_range"][1])
        if total_p and (r0 > 1 or r1 < total_p):
            page_range_str = f"{r0}-{r1}"

    if args.target in ("pdf", "all"):
        fonts_dir = resolve_fonts_dir(args.fonts_dir, cfg)
        if not fonts_dir:
            raise FileNotFoundError(
                "未找到思源宋体 OTF（SourceHanSerifSC-Regular.otf / Heavy.otf），"
                "请先运行 `translator.py init --download-fonts` 或指定 `--fonts-dir`。"
            )
        suffix = "_重排版.pdf" if mode == "retypeset" else "_中文翻译.pdf"
        final_pdf = out_dir / f"{ws.stem}{suffix}"

        # Determine whether partial-range stitching is needed
        need_stitch = False
        stitch_range: tuple[int, int] | None = None
        if args.stitch and page_range_str and source_pdf and Path(source_pdf).is_file():
            cleaned = load_json(ws.cleaned_json) or {}
            total_p = cleaned.get("page_count", 0)
            s_p, e_p = parse_page_range(page_range_str, total_p)
            if s_p > 1 or e_p < total_p:
                need_stitch = True
                stitch_range = (s_p, e_p)

        render_target = (ws.typeset_dir / f"{ws.stem}_range_only.pdf") if need_stitch else final_pdf
        pdf_res = typeset_pdf(
            cleaned_path=ws.cleaned_json,
            typeset_input_path=ws.typeset_input_json,
            output_path=render_target,
            fonts_dir=fonts_dir,
            subset_dir=ws.font_subset_dir,
            page_range_str=page_range_str if need_stitch else args.range,
            canvas=args.canvas,
            log_fn=lambda m: ws.log("typeset", m),
        )
        if need_stitch and stitch_range:
            stitch_res = stitch_range_with_original(
                typeset_pdf=render_target,
                original_pdf=source_pdf,
                start_page=stitch_range[0],
                end_page=stitch_range[1],
                output_pdf=final_pdf,
            )
            pdf_res["stitched"] = stitch_res
            pdf_res["output_path"] = stitch_res["output_path"]
            pdf_res["page_count"] = stitch_res["total_pages"]

        results["pdf"] = pdf_res

    if args.target in ("epub", "all") and mode == "translate":
        final_epub = out_dir / f"{ws.stem}_中文翻译.epub"
        epub_res = build_epub(
            cleaned_path=ws.cleaned_json,
            typeset_input_path=ws.typeset_input_json,
            output_path=final_epub,
            chapters_path=ws.chapters_json if ws.chapters_json.is_file() else None,
            page_range_str=page_range_str,
            title=args.title or ws.stem,
            author=args.author,
            language=args.language,
            publisher=args.publisher,
            date=args.date,
            description=args.description,
        )
        results["epub"] = epub_res

    outputs_record = dict(state.get("outputs") or {})
    if "pdf" in results:
        outputs_record["pdf"] = results["pdf"]["output_path"]
    if "epub" in results:
        outputs_record["epub"] = results["epub"]["output_path"]
    if state.get("proofread_md"):
        outputs_record["proofread_md"] = state["proofread_md"]
    ws.update_state(stage="built", outputs=outputs_record)
    _emit(results)


def _cmd_status(args: argparse.Namespace) -> None:
    cfg = load_config()
    if args.all or not (args.book_dir or args.book_id or args.pdf):
        items = []
        if cfg.workdir.is_dir():
            for child in sorted(cfg.workdir.iterdir()):
                st_path = child / "state.json"
                if child.is_dir() and st_path.is_file():
                    st = load_json(st_path, default={}) or {}
                    items.append({
                        "book_id": st.get("book_id", child.name),
                        "stem": st.get("stem", child.name),
                        "stage": st.get("stage", "unknown"),
                        "mode": st.get("mode", ""),
                        "page_count": st.get("page_count", 0),
                        "updated_at": st.get("updated_at", ""),
                        "book_dir": str(child),
                    })
        _emit({"workdir": str(cfg.workdir), "books": items})
        return

    ws = _ws_from_args(args, cfg)
    st = ws.load_state()
    manual_reviews = load_json(ws.manual_review_json, default=[]) or []
    _emit({
        "book_id": ws.book_id,
        "book_dir": str(ws.root),
        "state": st,
        "manual_review_count": len(manual_reviews),
        "manual_review_sample": manual_reviews[:10],
    })


def _add_ws_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--pdf", help="原 PDF 路径")
    parser.add_argument("--book-dir", help="单书外部工作区目录")
    parser.add_argument("--book-id", help="单书工作区 ID")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pdf-translator", description="PDF Academic Translator v2.0 CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    # init
    p_init = sub.add_parser("init", help="初始化外置配置、探测环境/字体/令牌")
    p_init.add_argument("--download-fonts", action="store_true", help="若缺失思源宋体则从镜像自动下载")
    p_init.add_argument("--fonts-dir", help="指定字体目录")
    p_init.add_argument("--set-tokens", nargs="+", help="将 PaddleOCR 访问令牌写入本地 secrets.yaml")
    p_init.set_defaults(func=_cmd_init)

    # probe
    p_probe = sub.add_parser("probe", help="检测 PDF 页数、书签与原生数字文本层质量")
    p_probe.add_argument("--pdf", required=True, help="原 PDF 路径")
    p_probe.set_defaults(func=_cmd_probe)

    # ocr
    p_ocr = sub.add_parser("ocr", help="OCR 识别、多格式导入与数字 PDF 直提")
    ocr_sub = p_ocr.add_subparsers(dest="ocr_cmd", required=True)

    p_ocr_test = ocr_sub.add_parser("test-tokens", help="零额度测试已配置 PaddleOCR 令牌连通性")
    p_ocr_test.add_argument("--token", nargs="*", help="临时指定待测令牌")
    p_ocr_test.set_defaults(func=_cmd_ocr_test)

    p_ocr_run = ocr_sub.add_parser("run", help="纯 HTTP 并发云端识别（多令牌轮转 + 分段断点续传）")
    _add_ws_args(p_ocr_run)
    p_ocr_run.add_argument("--engine", help="OCR 引擎（默认 PaddleOCR-VL-1.6，可选 PP-StructureV3）")
    p_ocr_run.add_argument("--start", type=int, default=1, help="起始页（1 起）")
    p_ocr_run.add_argument("--end", type=int, default=0, help="结束页（0 表示全书）")
    p_ocr_run.add_argument("--pages", type=int, help="每段页数（默认 40）")
    p_ocr_run.add_argument("--concurrency", type=int, help="并发段数")
    p_ocr_run.add_argument("--rerun", action="store_true", help="强制忽略已有分段缓存重新识别")
    p_ocr_run.add_argument("--token", nargs="*", help="可选临时令牌（推荐使用 secrets.yaml）")
    p_ocr_run.set_defaults(func=_cmd_ocr_run)

    p_ocr_imp = ocr_sub.add_parser("import", help="导入网页版 JSON / API JSONL / unSCAN JSON")
    _add_ws_args(p_ocr_imp)
    p_ocr_imp.add_argument("--files", nargs="+", required=True, help="一个或多个 JSON/JSONL 文件或分段目录")
    p_ocr_imp.add_argument("--source", help="自定义书名")
    p_ocr_imp.set_defaults(func=_cmd_ocr_import)

    p_ocr_dig = ocr_sub.add_parser("extract-digital", help="从干净数字版 PDF 本地直提文本块（免 OCR 额度）")
    _add_ws_args(p_ocr_dig)
    p_ocr_dig.add_argument("--start", type=int, default=1)
    p_ocr_dig.add_argument("--end", type=int, default=0)
    p_ocr_dig.set_defaults(func=_cmd_ocr_digital)

    # prep
    p_prep = sub.add_parser("prep", help="清理 OCR 结果、提取印刷页码与可选繁转简")
    _add_ws_args(p_prep)
    p_prep.add_argument("--raw-json", help="显式指定原始识别 JSON 路径")
    p_prep.add_argument("--source", help="自定义书名")
    p_prep.add_argument("--pagesize", default="595x842", help="无原 PDF 时的默认页面尺寸")
    p_prep.add_argument("--simplify", action="store_true", help="OpenCC 繁体转简体")
    p_prep.set_defaults(func=_cmd_prep)

    # boundaries
    p_bnd = sub.add_parser("boundaries", help="全书级跨页边界提取与合并")
    bnd_sub = p_bnd.add_subparsers(dest="bnd_cmd", required=True)
    p_bnd_prep = bnd_sub.add_parser("prepare", help="扫描全书跨页边界，输出强制合并与疑难边界清单")
    _add_ws_args(p_bnd_prep)
    p_bnd_prep.add_argument("--range", help="页码范围，如 10-80")
    p_bnd_prep.add_argument("--force-min-len", type=int, help="强制合并最小字符数")
    p_bnd_prep.set_defaults(func=_cmd_boundaries_prepare)

    p_bnd_app = bnd_sub.add_parser("apply", help="应用子代理跨页判断并生成全书逻辑单元流")
    _add_ws_args(p_bnd_app)
    p_bnd_app.add_argument("--judgments-file", required=True, help="子代理判断结果 JSON 路径")
    p_bnd_app.set_defaults(func=_cmd_boundaries_apply)

    # analyze
    p_ana = sub.add_parser("analyze", help="全书章节梗概与术语表准备及落盘")
    ana_sub = p_ana.add_subparsers(dest="ana_cmd", required=True)
    p_ana_prep = ana_sub.add_parser("prepare", help="生成分析输入（自动决策直通或 Map-Reduce）")
    _add_ws_args(p_ana_prep)
    p_ana_prep.add_argument("--range", help="页码范围，如 10-80")
    p_ana_prep.add_argument("--long-threshold", type=int, help="启用 Map-Reduce 的字符阈值")
    p_ana_prep.add_argument("--map-chunk-chars", type=int, help="Map 分片字符数")
    p_ana_prep.set_defaults(func=_cmd_analyze_prepare)

    p_ana_save = ana_sub.add_parser("save", help="校验并落盘章节结构与术语表")
    _add_ws_args(p_ana_save)
    p_ana_save.add_argument("--chapters-file", help="章节结构 JSON 文件")
    p_ana_save.add_argument("--glossary-file", help="术语表 JSON 文件")
    p_ana_save.add_argument("--max-terms", type=int, help="术语表上限")
    p_ana_save.set_defaults(func=_cmd_analyze_save)

    # batch
    p_bat = sub.add_parser("batch", help="动态切批、提交译文与人工复核标记")
    bat_sub = p_bat.add_subparsers(dest="bat_cmd", required=True)
    p_bat_plan = bat_sub.add_parser("plan", help="参考文献本地直通 + 按字符预算动态切批")
    _add_ws_args(p_bat_plan)
    p_bat_plan.add_argument("--target-chars", type=int, help="目标每批原文字符数")
    p_bat_plan.add_argument("--max-chars", type=int, help="单批最大原文字符数")
    p_bat_plan.set_defaults(func=_cmd_batch_plan)

    p_bat_sub = bat_sub.add_parser("submit", help="校验并原子落盘单批子代理翻译结果")
    _add_ws_args(p_bat_sub)
    p_bat_sub.add_argument("--batch-id", required=True)
    p_bat_sub.add_argument("--payload-file", required=True)
    p_bat_sub.add_argument("--expected-ids", nargs="*")
    p_bat_sub.set_defaults(func=_cmd_batch_submit)

    p_bat_rev = bat_sub.add_parser("mark-review", help="标记安全策略拦截单元为待人工复核并保留原文")
    _add_ws_args(p_bat_rev)
    p_bat_rev.add_argument("--batch-id", required=True)
    p_bat_rev.add_argument("--reason", required=True)
    p_bat_rev.add_argument("--unit-ids", nargs="*")
    p_bat_rev.set_defaults(func=_cmd_batch_mark_review)

    # verify
    p_ver = sub.add_parser("verify", help="本地完整性校验并生成带上下文的补译清单")
    _add_ws_args(p_ver)
    p_ver.set_defaults(func=_cmd_verify)

    # assemble
    p_asm = sub.add_parser("assemble", help="安全跨页比例回填、生成排版输入与校对 Markdown")
    _add_ws_args(p_asm)
    p_asm.add_argument("--mode", choices=["translate", "retypeset"], default="translate")
    p_asm.add_argument("--output-dir", help="校对稿输出目录（默认原 PDF 同目录）")
    p_asm.add_argument("--allow-partial", action="store_true", help="允许存在缺失块时继续组装")
    p_asm.set_defaults(func=_cmd_assemble)

    # build
    p_bld = sub.add_parser("build", help="排版生成同页 PDF（含可选原页拼接）与含双向脚注 EPUB")
    _add_ws_args(p_bld)
    p_bld.add_argument("--target", choices=["pdf", "epub", "all"], default="all")
    p_bld.add_argument("--output-dir", help="成品输出目录（默认原 PDF 同目录）")
    p_bld.add_argument("--range", help="页码范围，如 10-80")
    p_bld.add_argument("--canvas", help="输出画布尺寸 宽x高（pt），如 499x709")
    p_bld.add_argument("--fonts-dir", help="显式指定思源宋体 OTF 目录")
    p_bld.add_argument("--stitch", action="store_true", help="局部页码翻译时将范围外原书原页拼接回最终 PDF")
    p_bld.add_argument("--title", help="EPUB 书名")
    p_bld.add_argument("--author", help="EPUB 作者")
    p_bld.add_argument("--language", default="zh-CN", help="EPUB 语言")
    p_bld.add_argument("--publisher", help="EPUB 出版社")
    p_bld.add_argument("--date", help="EPUB 出版日期")
    p_bld.add_argument("--description", help="EPUB 简介")
    p_bld.set_defaults(func=_cmd_build)

    # status
    p_st = sub.add_parser("status", help="查看单书或全部工作区处理进度")
    _add_ws_args(p_st)
    p_st.add_argument("--all", action="store_true", help="列出全部工作区书籍")
    p_st.set_defaults(func=_cmd_status)

    return parser


def main(argv: list[str] | None = None) -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    parser = build_parser()
    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
