"""Externalized configuration, secret token resolution, path helpers, and font probing."""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

import yaml

APP_NAME = "pdf-academic-translator"
PLUGIN_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_HOME = Path.home() / ".pdf-academic-translator"

DEFAULT_OCR_ENGINE = "PaddleOCR-VL-1.6"
SUPPORTED_OCR_ENGINES = (
    "PaddleOCR-VL-1.6",
    "PP-StructureV3",
    "PaddleOCR-VL-1.5",
    "PaddleOCR-VL",
)

FONT_FILENAMES = (
    "SourceHanSerifSC-Regular.otf",
    "SourceHanSerifSC-Heavy.otf",
)

_OCR_JSON_SUFFIX_RE = re.compile(
    r"(?:\.pdf)?(?:_by_PaddleOCR[\w.\-]*|_cleaned|_清理|_OCR)?\.(?:json|jsonl)$",
    re.IGNORECASE,
)


@dataclass
class OCRConfig:
    engine: str = DEFAULT_OCR_ENGINE
    chunk_pages: int = 40
    concurrency: int = 2
    poll_timeout_sec: float = 300.0
    request_timeout_sec: float = 120.0
    base_url: str = "https://paddleocr.aistudio-app.com"


@dataclass
class ModelConfig:
    analysis: str = "pro"
    translation: str = "Gemini Helium (Low)"
    translation_fallback: str = "flash"


@dataclass
class TranslationConfig:
    target_batch_chars: int = 14000
    max_batch_chars: int = 20000
    concurrency: int = 4
    force_merge_min_len: int = 60
    long_book_char_threshold: int = 120000
    map_chunk_chars: int = 80000
    max_glossary_terms: int = 250


@dataclass
class AppConfig:
    home_dir: Path = field(default_factory=lambda: get_home_dir())
    workdir: Path = field(default_factory=lambda: get_home_dir() / "workspace")
    fonts_dir: str = ""
    python_executable: str = ""
    ocr: OCRConfig = field(default_factory=OCRConfig)
    models: ModelConfig = field(default_factory=ModelConfig)
    translation: TranslationConfig = field(default_factory=TranslationConfig)

    def to_dict(self) -> dict[str, Any]:
        return {
            "workdir": str(self.workdir),
            "fonts_dir": self.fonts_dir,
            "python_executable": self.python_executable,
            "ocr": {
                "engine": self.ocr.engine,
                "chunk_pages": self.ocr.chunk_pages,
                "concurrency": self.ocr.concurrency,
                "poll_timeout_sec": self.ocr.poll_timeout_sec,
                "request_timeout_sec": self.ocr.request_timeout_sec,
                "base_url": self.ocr.base_url,
            },
            "models": {
                "analysis": self.models.analysis,
                "translation": self.models.translation,
                "translation_fallback": self.models.translation_fallback,
            },
            "translation": {
                "target_batch_chars": self.translation.target_batch_chars,
                "max_batch_chars": self.translation.max_batch_chars,
                "concurrency": self.translation.concurrency,
                "force_merge_min_len": self.translation.force_merge_min_len,
                "long_book_char_threshold": self.translation.long_book_char_threshold,
                "map_chunk_chars": self.translation.map_chunk_chars,
                "max_glossary_terms": self.translation.max_glossary_terms,
            },
        }


def get_home_dir() -> Path:
    raw = os.environ.get("PDF_TRANSLATOR_HOME", "").strip()
    if raw:
        return Path(raw).expanduser().resolve()
    return DEFAULT_HOME.resolve()


def _expand_path(raw: str) -> Path:
    return Path(raw).expanduser().resolve()


def _read_yaml_dict(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
        return loaded if isinstance(loaded, dict) else {}
    except Exception:
        return {}


def load_config(config_path: Path | None = None, home_dir: Path | None = None) -> AppConfig:
    """Load external configuration with environment variable overrides."""
    hdir = (home_dir or get_home_dir()).resolve()
    cfg_file = config_path or (hdir / "config.yaml")
    raw = _read_yaml_dict(cfg_file)

    workdir_raw = (
        os.environ.get("PDF_TRANSLATOR_WORKDIR", "").strip()
        or os.environ.get("PDFTRANSLATOR_WORKSPACE", "").strip()
        or str(raw.get("workdir") or "").strip()
    )
    workdir = _expand_path(workdir_raw) if workdir_raw else (hdir / "workspace")

    fonts_dir = (
        os.environ.get("PDF_TRANSLATOR_FONTS_DIR", "").strip()
        or os.environ.get("PDFTRANSLATOR_FONTS_DIR", "").strip()
        or str(raw.get("fonts_dir") or "").strip()
    )

    py_exe = (
        os.environ.get("PDF_TRANSLATOR_PYTHON", "").strip()
        or str(raw.get("python_executable") or "").strip()
    )

    ocr_raw = raw.get("ocr") if isinstance(raw.get("ocr"), dict) else {}
    ocr = OCRConfig(
        engine=str(ocr_raw.get("engine") or DEFAULT_OCR_ENGINE),
        chunk_pages=max(1, int(ocr_raw.get("chunk_pages", 40))),
        concurrency=max(1, int(ocr_raw.get("concurrency", 2))),
        poll_timeout_sec=float(ocr_raw.get("poll_timeout_sec", 300.0)),
        request_timeout_sec=float(ocr_raw.get("request_timeout_sec", 120.0)),
        base_url=str(
            os.environ.get("PADDLEOCR_BASE_URL", "").strip()
            or ocr_raw.get("base_url")
            or "https://paddleocr.aistudio-app.com"
        ).rstrip("/"),
    )

    models_raw = raw.get("models") if isinstance(raw.get("models"), dict) else {}
    models = ModelConfig(
        analysis=str(models_raw.get("analysis") or "pro"),
        translation=str(models_raw.get("translation") or "Gemini Helium (Low)"),
        translation_fallback=str(models_raw.get("translation_fallback") or "flash"),
    )

    tr_raw = raw.get("translation") if isinstance(raw.get("translation"), dict) else {}
    translation = TranslationConfig(
        target_batch_chars=max(2000, int(tr_raw.get("target_batch_chars", 14000))),
        max_batch_chars=max(4000, int(tr_raw.get("max_batch_chars", 20000))),
        concurrency=max(1, int(tr_raw.get("concurrency", 4))),
        force_merge_min_len=max(10, int(tr_raw.get("force_merge_min_len", 60))),
        long_book_char_threshold=max(20000, int(tr_raw.get("long_book_char_threshold", 120000))),
        map_chunk_chars=max(15000, int(tr_raw.get("map_chunk_chars", 80000))),
        max_glossary_terms=max(10, int(tr_raw.get("max_glossary_terms", 250))),
    )

    return AppConfig(
        home_dir=hdir,
        workdir=workdir,
        fonts_dir=fonts_dir,
        python_executable=py_exe,
        ocr=ocr,
        models=models,
        translation=translation,
    )


def ensure_default_config(home_dir: Path | None = None) -> tuple[Path, Path]:
    """Initialize external config directory without overwriting user configs or secrets."""
    hdir = (home_dir or get_home_dir()).resolve()
    hdir.mkdir(parents=True, exist_ok=True)
    (hdir / "workspace").mkdir(parents=True, exist_ok=True)
    (hdir / "fonts").mkdir(parents=True, exist_ok=True)

    cfg_path = hdir / "config.yaml"
    if not cfg_path.exists():
        default_cfg = AppConfig(home_dir=hdir, workdir=hdir / "workspace")
        cfg_path.write_text(
            "# PDF Academic Translator v2.0 外部配置文件\n"
            "# 插件源码目录保持只读，所有缓存、字体与运行配置均外置存放。\n"
            + yaml.safe_dump(default_cfg.to_dict(), allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )

    secrets_example = hdir / "secrets.yaml.example"
    if not secrets_example.exists():
        secrets_example.write_text(
            "# 复制本文件为 secrets.yaml 并填入你的百度 AI Studio 访问令牌\n"
            "# 获取地址: https://aistudio.baidu.com/account/accessToken\n"
            "# 支持配置多个令牌自动轮转；切勿提交到任何代码仓库。\n"
            "paddle_ocr_tokens:\n"
            "  - \"PASTE_YOUR_AISTUDIO_ACCESS_TOKEN_HERE\"\n",
            encoding="utf-8",
        )

    return cfg_path, hdir / "secrets.yaml"


def _split_token_str(raw: str) -> list[str]:
    return [tok.strip() for tok in re.split(r"[\r\n,;]+", raw or "") if tok.strip()]


def load_paddle_tokens(
    cli_tokens: Iterable[str] | None = None,
    home_dir: Path | None = None,
) -> list[str]:
    """Resolve PaddleOCR access tokens from CLI, secrets.yaml, or environment."""
    candidates: list[str] = []
    if cli_tokens:
        for item in cli_tokens:
            candidates.extend(_split_token_str(item))

    hdir = (home_dir or get_home_dir()).resolve()
    secrets_data = _read_yaml_dict(hdir / "secrets.yaml")
    tok_list = secrets_data.get("paddle_ocr_tokens")
    if isinstance(tok_list, list):
        for item in tok_list:
            if isinstance(item, str) and item.strip():
                candidates.append(item.strip())
    elif isinstance(tok_list, str):
        candidates.extend(_split_token_str(tok_list))

    single_tok = secrets_data.get("paddle_ocr_token")
    if isinstance(single_tok, str) and single_tok.strip():
        candidates.append(single_tok.strip())

    candidates.extend(_split_token_str(os.environ.get("PADDLE_OCR_TOKENS", "")))
    candidates.extend(_split_token_str(os.environ.get("PADDLE_TOKEN", "")))

    deduped: list[str] = []
    seen: set[str] = set()
    for tok in candidates:
        if tok and tok not in seen and "PASTE_YOUR_" not in tok:
            seen.add(tok)
            deduped.append(tok)
    return deduped


def save_paddle_tokens(tokens: Iterable[str], home_dir: Path | None = None) -> Path:
    """Persist PaddleOCR tokens into local secrets.yaml (never inside plugin directory)."""
    hdir = (home_dir or get_home_dir()).resolve()
    hdir.mkdir(parents=True, exist_ok=True)
    cleaned: list[str] = []
    seen: set[str] = set()
    for t in tokens:
        for part in _split_token_str(t):
            if part not in seen:
                seen.add(part)
                cleaned.append(part)
    secrets_path = hdir / "secrets.yaml"
    secrets_path.write_text(
        yaml.safe_dump({"paddle_ocr_tokens": cleaned}, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return secrets_path


def has_required_fonts(directory: Path) -> bool:
    if not directory.is_dir():
        return False
    for fname in FONT_FILENAMES:
        stem = Path(fname).stem
        if not ((directory / f"{stem}.otf").is_file() or (directory / f"{stem}.ttf").is_file()):
            return False
    return True


def resolve_fonts_dir(
    explicit: str | Path | None = None,
    cfg: AppConfig | None = None,
) -> Path | None:
    """Locate a directory containing both SourceHanSerifSC Regular and Heavy OTF files."""
    cfg = cfg or load_config()
    candidates: list[Path] = []

    if explicit:
        candidates.append(Path(explicit).expanduser())
    for env_key in ("PDF_TRANSLATOR_FONTS_DIR", "PDFTRANSLATOR_FONTS_DIR"):
        val = os.environ.get(env_key, "").strip()
        if val:
            candidates.append(Path(val).expanduser())
    if cfg.fonts_dir:
        candidates.append(Path(cfg.fonts_dir).expanduser())

    candidates.extend([
        cfg.home_dir / "fonts",
        PLUGIN_ROOT / "fonts",
        Path.home() / "Fonts",
        Path.home() / ".local" / "share" / "fonts",
        Path.home() / "Library" / "Fonts",
    ])
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        candidates.append(Path(local_app_data) / "Microsoft" / "Windows" / "Fonts")

    seen: set[str] = set()
    for cand in candidates:
        try:
            resolved = cand.resolve()
        except OSError:
            continue
        key = str(resolved).lower()
        if key in seen:
            continue
        seen.add(key)
        if has_required_fonts(resolved):
            return resolved
        # Check one level down in common font roots (e.g. ~/Fonts/SourceHanSerifSC)
        if resolved.is_dir():
            try:
                for child in resolved.iterdir():
                    if child.is_dir() and has_required_fonts(child):
                        return child
            except OSError:
                pass
    return None


def resolve_python(cfg: AppConfig | None = None) -> str:
    """Resolve a reliable Python interpreter, preferring the plugin's own .venv."""
    cfg = cfg or load_config()
    candidates = [
        os.environ.get("PDF_TRANSLATOR_PYTHON", "").strip(),
        cfg.python_executable,
        str(PLUGIN_ROOT / ".venv" / "Scripts" / "python.exe"),
        str(PLUGIN_ROOT / ".venv" / "bin" / "python"),
        sys.executable,
    ]
    for cand in candidates:
        if not cand:
            continue
        if "windowsapps" in cand.lower():
            continue
        if Path(cand).is_file():
            return str(Path(cand).resolve())
    return sys.executable


def book_stem(path: str | Path) -> str:
    """Extract clean book stem from PDF or OCR JSON/JSONL paths."""
    name = os.path.basename(str(path))
    # Strip known OCR JSON/JSONL export suffixes first
    name = _OCR_JSON_SUFFIX_RE.sub("", name)
    while name.lower().endswith(".pdf"):
        name = name[:-4]
    for ch in '<>:"/\\|?*':
        name = name.replace(ch, "_")
    return re.sub(r"\s+", " ", name).strip().rstrip(". ") or "document"


def sanitize_secrets(text: str, secrets: Iterable[str]) -> str:
    """Mask secret tokens in logs or error messages."""
    out = str(text)
    for secret in secrets:
        if secret and len(secret) >= 6:
            out = out.replace(secret, "[REDACTED]")
    return out
