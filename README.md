# 📖 PDF Academic Translator v2.0（Antigravity 插件）

面向人文社科 PDF 的原生 **Antigravity (AGY) 插件**：**彻底移除外部翻译大模型 API Key**，直接调用 Antigravity 内置 `run_workflow` 子代理并发完成全书分析、跨页合并与中文翻译；支持输出与原书同页面的中文 PDF、按章组织且带**双向章末脚注**的 EPUB 以及校对稿 Markdown，也支持将中文竖排繁体扫描书本地转横排简体 PDF。

---

## v2.0 核心升级亮点

- **免外部翻译 API Key**：全书分析（章节结构、每章梗概、术语表）与并发翻译全部交给 Antigravity `run_workflow` 子代理（默认 `pro` 做全书分析，`"Gemini Helium (Low)"` 做批量翻译；均可在 `config.yaml` 自定义），JSON Schema 强约束结构化返回，子代理只读不写盘、本地校验原子落盘。
- **全书级跨页合并 + 字符预算动态切批**：先在全书范围内判定相邻页跨页段落并合并，再按原文字符数动态装箱切批，彻底消除旧版每 40 页边界截断跨页句以及密集页爆输出上限的问题。
- **参考文献本地直通**：`reference_content` / `references` 本地旁路原样保留，不消耗任何模型 Token，杜绝书目幻觉或删改。
- **轻量化纯 HTTP PaddleOCR 客户端**：基于 `httpx` 直连官方 `/api/v2/ocr/jobs` 异步接口，移除几百 MB 的 `paddleocr` SDK 与独立 `ocr-venv`；支持外置多令牌轮转冷却与分段级永久断点续传；原生支持直接导入 `unSCAN`、PaddleOCR 网页版或 API 导出的 JSON/JSONL，并支持干净数字版 PDF 可选本地直提。
- **排版与交付增强**：
  - 跨页译文采用保护 `^{12}` 上标、引号与专名的安全比例切分；
  - EPUB 不再丢弃脚注，按章归拢为章末注释并支持正文上标与注释双向跳转；
  - 局部页码翻译支持将任意范围外的原书原页无损拼回同一份 PDF，页数与原书完全一致；
  - 中间缓存、配置、秘钥与字体全部外置到 `~/.pdf-academic-translator/`，最终成品默认直接写入原 PDF 同目录，插件目录严格只读。

---

## 安装与配置

### 1. 准备运行环境（推荐使用 `uv`）

```bash
git clone https://github.com/OMICRON1156/pdf-academic-translator.git
cd pdf-academic-translator
uv sync
```

### 2. 在 Antigravity 中挂载插件

方式 A：直接放入全局插件目录 `~/.gemini/config/plugins/pdf-academic-translator/`。  
方式 B：在 `~/.gemini/config/plugins.json` 中指向你的源码仓库父目录并加入 `include_only`：

```json
{
  "entries": [
    {
      "path": "/path/to/your/workspace",
      "include_only": ["pdf-academic-translator"]
    }
  ]
}
```

### 3. 初始化外置配置、字体与 PaddleOCR 令牌（可选）

```bash
# 初始化 ~/.pdf-academic-translator/，自动探测思源宋体（缺失时可加 --download-fonts 一键下载）
uv run pdf-translator init --download-fonts

# 如需处理扫描版 PDF，将百度 AI Studio 访问令牌写入本地 secrets.yaml（支持多个令牌轮转）
uv run pdf-translator init --set-tokens YOUR_TOKEN_1 YOUR_TOKEN_2

# 零额度测试令牌连通性
uv run pdf-translator ocr test-tokens
```

> 百度 AI Studio 访问令牌获取地址：`https://aistudio.baidu.com/account/accessToken`。若你直接导入 `unSCAN` / 网页版 OCR JSON 或处理原生数字 PDF，可跳过令牌配置。

---

## 在 Antigravity 中使用

直接向 Antigravity 发送自然语言指令即可：

- **外文学术翻译**：「帮我翻译 `D:\Books\demo.pdf`，先试翻第 1–50 页，生成同页中文 PDF 和带脚注的 EPUB」
- **复用已有 OCR**：「用 `D:\Downloads\book.json` 搭配原书 `D:\Books\book.pdf` 直接分析并翻译全书」
- **中文竖排繁体转横排简体**：「把这本竖排繁体中文扫描书转成横排简体并重新排版为 PDF」

---

## 开源许可

本项目采用 **WTFPL** 许可证，详见 [LICENSE](LICENSE)。排版默认使用的思源宋体（Source Han Serif SC）遵循 **SIL OFL 1.1** 开源许可。
