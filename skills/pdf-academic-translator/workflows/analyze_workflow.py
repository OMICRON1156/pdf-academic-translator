# -*- coding: utf-8 -*-
"""Antigravity run_workflow: Full-book chapter & glossary analysis (Pro, direct or Map-Reduce).

Pure Python stdlib only — invokes the plugin's isolated .venv CLI for all third-party operations.

Inputs (args):
  - book_dir (str, required): External workspace directory for the book.
  - plugin_root (str, optional): Plugin repository root (auto-detected from Cwd / WORKSPACES).
  - page_range (str, optional): e.g. "10-80"; omit for full book.
  - model (str, optional): Analysis model (default from config.yaml, typically "pro").
  - concurrency (int, optional): Parallel workers when Map-Reduce is triggered (default 3).
"""

import asyncio
import json
import os
import re
import subprocess
import sys
from pathlib import Path


def _resolve_plugin_root() -> Path:
    candidates: list[Path] = []
    if args.get("plugin_root"):
        candidates.append(Path(str(args["plugin_root"])).expanduser())
    candidates.append(Path.cwd())
    for ws_dir in (WORKSPACES or ()):
        p = Path(ws_dir)
        candidates.append(p)
        candidates.append(p / "pdf-academic-translator")
    candidates.append(Path.home() / ".gemini" / "config" / "plugins" / "pdf-academic-translator")
    for cand in candidates:
        try:
            r = cand.resolve()
        except OSError:
            continue
        if (r / "src" / "pdf_translator").is_dir() and (r / "skills" / "pdf-academic-translator").is_dir():
            return r
    raise RuntimeError("未能定位 pdf-academic-translator 插件根目录，请在 run_workflow 中设置 Cwd 或 args['plugin_root']。")


def _resolve_venv_python(plugin_root: Path) -> str:
    candidates = [
        os.environ.get("PDF_TRANSLATOR_PYTHON", "").strip(),
        str(plugin_root / ".venv" / "Scripts" / "python.exe"),
        str(plugin_root / ".venv" / "bin" / "python"),
        sys.executable,
    ]
    for cand in candidates:
        if cand and "windowsapps" not in cand.lower() and Path(cand).is_file():
            return str(Path(cand).resolve())
    return sys.executable


PLUGIN_ROOT = _resolve_plugin_root()
SKILL_DIR = PLUGIN_ROOT / "skills" / "pdf-academic-translator"
PY_EXE = _resolve_venv_python(PLUGIN_ROOT)
CLI_SCRIPT = str(SKILL_DIR / "scripts" / "translator.py")


async def _run_cli(cmd_args: list[str]) -> dict:
    cmd = [PY_EXE, CLI_SCRIPT, *cmd_args]
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    out = await asyncio.to_thread(subprocess.check_output, cmd, text=True, encoding="utf-8", env=env)
    return json.loads(out)


CHAPTERS_SCHEMA = {
    "type": "object",
    "properties": {
        "chapters": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "title_zh": {"type": "string"},
                    "start_page": {"type": "integer"},
                    "summary": {"type": "string"},
                },
                "required": ["title", "title_zh", "start_page", "summary"],
            },
        }
    },
    "required": ["chapters"],
}

GLOSSARY_SCHEMA = {
    "type": "object",
    "properties": {
        "terms": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "source": {"type": "string"},
                    "target": {"type": "string"},
                },
                "required": ["source", "target"],
            },
        }
    },
    "required": ["terms"],
}

MODEL_ERR_RE = re.compile(r"invalid model|unsupported model|unknown model|model.*must be|not a valid model", re.I)

book_dir = str(args["book_dir"])
page_range = args.get("page_range") or ""
concurrency = int(args.get("concurrency") or 3)

init_info = await _run_cli(["init"])
analysis_model = str(args.get("model") or init_info.get("models", {}).get("analysis") or "pro")
fallback_model = "pro"
max_terms = int(init_info.get("translation", {}).get("max_glossary_terms") or 250)


async def _call_agent(prompt: str, *, schema: dict, role: str, model: str) -> dict:
    try:
        return await agent(prompt, type_name="research", schema=schema, role=role, model=model)
    except Exception as exc:
        if model != fallback_model and MODEL_ERR_RE.search(str(exc)):
            log(f"模型 '{model}' 不被运行时直接接受，自动回退至 '{fallback_model}'")
            return await agent(prompt, type_name="research", schema=schema, role=role, model=fallback_model)
        raise


def _chapter_prompt(candidates: str, full_text: str, toc_hint: str) -> str:
    return (
        "你是专业的人文社科图书编辑（严禁修改任何本地文件，只通过 finish 返回结构化 JSON）。\n"
        "请根据下方 PDF 书签参考（如有）、标题候选清单和带页码标记 ⟦数字⟧ 的正文，确认本书“章”一级的结构并为每章撰写中文梗概。\n\n"
        "要求：\n"
        "1. 仅输出“章”一级（含前言、导论、结语、附录等独立一级部分），不要输出节与小节。\n"
        "2. start_page 必须是正文页码标记 ⟦数字⟧ 中的物理页码整数。\n"
        "3. 同时给出原文标题 title 与简洁规范的简体中文标题 title_zh。\n"
        "4. 每章撰写 300–500 字简体中文梗概 summary，概括核心论点、论证脉络与关键概念。\n"
        "5. 按正文出现顺序排列。\n\n"
        f"=== 原 PDF 书签参考 ===\n{toc_hint}\n\n"
        f"=== 标题候选清单 ===\n{candidates}\n\n"
        f"=== 正文 ===\n{full_text}"
    )


def _glossary_prompt(full_text: str, max_t: int) -> str:
    return (
        "你是专业的人文社科术语审定专家（严禁修改任何本地文件，只通过 finish 返回结构化 JSON）。\n"
        "请从下方正文中提取需要全书统一译名的专有名词并给出简体中文建议译文。\n\n"
        "要求：\n"
        "1. 只收录专有名词：人名、机构名、书名/文献名、核心专有概念、学派与思潮名称；**地名与普通词典词汇一律不收录**。\n"
        f"2. 总条数控制在 1 至 {max_t} 条以内，宁缺毋滥，按重要性排序。\n"
        "3. 建议译文 target 应贴合本书学科语境，符合中文学术习惯。\n\n"
        f"=== 正文 ===\n{full_text}"
    )


phase("准备分析输入")
prep_args = ["analyze", "prepare", "--book-dir", book_dir]
if page_range:
    prep_args.extend(["--range", page_range])
plan = await _run_cli(prep_args)
log(
    f"书名《{plan['source']}》，范围 {plan['page_range']}，总字符 {plan['total_chars']}，"
    f"候选标题 {plan['candidate_count']} 条，策略={plan['strategy']}"
)

analysis_dir = Path(book_dir) / "analysis"
toc_hint = json.dumps(plan.get("embedded_toc") or [], ensure_ascii=False) if plan.get("embedded_toc") else "（无内嵌书签）"

if plan["strategy"] == "direct":
    candidates_text = Path(plan["candidates_path"]).read_text(encoding="utf-8")
    full_text = Path(plan["full_text_path"]).read_text(encoding="utf-8")

    phase(f"全书分析（模型={analysis_model}）")
    chapters_res, glossary_res = await asyncio.gather(
        _call_agent(
            _chapter_prompt(candidates_text, full_text, toc_hint),
            schema=CHAPTERS_SCHEMA,
            role="分析章节结构与梗概",
            model=analysis_model,
        ),
        _call_agent(
            _glossary_prompt(full_text, max_terms),
            schema=GLOSSARY_SCHEMA,
            role="提取全文核心术语表",
            model=analysis_model,
        ),
    )
else:
    map_data = json.loads((analysis_dir / "map_chunks.json").read_text(encoding="utf-8"))
    chunks = map_data["chunks"]
    sem = asyncio.Semaphore(concurrency)

    async def map_one(ch: dict) -> dict:
        async with sem:
            cid = ch["chunk_id"]
            span = f"{ch['page_start']}-{ch['page_end']}"
            ch_res, gl_res = await asyncio.gather(
                _call_agent(
                    _chapter_prompt(ch["candidates"], ch["text"], toc_hint),
                    schema=CHAPTERS_SCHEMA,
                    role=f"分段章节 {cid} (p.{span})",
                    model=analysis_model,
                ),
                _call_agent(
                    _glossary_prompt(ch["text"], min(120, max_terms)),
                    schema=GLOSSARY_SCHEMA,
                    role=f"分段术语 {cid} (p.{span})",
                    model=analysis_model,
                ),
            )
            return {"chunk_id": cid, "span": span, "chapters": ch_res["chapters"], "terms": gl_res["terms"]}

    phase(f"大部头分段提取 Map（共 {len(chunks)} 片，模型={analysis_model}）")
    mapped = await parallel(chunks, map_one)

    phase(f"全书归并校准 Reduce（模型={analysis_model}）")
    all_raw_chapters = [c for m in mapped for c in m["chapters"]]
    all_raw_terms = [t for m in mapped for t in m["terms"]]

    reduce_ch_prompt = (
        "你是人文社科图书主编（严禁修改任何文件，只返回 JSON）。以下是大部头专著各分段提取的章节草案与原书签，"
        "请去重、合并同一章跨分段的梗概、修正起始页码并按顺序输出最终全书章级结构（每章 summary 300–500 字）：\n\n"
        f"原 PDF 书签：{toc_hint}\n\n"
        f"分段章节草案：\n{json.dumps(all_raw_chapters, ensure_ascii=False, indent=2)}"
    )
    reduce_gl_prompt = (
        f"你是人文社科术语审定主编（严禁修改任何文件，只返回 JSON）。以下是各分段提取的候选术语，"
        f"请合并同一专名的变体、统一全书译名、剔除地名与普通词，精选最重要的 1 至 {max_terms} 条：\n\n"
        f"{json.dumps(all_raw_terms, ensure_ascii=False)}"
    )
    chapters_res, glossary_res = await asyncio.gather(
        _call_agent(reduce_ch_prompt, schema=CHAPTERS_SCHEMA, role="归并全书章节结构", model=analysis_model),
        _call_agent(reduce_gl_prompt, schema=GLOSSARY_SCHEMA, role="归并全书术语表", model=analysis_model),
    )

phase("校验并落盘分析结果")
tmp_ch = analysis_dir / "_chapters.tmp.json"
tmp_gl = analysis_dir / "_glossary.tmp.json"
tmp_ch.write_text(json.dumps(chapters_res, ensure_ascii=False, indent=2), encoding="utf-8")
tmp_gl.write_text(json.dumps(glossary_res, ensure_ascii=False, indent=2), encoding="utf-8")

saved = await _run_cli([
    "analyze", "save",
    "--book-dir", book_dir,
    "--chapters-file", str(tmp_ch),
    "--glossary-file", str(tmp_gl),
    "--max-terms", str(max_terms),
])
tmp_ch.unlink(missing_ok=True)
tmp_gl.unlink(missing_ok=True)

log(f"分析完成：共 {saved.get('chapters_count', 0)} 章，术语 {saved.get('glossary_count', 0)} 条。")
print(json.dumps({"ok": True, "model_used": analysis_model, "strategy": plan["strategy"], **saved}, ensure_ascii=False, indent=2))
