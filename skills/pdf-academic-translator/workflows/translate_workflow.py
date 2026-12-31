# -*- coding: utf-8 -*-
"""Antigravity run_workflow: Cross-page judgment, concurrent batched translation, and missing-unit refill.

Pure Python stdlib only — invokes the plugin's isolated .venv CLI for all third-party operations.

Inputs (args):
  - book_dir (str, required): External workspace directory for the book.
  - plugin_root (str, optional): Plugin repository root (auto-detected from Cwd / WORKSPACES).
  - page_range (str, optional): e.g. "10-80"; omit for full book.
  - model (str, optional): Preferred translation model (default from config.yaml: "Gemini Helium (Low)").
  - fallback_model (str, optional): Fallback tier alias if runtime rejects exact model string (default "flash").
  - concurrency (int, optional): Concurrent translation subagents (default from config.yaml: 4).
  - target_chars (int, optional): Dynamic chunk target characters.
  - max_chars (int, optional): Dynamic chunk hard ceiling.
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
STYLE_GUIDE = (SKILL_DIR / "references" / "translation-style.md").read_text(encoding="utf-8")

cli_lock = asyncio.Lock()


async def _run_cli(cmd_args: list[str]) -> dict:
    async with cli_lock:
        cmd = [PY_EXE, CLI_SCRIPT, *cmd_args]
        env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
        out = await asyncio.to_thread(subprocess.check_output, cmd, text=True, encoding="utf-8", env=env)
        return json.loads(out)


init_info = await _run_cli(["init"])
models_cfg = init_info.get("models") or {}
tr_cfg = init_info.get("translation") or {}

book_dir = str(args["book_dir"])
page_range = args.get("page_range") or ""
preferred_model = str(args.get("model") or models_cfg.get("translation") or "Gemini Helium (Low)")
fallback_model = str(args.get("fallback_model") or models_cfg.get("translation_fallback") or "flash")
concurrency = int(args.get("concurrency") or tr_cfg.get("concurrency") or 4)
target_chars = int(args.get("target_chars") or tr_cfg.get("target_batch_chars") or 14000)
max_chars = int(args.get("max_chars") or tr_cfg.get("max_batch_chars") or 20000)

BOUNDARY_SCHEMA = {
    "type": "object",
    "properties": {
        "pairs": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "pair_id": {"type": "string"},
                    "same_paragraph": {"type": "boolean"},
                },
                "required": ["pair_id", "same_paragraph"],
            },
        }
    },
    "required": ["pairs"],
}

TRANSLATE_SCHEMA = {
    "type": "object",
    "properties": {
        "translations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "unit_id": {"type": "string"},
                    "text": {"type": "string"},
                },
                "required": ["unit_id", "text"],
            },
        }
    },
    "required": ["translations"],
}

SAFETY_BLOCK_RE = re.compile(
    r"PROHIBITED_CONTENT|HARM_CATEGORY|SAFETY_BLOCKED|content_filter|policy_violation|RECITATION",
    re.I,
)
MODEL_ERR_RE = re.compile(
    r"invalid model|unsupported model|unknown model|model.*must be|not a valid model",
    re.I,
)

runtime_state = {"active_model": preferred_model, "fell_back": False}


async def _call_translator(prompt: str, *, schema: dict, role: str) -> dict:
    model_to_use = runtime_state["active_model"]
    try:
        return await agent(prompt, type_name="research", schema=schema, role=role, model=model_to_use)
    except Exception as exc:
        if (
            not runtime_state["fell_back"]
            and fallback_model
            and fallback_model != model_to_use
            and MODEL_ERR_RE.search(str(exc))
        ):
            log(f"模型 '{model_to_use}' 未被 run_workflow 直接接受，自动切换至回退档位 '{fallback_model}'")
            runtime_state["active_model"] = fallback_model
            runtime_state["fell_back"] = True
            return await agent(prompt, type_name="research", schema=schema, role=role, model=fallback_model)
        raise


def _format_glossary(terms: list[dict]) -> str:
    if not terms:
        return "（无术语表）"
    return "\n".join(f"- {t['source']} => {t['target']}" for t in terms)


def _build_translate_prompt(batch_data: dict, *, retry_note: str = "") -> str:
    units_json = json.dumps(batch_data["units"], ensure_ascii=False, indent=2)
    return (
        "你是专业的人文社科著作译者（严禁修改任何本地文件，只通过 finish 返回严格符合 Schema 的 JSON）。\n"
        "请将下方按阅读顺序排列的待翻单元全部译为正式、流畅、无翻译腔的简体中文学术书面语（自行识别源语言）。\n\n"
        "核心要求：\n"
        "1. 信息零遗漏：完整传达原文含义，不得跳过修饰语、插入语、引文与例证。\n"
        "2. 跨页段整体译：kind='crosspage' 的单元是已拼接好的完整逻辑段，必须作为连贯整体翻译，不要拆句、不要自行分页切分。\n"
        "3. 术语一致：严格遵守下方术语表；普通外文词必须译出，专有名词首次出现可括号附注原文。\n"
        "4. 保留上标与标注：原文中的脚注编号上标（如 ^{12}、¹²、[12]）必须原位保留为 ^{12} 格式。\n"
        "5. 严禁漏项：必须为输入中每一个 unit_id 输出对应译文，不可合并或更改 unit_id。\n"
        f"{retry_note}\n"
        f"=== 相关章节梗概 ===\n{batch_data.get('chapter_context', '（无）')}\n\n"
        f"=== 术语表 ===\n{_format_glossary(batch_data.get('glossary') or [])}\n\n"
        f"=== 中文学术翻译风格指南 ===\n{STYLE_GUIDE}\n\n"
        f"=== 本批待翻单元 ===\n{units_json}"
    )


def _build_refill_prompt(task: dict) -> str:
    units_json = json.dumps(task["units"], ensure_ascii=False, indent=2)
    return (
        "你是专业的人文社科著作译者（严禁修改任何本地文件，只通过 finish 返回 JSON）。\n"
        "下方是需要定向补译的缺失单元。每个单元附带了 prev_context 和 next_context 仅作语境参考，"
        "**请只翻译 text 字段本身**，切勿把上下文混入译文。\n\n"
        f"=== 相关章节梗概 ===\n{task.get('chapter_context', '（无）')}\n\n"
        f"=== 术语表 ===\n{_format_glossary(task.get('glossary') or [])}\n\n"
        f"=== 中文学术翻译风格指南 ===\n{STYLE_GUIDE}\n\n"
        f"=== 待补译单元 ===\n{units_json}"
    )


bpath = Path(book_dir)
trans_dir = bpath / "translation"
trans_dir.mkdir(parents=True, exist_ok=True)

# ── Phase 1: Full-book cross-page boundary resolution & dynamic batching ──
phase("全书级跨页边界判定与动态切批")
merged_path = bpath / "analysis" / "merged_units.json"
manifest_path = bpath / "batches" / "manifest.json"

if not merged_path.is_file():
    bnd_args = ["boundaries", "prepare", "--book-dir", book_dir]
    if page_range:
        bnd_args.extend(["--range", page_range])
    bnd_plan = await _run_cli(bnd_args)
    log(
        f"全书相邻页边界共 {bnd_plan['total_adjacent_pairs']} 处："
        f"规则强制合并 {bnd_plan['forced_merge_count']}，自动分段 {bnd_plan['auto_separate_count']}，"
        f"待模型判定 {bnd_plan['ambiguous_count']}"
    )

    if not bnd_plan["merged_ready"]:
        bdata = json.loads((bpath / "analysis" / "boundaries.json").read_text(encoding="utf-8"))
        ambiguous = bdata.get("ambiguous_pairs") or []
        judgments = []
        for i in range(0, len(ambiguous), 40):
            chunk = ambiguous[i:i + 40]
            bp_prompt = (
                "你是书籍排版边界判定员（严禁修改任何文件，只返回 JSON）。\n"
                "请判断以下每一对相邻页边界片段（前页尾与后页首）是否属于同一段落或同一句子的延续"
                "（注意辨别缩写句点、连字符断词、冒号/破折号承接与未完结短行）。\n\n"
                f"{json.dumps(chunk, ensure_ascii=False, indent=2)}"
            )
            res = await _call_translator(
                bp_prompt,
                schema=BOUNDARY_SCHEMA,
                role=f"跨页判定 {i + 1}-{i + len(chunk)}",
            )
            judgments.extend(res.get("pairs") or [])

        tmp_j = bpath / "analysis" / "_judgments.tmp.json"
        tmp_j.write_text(json.dumps({"pairs": judgments}, ensure_ascii=False, indent=2), encoding="utf-8")
        applied = await _run_cli(["boundaries", "apply", "--book-dir", book_dir, "--judgments-file", str(tmp_j)])
        tmp_j.unlink(missing_ok=True)
        log(
            f"全书逻辑单元合并完成：共 {applied['total_units']} 单元"
            f"（跨页合并 {applied['crosspage_units']}，本地直通参考文献/非文字 {applied['bypass_units']}）"
        )

if not manifest_path.is_file():
    plan_res = await _run_cli([
        "batch", "plan",
        "--book-dir", book_dir,
        "--target-chars", str(target_chars),
        "--max-chars", str(max_chars),
    ])
    log(
        f"动态切批完成：共 {plan_res['batch_count']} 批（均字数 {plan_res['avg_chars_per_batch']}），"
        f"本地直通跳过 {plan_res['bypass_block_count']} 个参考文献/非文字块"
    )

manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
pending_batches = []
for bmeta in manifest.get("batches") or []:
    bid = bmeta["batch_id"]
    res_file = trans_dir / f"{bid}.result.json"
    if res_file.is_file():
        existing = json.loads(res_file.read_text(encoding="utf-8"))
        if existing.get("status") in ("ok", "manual_review") and not existing.get("missing_ids"):
            continue
    pending_batches.append(bmeta)

log(f"总计 {len(manifest['batches'])} 批，已完成 {len(manifest['batches']) - len(pending_batches)} 批，本次待译 {len(pending_batches)} 批。")

# ── Phase 2: Concurrent batched translation ──
phase(f"并发批量翻译（并发={concurrency}，首选模型={preferred_model}）")
sem = asyncio.Semaphore(concurrency)


async def translate_one(bmeta: dict) -> dict:
    bid = bmeta["batch_id"]
    async with sem:
        batch_data = json.loads(Path(bmeta["path"]).read_text(encoding="utf-8"))
        prompt = _build_translate_prompt(batch_data)
        last_err = ""
        safety_retried = False
        net_tries = 0

        while net_tries < 3:
            try:
                res = await _call_translator(
                    prompt,
                    schema=TRANSLATE_SCHEMA,
                    role=f"翻译 {bid} (p.{batch_data['page_start']}-{batch_data['page_end']})",
                )
                tmp_pay = trans_dir / f"_{bid}.payload.tmp.json"
                tmp_pay.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
                sub = await _run_cli([
                    "batch", "submit",
                    "--book-dir", book_dir,
                    "--batch-id", bid,
                    "--payload-file", str(tmp_pay),
                ])
                tmp_pay.unlink(missing_ok=True)
                log(f"[{bid}] 完成：{sub['translated_count']}/{sub['total_units']}，缺漏 {len(sub['missing_ids'])}")
                return {"batch_id": bid, "ok": True, "submit": sub}
            except Exception as exc:
                last_err = str(exc)
                if SAFETY_BLOCK_RE.search(last_err):
                    if not safety_retried:
                        safety_retried = True
                        log(f"[{bid}] 触发接口安全过滤，换新任务重试 1 次")
                        continue
                    await _run_cli([
                        "batch", "mark-review",
                        "--book-dir", book_dir,
                        "--batch-id", bid,
                        "--reason", f"安全策略过滤拦截: {last_err[:120]}",
                    ])
                    log(f"[{bid}] 仍被安全过滤拦截，已保留原文并标记【待人工复核】，继续后续批次")
                    return {"batch_id": bid, "ok": True, "manual_review": True}
                net_tries += 1
                if net_tries < 3:
                    await asyncio.sleep(3 * net_tries)

        log(f"[{bid}] 多次尝试失败：{last_err[:200]}")
        return {"batch_id": bid, "ok": False, "error": last_err}


batch_results = await parallel(pending_batches, translate_one) if pending_batches else []

# ── Phase 3: Local verification & targeted context-windowed refill ──
phase("本地完整性校验与缺块定向补译")
verify_report = await _run_cli(["verify", "--book-dir", book_dir])

refill_runs = []
if verify_report.get("refill_tasks"):
    log(f"检测到 {verify_report['missing_units']} 个缺失单元，启动 1 轮带上下文定向补译。")

    async def refill_one(task: dict) -> dict:
        bid = task["batch_id"]
        missing_ids = task["missing_ids"]
        async with sem:
            try:
                res = await _call_translator(
                    _build_refill_prompt(task),
                    schema=TRANSLATE_SCHEMA,
                    role=f"补译 {bid} ({len(missing_ids)} 单元)",
                )
                tmp_pay = trans_dir / f"_{bid}.refill.tmp.json"
                tmp_pay.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
                sub = await _run_cli([
                    "batch", "submit",
                    "--book-dir", book_dir,
                    "--batch-id", bid,
                    "--payload-file", str(tmp_pay),
                    "--expected-ids", *missing_ids,
                ])
                tmp_pay.unlink(missing_ok=True)
                return {"batch_id": bid, "ok": True, "remaining_missing": len(sub["missing_ids"])}
            except Exception as exc:
                err_str = str(exc)
                if SAFETY_BLOCK_RE.search(err_str):
                    await _run_cli([
                        "batch", "mark-review",
                        "--book-dir", book_dir,
                        "--batch-id", bid,
                        "--reason", f"补译阶段安全策略拦截: {err_str[:120]}",
                        "--unit-ids", *missing_ids,
                    ])
                    return {"batch_id": bid, "ok": True, "manual_review": True}
                return {"batch_id": bid, "ok": False, "error": err_str}

    refill_runs = await parallel(verify_report["refill_tasks"], refill_one)
    verify_report = await _run_cli(["verify", "--book-dir", book_dir])

summary_out = {
    "ok": verify_report["ok"],
    "preferred_model": preferred_model,
    "active_model_used": runtime_state["active_model"],
    "fell_back": runtime_state["fell_back"],
    "batches_executed": len(batch_results),
    "refill_executed": len(refill_runs),
    "total_translatable_units": verify_report["total_translatable_units"],
    "bypass_block_count": verify_report["bypass_block_count"],
    "translated_units": verify_report["translated_units"],
    "missing_units": verify_report["missing_units"],
    "manual_review_units": verify_report["manual_review_units"],
}
log(
    f"翻译管线结束：ok={summary_out['ok']}，模型={summary_out['active_model_used']}，"
    f"已译 {summary_out['translated_units']}/{summary_out['total_translatable_units']}，"
    f"缺漏 {summary_out['missing_units']}，人工复核 {summary_out['manual_review_units']}"
)
print(json.dumps(summary_out, ensure_ascii=False, indent=2))
