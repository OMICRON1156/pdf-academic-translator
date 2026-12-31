"""Book workspace management, atomic JSON persistence, and structured logging."""

from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from .config import book_stem, sanitize_secrets


def block_key(page_index: int, block_id: Any) -> str:
    """Canonical block identifier: 1-based zero-padded page + block_id."""
    return f"p{page_index + 1:03d}_b{block_id}"


def now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def load_json(path: str | Path, default: Any = None) -> Any:
    p = Path(path)
    if not p.is_file():
        return default
    with p.open("r", encoding="utf-8-sig") as fh:
        return json.load(fh)


def atomic_write_text(path: str | Path, text: str) -> Path:
    """Write UTF-8 text atomically with Windows/OneDrive file-lock retry."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + f".{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    last_err: OSError | None = None
    for attempt in range(1, 9):
        try:
            os.replace(tmp, target)
            return target
        except OSError as exc:
            last_err = exc
            if attempt < 8:
                time.sleep(0.25 * attempt)
    raise OSError(f"Failed to replace {target}: {last_err}")


def atomic_write_json(path: str | Path, data: Any, *, indent: int = 2) -> Path:
    payload = json.dumps(data, ensure_ascii=False, indent=indent)
    return atomic_write_text(path, payload)


def append_log(log_path: str | Path, message: str, secrets: Iterable[str] = ()) -> str:
    line = f"{now_iso()} {sanitize_secrets(message, secrets)}"
    p = Path(log_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")
    return line


def compute_book_id(source_path: str | Path) -> str:
    """Deterministic book workspace ID combining clean stem and path/size fingerprint."""
    p = Path(source_path).expanduser()
    stem = book_stem(p)
    short_stem = stem[:64].rstrip(". ")
    try:
        resolved = p.resolve()
        stat = resolved.stat()
        raw = f"{str(resolved).lower()}|{stat.st_size}"
    except OSError:
        raw = str(p).lower()
    fp8 = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
    return f"{short_stem}_{fp8}"


@dataclass
class BookWorkspace:
    root: Path
    book_id: str
    stem: str

    @property
    def raw_ocr_dir(self) -> Path:
        return self.root / "raw_ocr"

    @property
    def cleaned_dir(self) -> Path:
        return self.root / "cleaned"

    @property
    def analysis_dir(self) -> Path:
        return self.root / "analysis"

    @property
    def batches_dir(self) -> Path:
        return self.root / "batches"

    @property
    def translation_dir(self) -> Path:
        return self.root / "translation"

    @property
    def typeset_dir(self) -> Path:
        return self.root / "typeset"

    @property
    def font_subset_dir(self) -> Path:
        return self.typeset_dir / "font_subset"

    @property
    def logs_dir(self) -> Path:
        return self.root / "logs"

    @property
    def state_path(self) -> Path:
        return self.root / "state.json"

    @property
    def cleaned_json(self) -> Path:
        return self.cleaned_dir / "cleaned.json"

    @property
    def chapters_json(self) -> Path:
        return self.analysis_dir / "chapters.json"

    @property
    def glossary_json(self) -> Path:
        return self.analysis_dir / "glossary.json"

    @property
    def boundaries_json(self) -> Path:
        return self.analysis_dir / "boundaries.json"

    @property
    def merged_units_json(self) -> Path:
        return self.analysis_dir / "merged_units.json"

    @property
    def batches_manifest(self) -> Path:
        return self.batches_dir / "manifest.json"

    @property
    def translation_summary_json(self) -> Path:
        return self.translation_dir / "summary.json"

    @property
    def manual_review_json(self) -> Path:
        return self.translation_dir / "manual_review.json"

    @property
    def typeset_input_json(self) -> Path:
        return self.typeset_dir / "typeset_input.json"

    def ensure_dirs(self) -> None:
        for d in (
            self.raw_ocr_dir,
            self.cleaned_dir,
            self.analysis_dir,
            self.batches_dir,
            self.translation_dir,
            self.typeset_dir,
            self.font_subset_dir,
            self.logs_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)

    def load_state(self) -> dict[str, Any]:
        return load_json(self.state_path, default={}) or {}

    def update_state(self, **fields: Any) -> dict[str, Any]:
        self.ensure_dirs()
        state = self.load_state()
        state.setdefault("book_id", self.book_id)
        state.setdefault("stem", self.stem)
        state.update(fields)
        state["updated_at"] = now_iso()
        atomic_write_json(self.state_path, state)
        return state

    def log(self, category: str, message: str, secrets: Iterable[str] = ()) -> str:
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        return append_log(self.logs_dir / f"{category}.log", message, secrets=secrets)


def resolve_book_workspace(
    *,
    workdir: Path,
    source_path: str | Path | None = None,
    book_id: str | None = None,
    book_dir: str | Path | None = None,
) -> BookWorkspace:
    """Resolve or create a book's external workspace directory."""
    if book_dir:
        root = Path(book_dir).expanduser().resolve()
        st = load_json(root / "state.json", default={}) or {}
        bid = st.get("book_id") or root.name
        stem = st.get("stem") or (book_stem(source_path) if source_path else root.name.rsplit("_", 1)[0])
        return BookWorkspace(root=root, book_id=bid, stem=stem)

    if book_id:
        root = (workdir / book_id).resolve()
        st = load_json(root / "state.json", default={}) or {}
        stem = st.get("stem") or (book_stem(source_path) if source_path else book_id.rsplit("_", 1)[0])
        return BookWorkspace(root=root, book_id=book_id, stem=stem)

    if not source_path:
        raise ValueError("必须提供 --pdf / --input / --book-dir / --book-id 之一以定位工作区。")

    bid = compute_book_id(source_path)
    stem = book_stem(source_path)
    root = (workdir / bid).resolve()
    return BookWorkspace(root=root, book_id=bid, stem=stem)


def default_output_dir(source_pdf: str | Path | None, fallback_workspace: BookWorkspace) -> Path:
    """Final deliverables go next to the source PDF by default."""
    if source_pdf:
        p = Path(source_pdf).expanduser()
        if p.parent.is_dir():
            return p.parent.resolve()
    out = fallback_workspace.root / "deliverables"
    out.mkdir(parents=True, exist_ok=True)
    return out
