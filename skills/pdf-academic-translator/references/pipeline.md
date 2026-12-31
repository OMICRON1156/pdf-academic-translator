# PDF 学术翻译与重排版管线手册

## 一、环境与外置配置

### 1. Python 虚拟环境
插件采用标准 `pyproject.toml` 管理轻量依赖（已移除 `paddleocr` 大包与 `ocr-venv`），首次使用在插件根目录运行：

```powershell
uv sync
```

之后用插件 `.venv` 中的 Python 调用 `skills/pdf-academic-translator/scripts/translator.py`。

### 2. 外置目录结构（默认 `~/.pdf-academic-translator/`）
可通过环境变量 `PDF_TRANSLATOR_HOME` 迁移整个配置根，或通过 `PDF_TRANSLATOR_WORKDIR` 覆盖工作区路径：

```text
~/.pdf-academic-translator/
├── config.yaml            # 模型档位、切批字符预算、并发度、OCR 引擎、自定义字体目录
├── secrets.yaml           # 本机私有 PaddleOCR 访问令牌列表（绝不入库/不打印到日志）
├── fonts/                 # 自动下载的 SourceHanSerifSC-Regular.otf / Heavy.otf
└── workspace/
    └── <书名>_<指纹8位>/
        ├── state.json
        ├── raw_ocr/       # seg_001_*.jsonl 永久缓存 + ocr_state.json + merged_raw.json
        ├── cleaned/       # cleaned.json + clean_report.txt
        ├── analysis/      # analysis_input.json / chapters.json(.md) / glossary.json(.md) / merged_units.json
        ├── batches/       # manifest.json / bypass_blocks.json / B001.json ...
        ├── translation/   # B001.result.json ... / summary.json / manual_review.json
        ├── typeset/       # typeset_input.json / font_subset/（字符集哈希缓存）
        └── logs/          # ocr.log / translate.log / typeset.log（令牌自动脱敏）
```

### 3. PaddleOCR 令牌获取与配置
- 前往百度 AI Studio 访问令牌页 `https://aistudio.baidu.com/account/accessToken` 复制令牌（支持多账号多令牌轮转）。
- 写入 `~/.pdf-academic-translator/secrets.yaml`（或运行 `translator.py init --set-tokens <TOK1> <TOK2>`），再用 `translator.py ocr test-tokens` 零额度验证连通性。

## 二、多源文本提取通道

| 通道 | 适用场景 | 命令 |
| :--- | :--- | :--- |
| **已有 OCR 导入** | 手头已有 `unSCAN` 导出 JSON、PaddleOCR 网页版 JSON、或 API JSONL | `translator.py ocr import --files <路径...> --pdf <原PDF>` |
| **原生数字 PDF 直提** | `probe` 判定为干净数字 PDF、单栏无复杂版面、想零额度秒提 | `translator.py ocr extract-digital --pdf <原PDF>` |
| **云端纯 HTTP OCR** | 扫描版 PDF、多栏/密集脚注/竖排繁体书（推荐，版面标签最准确） | `translator.py ocr run --pdf <原PDF>` |

> 云端 OCR 遇到 429 限额时自动切换池内下一个令牌；遇到 503/超时自动冷却并重试；中途中断只需重新运行相同命令，已完成分段会自动复用缓存。

## 三、动态工作流参数说明

### 1. `workflows/analyze_workflow.py`
通过 Antigravity `run_workflow` 工具执行，`Args` 字段：
- `book_dir`（必填）：单书外部工作区路径（来自 `probe` / `prep` 输出）
- `page_range`（可选）：如 `"10-80"`，省略则全书
- `model`（可选）：默认读取 `config.yaml` 的 `models.analysis`（默认 `"pro"`）
- `concurrency`（可选）：大部头 Map-Reduce 分片并发数，默认 `3`

### 2. `workflows/translate_workflow.py`
通过 Antigravity `run_workflow` 工具执行，`Args` 字段：
- `book_dir`（必填）：单书外部工作区路径
- `page_range`（可选）：如 `"10-80"`，省略则全书
- `model`（可选）：默认读取 `config.yaml` 的 `models.translation`（默认 `"Gemini Helium (Low)"`）
- `fallback_model`（可选）：默认 `"flash"`，仅当 `run_workflow` 运行时报错不接受精确模型名时启用
- `concurrency`（可选）：并发翻译批次数，默认读取配置（`4`）
- `target_chars` / `max_chars`（可选）：覆盖动态切批字符预算（默认 `14000` / `20000`）

## 四、异常与容错约定

1. **安全策略过滤拦截**：翻译批次若触发接口内容安全拒绝（如涉及敏感历史、宗教或政治史料），工作流会自动换新子任务重试 1 次；仍被拦截则调用 `batch mark-review` 保留原文并加注 `【待人工复核】`，同时登记到 `translation/manual_review.json`，不中断剩余批次。
2. **缺块定向补译**：并发翻译结束后自动调用 `verify`；对任何遗漏或空译单元，工作流自动打包其前后相邻单元作为只读上下文窗口，执行 1 轮定向补译。
3. **局部页码拼接原页**：若用户只翻译局部范围（如 `50-120` 页），运行 `build --target all --stitch` 时，系统会先排版第 50–120 页，再把原书第 1–49 页与第 121 页至书末无损拼回同一份 PDF，确保页码与原书严丝合缝。
4. **EPUB 双向脚注**：`epub_builder.py` 会按章收拢所有 `footnote` 块至章末 `<section class="footnotes">`，并将正文中的 `^{n}` 上标与同页/邻页脚注精准关联为双向跳转链接（未匹配到正文上标的脚注仍完整保留在章末注释区）。
