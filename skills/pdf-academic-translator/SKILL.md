---
name: pdf-academic-translator
description: >-
  将外文人文社科 PDF 翻译为简体中文并输出同页 PDF、含章末双向脚注 EPUB 与校对 Markdown，
  或将中文扫描书（含竖排繁体）本地转横排简体并重排版为 PDF。免外部翻译 API Key，
  通过 Antigravity run_workflow 并发子代理完成全书分析、跨页合并与翻译，支持纯 HTTP
  轻量化 PaddleOCR 识别、多令牌轮转、导入 unSCAN/网页版 JSON 及原生数字 PDF 直提。
---

# PDF 学术翻译与重排版插件（v2.0）

本技能面向人文社科 PDF 的两大核心任务：
1. **外文学术翻译模式**：支持整本或指定页码范围，输出原书同目录的 `<书名>_中文翻译.pdf`（局部范围可拼接原书原页保持总页数一致）、`<书名>_中文翻译.epub`（按章组织，含章末脚注与正文双向跳转）与 `<书名>_校对.md`。
2. **中文书重排版模式**：只识别不翻译，支持竖排繁体扫描书经本地 OpenCC 转横排简体，输出原书同目录的 `<书名>_重排版.pdf`（不调用大模型，不生成 EPUB）。

## 一、核心工程原则

1. **免外部翻译 API Key，统一走 `run_workflow` 子代理编排**：
   - 全书分析（章节结构、每章梗概、术语表）通过 `workflows/analyze_workflow.py` 调用 `pro`（大部头超长文本自动 Map-Reduce）；
   - 疑难跨页判断、并发批量翻译与缺块补译通过 `workflows/translate_workflow.py` 首选 `"Gemini Helium (Low)"`（若运行时仅支持档位别名则按配置回退）；
   - 所有子代理均为**一次性只读任务**、只返回严格 Schema JSON、严禁直接写盘；本地 CLI 负责校验与原子落盘。
2. **外置工作区，插件目录严格只读**：
   - 配置、多令牌秘钥（`secrets.yaml`）、字体缓存与每本书的中间产物默认存放在 `~/.pdf-academic-translator/`（可通过 `PDF_TRANSLATOR_HOME` / `config.yaml` 自定义）；
   - 最终成品默认直接写入原 PDF 同目录，绝不污染插件源码目录。
3. **OCR 永久断点续传，严禁无故重跑**：
   - 云端 OCR 采用纯 `httpx` 直连 PaddleOCR v2 API（默认 `PaddleOCR-VL-1.6`，兼容 `PP-StructureV3`），支持多令牌自动轮转与分段缓存；除非用户明确要求，严禁传 `--rerun` 覆盖已有识别缓存。
   - 若用户已持有 `unSCAN`、PaddleOCR 网页版或 API 导出的 JSON/JSONL，直接用 `ocr import` 导入，零额外额度消耗。
4. **结构化提质与省 Token 机制**：
   - **先全书级跨页判定与合并，再按字符预算动态切批**，绝不在批次边界切断跨页句；
   - **参考文献（`reference_content` / `references`）本地直通保留原文**，不送模型；
   - 同批内按真实阅读顺序混合翻译普通段与跨页段，本地通过安全比例切分回填各页（保护 `^{12}` 上标、标点与专名不被劈断）；
   - 遇安全策略拦截换新任务重试 1 次，仍拦截则保留原文标 `【待人工复核】` 并继续，不中断全书。
5. **自然清晰的中文交互**：
   - 不使用机械背稿模板；每一步用简明自然的中文说明进展，并引用 CLI 返回的真实统计数字（页数、批次数、缺块数、截断页、脚注链接数等）。

## 二、统一命令行工具（`scripts/translator.py`）

使用插件独立虚拟环境 `.venv` 的 Python（首次使用先在插件根目录执行 `uv sync`）运行 `scripts/translator.py`：

| 子命令 | 作用 |
| :--- | :--- |
| `init [--download-fonts] [--set-tokens ...]` | 初始化 `~/.pdf-academic-translator/`，检测字体与令牌就绪状态 |
| `probe --pdf <PDF>` | 检测页数、内嵌书签与原生数字文本层质量，给出输入通道建议 |
| `ocr test-tokens` | 零额度测试已配置 PaddleOCR 令牌连通性 |
| `ocr run --pdf <PDF> [--engine ...] [--start N --end M]` | 纯 HTTP 分段云端识别（多令牌轮转 + 断点续传） |
| `ocr import --files <JSON/JSONL...> [--pdf <PDF>]` | 自动识别并导入网页版 JSON / API JSONL / `unSCAN` JSON |
| `ocr extract-digital --pdf <PDF>` | 从干净数字版 PDF 本地直提文本块（免 OCR 额度） |
| `prep --book-dir <DIR> [--simplify]` | 清理冗余字段、提取印刷页码，中文繁体书加 `--simplify` 繁转简 |
| `boundaries prepare --book-dir <DIR> [--range A-B]` | 全书级跨页边界扫描（规则强制合并 + 生成疑难边界清单） |
| `analyze prepare --book-dir <DIR> [--range A-B]` | 生成分析输入（含原 PDF 书签，自动判定直通或 Map-Reduce） |
| `batch plan --book-dir <DIR>` | 参考文献本地直通 + 按字符预算动态切批 |
| `verify --book-dir <DIR>` | 全书本地完整性/重复校验并生成带上下文的补译清单 |
| `assemble --book-dir <DIR> --mode translate\|retypeset` | 安全跨页回填、生成排版输入 JSON 与校对稿（翻译模式） |
| `build --book-dir <DIR> --target pdf\|epub\|all [--stitch] [--canvas WxH]` | 排版生成同页 PDF（局部范围可 `--stitch` 拼回原页）与含双向脚注 EPUB |
| `status [--book-dir <DIR> \| --all]` | 查看单书或全工作区进度、人工复核项与产出路径 |

## 三、标准执行流程

### 模式 A：外文学术翻译

1. **环境与文件体检**：运行 `init` 与 `probe --pdf <PDF>`（若已有 OCR 文件则直接 `ocr import`）。
2. **获取识别文本**：按体检与用户选择走 `ocr import` / `ocr extract-digital` / `ocr run`，随后执行 `prep`。
3. **检查点确认**：向用户汇报总页数、清理统计，确认**页码范围（默认全书）**及是否启动分析与翻译。
4. **全书分析（`run_workflow`）**：调用 `run_workflow` 运行 `workflows/analyze_workflow.py`（传入 `book_dir`、`page_range`），产出 `chapters.json/.md` 与 `glossary.json/.md`。
5. **跨页合并、并发翻译与补译（`run_workflow`）**：先运行 `boundaries prepare`，再调用 `run_workflow` 运行 `workflows/translate_workflow.py`（自动完成疑难跨页判断 → 动态切批 → 并发翻译 → 完整性校验与定向补译）。
6. **组装与排版交付**：运行 `assemble --mode translate`，确认可选 EPUB 元数据或纸张画布后运行 `build --target all`（若仅翻译局部范围且原 PDF 存在，默认加 `--stitch` 拼回范围外原页）。
7. **完成汇报**：附上成品 PDF、EPUB、校对稿、章节梗概与术语表的可点击路径，列出截断页/救援页/人工复核项（无则说明全部通过）。

### 模式 B：中文书重排版（不翻译）

1. 运行 `init`、`probe`，经 `ocr import` / `ocr extract-digital` / `ocr run` 获取识别结果。
2. 运行 `prep --simplify`（简体书可省略 `--simplify`），再执行 `assemble --mode retypeset` 与 `build --target pdf`（可选 `--canvas WxH`）。

## 四、必须停下来向用户确认的五种情况

1. **缺少配置或字体**：未检测到 PaddleOCR 令牌（且需要走云端 OCR）或缺少思源宋体 OTF 时，先征得同意再运行 `init --download-fonts` 或引导写入 `secrets.yaml`。
2. **原生数字 PDF 分流**：`probe` 判定文本层干净时，向用户提供二选一：**本地秒提（零额度）** vs **云端 PaddleOCR 版面识别（多栏/复杂脚注更准）**。
3. **启动大模型分析与翻译前**：汇报页数、页码范围、预计模式与模型档位（`pro` 分析 + `"Gemini Helium (Low)"` 批量翻译），确认后再启动 `run_workflow`。
4. **异常与人工复核**：OCR 识别页数与原 PDF 不一致、全自动补译 1 轮后仍有缺失块、或排版出现截断页时，附上真实统计与日志路径请用户定夺。
5. **强制重跑云端 OCR**：仅在用户明确同意后才能加 `--rerun` 覆盖已有识别缓存。

## 五、按需查阅的详细文档

- 详细管线、CLI 选项与异常处理 → [references/pipeline.md](references/pipeline.md)
- 人文社科中文学术翻译风格指南 → [references/translation-style.md](references/translation-style.md)
- 工作流结构化提示词模板 → [references/prompt-templates.md](references/prompt-templates.md)
