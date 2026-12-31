"""Same-page academic PDF typesetting engine (modularized & enhanced from v1 排版PDF.py).

Features:
- Unified canvas (mode height + max width, or explicit --canvas WxH pt)
- Auto 85th-percentile benchmark font size selection + 1.5pt step-down + compact rescue
- Source Han Serif SC subset TTF embedding (regular + heavy)
- Chinese line-start/line-end prohibition rules, hanging punctuation, unbroken dashes/ellipses
- Fullwidth alnum -> halfwidth, unified superscript normalization & raised 65%-size rendering
- Continuation-paragraph detection (no indent / no spacing on cross-page continuations)
"""

from __future__ import annotations

import math
import os
import re
from collections import Counter
from pathlib import Path
from typing import Any, Callable

import pymupdf

from ..pipeline.assembler import HEAD_FORBIDDEN, TAIL_FORBIDDEN, shift_crosspage_punct
from ..pipeline.crosspage import parse_page_range, select_pages_in_range
from ..state import block_key, load_json
from .fonts import convert_fonts

BODY_SIZE = 10.5
BODY_MAX = 16.0
SIZE_STEP = 0.5
STEP_SIZE = 1.5
MARGIN_RATIO = 0.10
FOOTER_GAP = 18.0
PAGE_NUM_SIZE = 9.0
LINE_SCALE = 1.5
NOTE_LINE_SCALE = 1.2
PARA_SPACING = 0.2
MIN_BODY_SIZE = 9.0
DENSE_BLOCK_THRESHOLD = 25
COMPACT_LINE_SCALE = 1.15
RESCUE_LINE_SCALE = 1.0
RESCUE_SIZES = [8.0, 7.0, 6.0, 5.5, 5.0]
DENSE_MIN_SIZE = 8.0
NOTE_PAD = 12.0
FILL_RATIO = 1.0
TAIL_FRACTION = 0.15
SUP_SCALE = 0.65
SUP_RAISE = 0.35
REF_SIZE = 8.0
MIN_FILL_RATIO = 0.75

REF_LABELS = {"reference_content", "references"}
MISC_LABELS = {"abstract", "toc", "table_of_contents", "contents", "content"}
CAPTION_LABELS = {
    "figure_caption",
    "image_caption",
    "figure_title",
    "table_caption",
    "table_title",
    "chart_caption",
    "chart_title",
}
LINE_LABELS = {"content", "toc", "table_of_contents", "contents", "reference_content", "references"}

FULLWIDTH_ALNUM = {}
for _i in range(10):
    FULLWIDTH_ALNUM[0xFF10 + _i] = chr(0x30 + _i)
for _i in range(26):
    FULLWIDTH_ALNUM[0xFF21 + _i] = chr(0x41 + _i)
    FULLWIDTH_ALNUM[0xFF41 + _i] = chr(0x61 + _i)
HALFWIDTH_TABLE = str.maketrans(FULLWIDTH_ALNUM)

SUPERSCRIPT_DIGITS = {
    "\u2070": "0",
    "\u00B9": "1",
    "\u00B2": "2",
    "\u00B3": "3",
    "\u2074": "4",
    "\u2075": "5",
    "\u2076": "6",
    "\u2077": "7",
    "\u2078": "8",
    "\u2079": "9",
}

SUP_RE = re.compile(r"\$?\^\{([^}]*)\}\$?")

_FONT_CACHE: dict[tuple[str, int], pymupdf.Font] = {}


def get_cached_font(fontfile: str) -> pymupdf.Font:
    mtime_ns = os.stat(fontfile).st_mtime_ns
    cache_key = (fontfile, mtime_ns)
    font = _FONT_CACHE.get(cache_key)
    if font is None:
        font = pymupdf.Font(fontfile=fontfile)
        _FONT_CACHE[cache_key] = font
    return font


def to_halfwidth_alnum(text: str) -> str:
    return (text or "").translate(HALFWIDTH_TABLE)


def normalize_unicode_superscripts(text: str) -> str:
    out: list[str] = []
    buf: list[str] = []
    for ch in text:
        digit = SUPERSCRIPT_DIGITS.get(ch)
        if digit is None:
            if buf:
                out.append("^{" + "".join(buf) + "}")
                buf = []
            out.append(ch)
        else:
            buf.append(digit)
    if buf:
        out.append("^{" + "".join(buf) + "}")
    return "".join(out)


def clean_superscript_dollar_wrappers(text: str) -> str:
    text = re.sub(r"\$\s*(\^\{[^}]*\})\s*\$", r"\1", text)
    text = re.sub(r"\$\s*(?=\^\{[^}]*\})", "", text)
    text = re.sub(r"(\^\{[^}]*\})\s*\$(?=\s|$)", r"\1", text)
    return text


def normalize_marker_content_brackets(text: str) -> str:
    return re.sub(r"\^\{[\[（(]?([0-9]{1,4})[\]）)]?\}", r"^{\1}", text)


def convert_bracketed_annotation_numbers(text: str) -> str:
    text = normalize_marker_content_brackets(text)
    text = re.sub("\u3014([0-9]{1,4})\u3015", r"^{\1}", text)
    text = re.sub(r"\[([0-9]{1,4})\]", r"^{\1}", text)
    return text


def normalize_bare_caret_markers(text: str) -> str:
    return re.sub(r"(?<![\\\^])\^([0-9]{1,4})", r"^{\1}", text)


def normalize_block_text_for_render(text: str, *, convert_brackets: bool = True) -> str:
    value = to_halfwidth_alnum(text or "")
    value = normalize_unicode_superscripts(value)
    value = normalize_bare_caret_markers(value)
    value = clean_superscript_dollar_wrappers(value)
    if convert_brackets:
        value = convert_bracketed_annotation_numbers(value)
    return value


def style_for(label: str, body_size: float) -> dict[str, Any]:
    small = body_size - STEP_SIZE
    subtitle = body_size + 2 * STEP_SIZE
    title = body_size + 4 * STEP_SIZE
    if label == "doc_title":
        return {"size": title, "heavy": True, "indent": False, "before": 1.0, "after": 0.5}
    if label == "paragraph_title":
        return {"size": subtitle, "heavy": True, "indent": False, "before": 1.0, "after": 0.5}
    if label == "footnote":
        return {"size": small, "heavy": False, "indent": False, "before": 0.0, "after": 0.0}
    if label in REF_LABELS:
        return {"size": REF_SIZE, "heavy": False, "indent": True, "before": PARA_SPACING / 2, "after": PARA_SPACING / 2}
    if label in MISC_LABELS or label in CAPTION_LABELS:
        return {"size": small, "heavy": False, "indent": True, "before": PARA_SPACING / 2, "after": PARA_SPACING / 2}
    return {"size": body_size, "heavy": False, "indent": True, "before": PARA_SPACING / 2, "after": PARA_SPACING / 2}


def contains_cjk(text: str) -> bool:
    return any(ord(ch) >= 0x2E80 for ch in text)


def split_paragraph_text(text: str, label: str) -> list[str]:
    text = (text or "").replace("\r", "")
    parts = [line.strip() for line in text.split("\n") if line.strip()]
    return parts or [""]


def wrap_plain(text: str, font: pymupdf.Font, fontsize: float, width: float) -> list[str]:
    text = text.replace("——", "\uE000").replace("……", "\uE001")
    units: list[tuple[str, str]] = []
    for ch in text:
        if ch == "\uE000":
            units.append(("w", "——"))
        elif ch == "\uE001":
            units.append(("w", "……"))
        else:
            units.append(("c", ch))

    def u_width(u: tuple[str, str]) -> float:
        return font.text_length(u[1], fontsize)

    lines: list[str] = []
    line: list[tuple[str, str]] = []
    line_w = 0.0
    last_space = -1
    hang_max = 2.0 * fontsize + 0.5
    eps = 0.5

    def flush() -> None:
        nonlocal line, line_w, last_space
        if line:
            lines.append("".join(u[1] for u in line))
        line = []
        line_w = 0.0
        last_space = -1

    def begin(seq: list[tuple[str, str]]) -> None:
        nonlocal line, line_w, last_space
        line = []
        for t in seq:
            if t[1] == " " and not line:
                continue
            line.append(t)
        line_w = sum(u_width(t) for t in line)
        last_space = max((i for i, t in enumerate(line) if t[1] == " "), default=-1)

    i = 0
    while i < len(units):
        u = units[i]
        w = u_width(u)
        if not line:
            if u[1] == " ":
                i += 1
                continue
            line.append(u)
            line_w = w
            last_space = 0 if u[1] == " " else -1
            i += 1
            continue
        if line_w + w <= width + eps:
            line.append(u)
            line_w += w
            if u[1] == " ":
                last_space = len(line) - 1
            i += 1
            continue

        if last_space >= 0:
            head = line[:last_space]
            tail = line[last_space + 1:]
            head_w = sum(u_width(t) for t in head)
            safe_break = u[0] == "w" or (len(u[1]) == 1 and ord(u[1]) >= 0x2E80)
            bare_marker = (
                re.fullmatch(
                    r"[0-9]{1,4}[.、)）]?",
                    re.sub(r"[\s\u3000]", "", "".join(t[1] for t in head)),
                )
                is not None
            )
            if not ((safe_break or bare_marker) and head_w < width - 2.0 * fontsize):
                line = []
                line_w = 0.0
                if head:
                    lines.append("".join(t[1] for t in head))
                begin(tail)
                continue

        txt = u[1]
        if txt in TAIL_FORBIDDEN:
            flush()
            continue

        if txt in HEAD_FORBIDDEN or u[0] == "w":
            if line_w + w <= width + hang_max:
                line.append(u)
                line_w += w
                i += 1
                continue
            if txt in HEAD_FORBIDDEN and u[0] == "c":
                moved: list[tuple[str, str]] = []
                while line and line_w + w > width + hang_max:
                    last = line[-1]
                    lw = u_width(last)
                    line.pop()
                    line_w -= lw
                    moved.insert(0, last)
                if line:
                    line.append(u)
                    line_w += w
                    flush()
                    begin(moved)
                    i += 1
                    continue
            flush()
            continue

        flush()
        continue
    flush()
    return lines


def draw_justified_line(
    writer: pymupdf.TextWriter,
    x: float,
    y: float,
    line: str,
    size: float,
    font: pymupdf.Font,
    wrap_width: float,
) -> None:
    line_width = font.text_length(line, size)
    extra = wrap_width - line_width
    if extra <= 0.5:
        writer.append((x, y), line, font=font, fontsize=size)
        return
    if " " in line and len(line.split()) > 1:
        words = line.split(" ")
        gap = extra / (len(words) - 1)
        if gap > size * 0.5 and contains_cjk(line):
            gap = extra / (len(line) - 1)
            for i, ch in enumerate(line):
                writer.append((x, y), ch, font=font, fontsize=size)
                x += font.text_length(ch, size)
                if i < len(line) - 1:
                    x += gap
            return
        for i, word in enumerate(words):
            if word:
                writer.append((x, y), word, font=font, fontsize=size)
                x += font.text_length(word, size)
            if i < len(words) - 1:
                x += gap
        return
    if len(line) > 1 and contains_cjk(line):
        gap = extra / (len(line) - 1)
        for i, ch in enumerate(line):
            writer.append((x, y), ch, font=font, fontsize=size)
            x += font.text_length(ch, size)
            if i < len(line) - 1:
                x += gap
        return
    writer.append((x, y), line, font=font, fontsize=size)


def natural_unit_width(line: list[tuple[str, str]], size: float, font: pymupdf.Font) -> float:
    sup_size = size * SUP_SCALE
    total = 0.0
    buf: list[str] = []
    for u in line:
        if u[0] == "t":
            buf.append(u[1])
        else:
            if buf:
                total += font.text_length("".join(buf), size)
                buf = []
            total += font.text_length(u[1], sup_size)
    if buf:
        total += font.text_length("".join(buf), size)
    return total


def draw_natural_unit_line(
    writer: pymupdf.TextWriter,
    x: float,
    y: float,
    line: list[tuple[str, str]],
    size: float,
    font: pymupdf.Font,
) -> None:
    sup_size = size * SUP_SCALE
    sup_raise = size * SUP_RAISE
    buf: list[str] = []
    for u in line:
        if u[0] == "t":
            buf.append(u[1])
            continue
        if buf:
            s = "".join(buf)
            writer.append((x, y), s, font=font, fontsize=size)
            x += font.text_length(s, size)
            buf = []
        writer.append((x, y - sup_raise), u[1], font=font, fontsize=sup_size)
        x += font.text_length(u[1], sup_size)
    if buf:
        s = "".join(buf)
        writer.append((x, y), s, font=font, fontsize=size)


def draw_justified_unit_line(
    writer: pymupdf.TextWriter,
    x: float,
    y: float,
    line: list[tuple[str, str]],
    size: float,
    font: pymupdf.Font,
    wrap_width: float,
) -> None:
    sup_size = size * SUP_SCALE
    sup_raise = size * SUP_RAISE
    extra = wrap_width - natural_unit_width(line, size, font)
    if extra <= 0.5:
        draw_natural_unit_line(writer, x, y, line, size, font)
        return

    def emit_char(ch: str) -> None:
        nonlocal x
        writer.append((x, y), ch, font=font, fontsize=size)
        x += font.text_length(ch, size)

    def emit_sup(content: str) -> None:
        nonlocal x
        writer.append((x, y - sup_raise), content, font=font, fontsize=sup_size)
        x += font.text_length(content, sup_size)

    plain_text = "".join(u[1] for u in line if u[0] == "t")
    if " " in plain_text and len(plain_text.split()) > 1:
        words: list[tuple[list[str], list[str]]] = []
        cur_chars: list[str] = []
        cur_sups: list[str] = []
        for u in line:
            if u[0] == "s":
                cur_sups.append(u[1])
            elif u[1] == " ":
                if cur_chars or cur_sups:
                    words.append((cur_chars, cur_sups))
                    cur_chars = []
                    cur_sups = []
            else:
                cur_chars.append(u[1])
        if cur_chars or cur_sups:
            words.append((cur_chars, cur_sups))
        if len(words) > 1:
            gap = extra / (len(words) - 1)
            if not (gap > size * 0.5 and contains_cjk(plain_text)):
                for wi, (chars, sups) in enumerate(words):
                    for ch in chars:
                        emit_char(ch)
                    for content in sups:
                        emit_sup(content)
                    if wi < len(words) - 1:
                        x += gap
                return

    runs: list[tuple[str, str]] = []
    buf: list[str] = []
    for u in line:
        if u[0] == "t":
            buf.append(u[1])
        else:
            if buf:
                runs.append(("t", "".join(buf)))
                buf = []
            runs.append(("s", u[1]))
    if buf:
        runs.append(("t", "".join(buf)))
    slots = sum(max(len(text) - 1, 0) for kind, text in runs if kind == "t")
    if slots <= 0:
        draw_natural_unit_line(writer, x, y, line, size, font)
        return
    gap = extra / slots
    for kind, text in runs:
        if kind == "s":
            emit_sup(text)
            continue
        for i, ch in enumerate(text):
            emit_char(ch)
            if i < len(text) - 1:
                x += gap


def wrap_text(text: str, font: pymupdf.Font, fontsize: float, width: float) -> list[Any]:
    placeholder = {"\uE000": "——", "\uE001": "……"}
    if not SUP_RE.search(text):
        return wrap_plain(text, font, fontsize, width)

    text = text.replace("——", "\uE000").replace("……", "\uE001")
    units: list[tuple[str, str]] = []
    pos = 0
    for m in SUP_RE.finditer(text):
        for ch in text[pos:m.start()]:
            units.append(("t", ch))
        units.append(("s", m.group(1)))
        pos = m.end()
    for ch in text[pos:]:
        units.append(("t", ch))

    def u_w(u: tuple[str, str]) -> float:
        if u[0] == "s":
            return font.text_length(u[1], fontsize * SUP_SCALE)
        ch = u[1]
        if ch in placeholder:
            return font.text_length(placeholder[ch], fontsize)
        return font.text_length(ch, fontsize)

    def w_of(seq: list[tuple[str, str]]) -> float:
        return sum(u_w(u) for u in seq)

    lines: list[list[tuple[str, str]]] = []
    cur: list[tuple[str, str]] = []
    cur_w = 0.0
    last_space = -1
    for u in units:
        w = u_w(u)
        if cur and cur_w + w > width:
            if last_space > 0:
                head = cur[:last_space]
                safe_break = u[0] == "t" and (
                    len(u[1]) == 1 and (ord(u[1]) >= 0x2E80 or u[1] in placeholder)
                )
                bare_marker = (
                    re.fullmatch(
                        r"[0-9]{1,4}[.、)）]?",
                        re.sub(r"[\s\u3000]", "", "".join(uu[1] for uu in head if uu[0] == "t")),
                    )
                    is not None
                )
                space_break = not ((safe_break or bare_marker) and w_of(head) < width - 2.0 * fontsize)
            else:
                space_break = False

            if space_break:
                lines.append(cur[:last_space])
                cur = cur[last_space + 1:]
                cur_w = w_of(cur)
                last_space = -1
                if u[0] == "t" and u[1] == " ":
                    continue
            else:
                nxt_prefix: list[tuple[str, str]] = []
                if cur and cur[-1][0] == "t" and cur[-1][1] in TAIL_FORBIDDEN:
                    nxt_prefix = [cur[-1]]
                    cur = cur[:-1]
                if cur and u[0] == "s":
                    if not nxt_prefix:
                        nxt_prefix = [cur[-1]]
                        cur = cur[:-1]
                if cur and u[0] == "t" and u[1] in HEAD_FORBIDDEN:
                    cur.append(u)
                    u = None  # type: ignore[assignment]
                lines.append(cur)
                cur = nxt_prefix
                cur_w = w_of(cur)
                last_space = -1
                if u is None:
                    continue
        if u[0] == "t" and u[1] == " ":
            last_space = len(cur)
        cur.append(u)
        cur_w += w
    if cur:
        lines.append(cur)
    return [
        [("t", u[1].replace("\uE000", "——").replace("\uE001", "……")) if u[0] == "t" else u for u in line]
        for line in lines
    ]


def build_page_items(
    page: dict[str, Any],
    blocks: dict[str, str],
    continuation_keys: set[str],
    body_size: float,
    continues_to_next: set[str] | frozenset[str] = frozenset(),
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    main: list[dict[str, Any]] = []
    notes: list[dict[str, Any]] = []
    dense = len(page.get("blocks") or []) >= DENSE_BLOCK_THRESHOLD

    display: list[list[Any]] = []
    pending: list[Any] | None = None
    for blk in page.get("blocks") or []:
        key = block_key(page["page_index"], blk["id"])
        label = blk["label"]
        raw_value = blocks.get(key)
        raw_text = "" if raw_value is None else str(raw_value).strip()
        if raw_value is None:
            raw_text = "【缺译文】"
        if not raw_text:
            if pending is not None:
                display.append(pending)
                pending = None
            continue
        if label in ("text", "vertical_text"):
            lead = raw_text.lstrip()[:1]
            if pending is not None and lead and lead[0] in HEAD_FORBIDDEN:
                pending[1] += raw_text
                continue
            if pending is not None:
                display.append(pending)
                pending = None
            pending = [blk, raw_text]
        else:
            if pending is not None:
                display.append(pending)
                pending = None
            display.append([blk, raw_text])
    if pending is not None:
        display.append(pending)

    for blk, raw_text in display:
        key = block_key(page["page_index"], blk["id"])
        label = blk["label"]
        style = style_for(label, body_size)
        compact = dense
        if (dense and label in ("text", "vertical_text")) or label in LINE_LABELS:
            style = dict(style, indent=False, before=0.0, after=0.0)
            compact = True
        paragraphs = split_paragraph_text(raw_text, label)
        para_count = len(paragraphs)
        for para_idx, para_text in enumerate(paragraphs):
            item = {
                "key": key,
                "label": label,
                "text": para_text,
                "style": style,
                "continuation": key in continuation_keys and label in ("text", "vertical_text") and para_idx == 0,
                "para_last": para_idx == para_count - 1,
                "block_continues": key in continues_to_next and para_idx == para_count - 1,
                "compact": compact,
            }
            if label == "footnote":
                notes.append(item)
            else:
                main.append(item)
    return main, notes


def text_bottom_limit(page_h: float, size: float) -> float:
    return page_h - FOOTER_GAP - PAGE_NUM_SIZE - size * 0.25


def measure_main(
    page_items: list[dict[str, Any]],
    fonts: dict[str, str],
    top: float,
    width: float,
    page_h: float,
    scale: float,
    body_size: float,
) -> tuple[list[dict[str, Any]], float, bool]:
    entries: list[dict[str, Any]] = []
    y = top
    line_unit = body_size * LINE_SCALE * scale
    truncated = False
    for item in page_items:
        st = item["style"]
        size = st["size"] * scale
        fontfile = fonts["SourceHanSerifSC-Heavy"] if st["heavy"] else fonts["SourceHanSerifSC-Regular"]
        fontname = "shsheavy" if st["heavy"] else "shstext"
        before = 0.0 if item["continuation"] else st["before"] * line_unit
        after = 0.0 if item["continuation"] else st["after"] * line_unit
        y += before
        text = item["text"]
        if st["indent"] and not item["continuation"]:
            text = "\u3000\u3000" + text
        font = get_cached_font(fontfile)
        lines = wrap_text(text, font, size, width)
        if item.get("rescue_compact"):
            step = size * RESCUE_LINE_SCALE
        else:
            step = size * (COMPACT_LINE_SCALE if item.get("compact") else LINE_SCALE)
        baselines = []
        for line in lines:
            y += step
            if y > text_bottom_limit(page_h, size):
                truncated = True
                break
            baselines.append((y, line))
        y += after
        entries.append({
            "item": item,
            "size": size,
            "fontfile": fontfile,
            "fontname": fontname,
            "lines": baselines,
            "truncated": truncated,
        })
        if truncated:
            break
    return entries, y, truncated


def measure_notes(
    notes: list[dict[str, Any]],
    fonts: dict[str, str],
    width: float,
    page_h: float,
    y_main: float,
    scale: float,
    body_size: float,
) -> tuple[list[dict[str, Any]], bool]:
    if not notes:
        return [], False
    note_size = (body_size - STEP_SIZE) * scale
    step = note_size * NOTE_LINE_SCALE
    font = get_cached_font(fonts["SourceHanSerifSC-Regular"])
    note_lines = []
    total = 0.0
    for item in notes:
        lines = wrap_text(item["text"], font, note_size, width)
        note_lines.append(lines)
        total += len(lines) * step
    gap = 0.5 * body_size * LINE_SCALE * scale
    notes_top = page_h - FOOTER_GAP - NOTE_PAD - total
    if notes_top < y_main + gap:
        notes_top = y_main + gap
    entries = []
    y = notes_top
    truncated = False
    for item, lines in zip(notes, note_lines):
        baselines = []
        for line in lines:
            y += step
            if y > text_bottom_limit(page_h, note_size):
                truncated = True
                break
            baselines.append((y, line))
        entries.append({
            "item": item,
            "size": note_size,
            "fontfile": fonts["SourceHanSerifSC-Regular"],
            "fontname": "shsnote",
            "lines": baselines,
        })
        if truncated:
            break
    return entries, truncated


def page_text_height(
    page: dict[str, Any],
    blocks: dict[str, str],
    continuation_keys: set[str],
    fonts: dict[str, str],
    top: float,
    width: float,
    page_h: float,
    body_size: float,
) -> tuple[float, bool]:
    main_items, notes = build_page_items(page, blocks, continuation_keys, body_size)
    main_items = [it for it in main_items if it["label"] not in REF_LABELS]
    _, y_main, main_trunc = measure_main(main_items, fonts, top, width, page_h, 1.0, body_size)
    _, note_trunc = measure_notes(notes, fonts, width, page_h, y_main, 1.0, body_size)
    return y_main - top, main_trunc or note_trunc


def choose_body_size(
    pages: list[dict[str, Any]],
    blocks: dict[str, str],
    continuation_keys: set[str],
    fonts: dict[str, str],
    top: float,
    bottom: float,
    width: float,
    page_h: float,
) -> tuple[float, int, float]:
    heights = []
    for i, page in enumerate(pages):
        h, _ = page_text_height(page, blocks, continuation_keys, fonts, top, width, page_h, BODY_SIZE)
        heights.append((h, i))
    heights.sort(reverse=True)
    rank = max(1, math.ceil(len(heights) * TAIL_FRACTION))
    base_h, base_idx = heights[rank - 1]
    avail = (page_h - top - bottom) * FILL_RATIO
    chosen = BODY_SIZE
    size = BODY_MAX
    while size >= BODY_SIZE - 1e-9:
        main_items, notes = build_page_items(pages[base_idx], blocks, continuation_keys, size)
        main_items = [it for it in main_items if it["label"] not in REF_LABELS]
        _, y_main, main_trunc = measure_main(main_items, fonts, top, width, page_h, 1.0, size)
        _, note_trunc = measure_notes(notes, fonts, width, page_h, y_main, 1.0, size)
        if not main_trunc and not note_trunc and (y_main - top) <= avail:
            chosen = size
            break
        size -= SIZE_STEP
    return chosen, pages[base_idx]["page_index"] + 1, round(base_h, 1)


def draw_entries(writer: pymupdf.TextWriter, left: float, wrap_width: float, entries: list[dict[str, Any]]) -> None:
    for e in entries:
        font = get_cached_font(e["fontfile"])
        total_lines = len(e["lines"])
        for line_idx, (y, line) in enumerate(e["lines"]):
            if isinstance(line, str):
                line_width = font.text_length(line, e["size"])
                can_fill = line_width < wrap_width - 0.5
                last_line = line_idx == total_lines - 1
                full_enough = line_width >= wrap_width * MIN_FILL_RATIO
                if can_fill and not last_line and full_enough:
                    has_gaps = (" " in line and len(line.split()) > 1) or (len(line) > 1 and contains_cjk(line))
                    if has_gaps:
                        draw_justified_line(writer, left, y, line, e["size"], font, wrap_width)
                    else:
                        writer.append((left, y), line, font=font, fontsize=e["size"])
                else:
                    writer.append((left, y), line, font=font, fontsize=e["size"])
                continue
            natural = natural_unit_width(line, e["size"], font)
            can_fill = natural < wrap_width - 0.5
            last_line = line_idx == total_lines - 1
            if can_fill and not last_line and natural >= wrap_width * MIN_FILL_RATIO:
                draw_justified_unit_line(writer, left, y, line, e["size"], font, wrap_width)
            else:
                draw_natural_unit_line(writer, left, y, line, e["size"], font)


def typeset_pdf(
    *,
    cleaned_path: str | Path,
    typeset_input_path: str | Path,
    output_path: str | Path,
    fonts_dir: str | Path,
    subset_dir: str | Path,
    page_range_str: str | None = None,
    canvas: str | None = None,
    log_fn: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    """Typeset cleaned pages + translated/original blocks into a same-page Chinese PDF."""
    cleaned = load_json(cleaned_path)
    trans = load_json(typeset_input_path)
    if not cleaned or not trans:
        raise FileNotFoundError("缺少 cleaned.json 或 typeset_input.json")

    def _log(msg: str) -> None:
        if log_fn:
            log_fn(msg)

    blocks: dict[str, str] = dict(trans.get("blocks") or {})
    units: list[dict[str, Any]] = list(trans.get("units") or [])
    all_pages = cleaned.get("pages") or []

    shift_crosspage_punct(blocks, units)
    for key in list(blocks):
        blocks[key] = normalize_block_text_for_render(blocks[key])

    total_pages = len(all_pages)
    page_range = parse_page_range(page_range_str, total_pages) if page_range_str else None
    pages = select_pages_in_range(cleaned, page_range)
    if not pages:
        raise ValueError("所选页码范围内没有任何页面。")

    continuation_keys: set[str] = set()
    justify_through_keys: set[str] = set()
    for unit in units:
        members = unit.get("members") or []
        if len(members) > 1:
            continuation_keys.update(members[1:])
            justify_through_keys.update(members[:-1])

    mode_height = Counter(p["size_pt"][1] for p in pages).most_common(1)[0][0]
    page_w = max(p["size_pt"][0] for p in pages if abs(p["size_pt"][1] - mode_height) < 0.01)
    page_h = mode_height
    if canvas:
        try:
            cw, ch = canvas.lower().split("x")
            page_w = float(cw)
            page_h = float(ch)
        except Exception as exc:
            raise ValueError("--canvas 格式应为 宽x高（pt），例如 499x709") from exc

    margin = int(page_w * MARGIN_RATIO + 0.5)
    left = right = top = bottom = margin
    width = page_w - left - right
    _log(f"统一画布：{page_w}x{page_h}pt，四周边距：{margin}pt")

    chars: set[str] = set()
    for val in blocks.values():
        chars.update(val or "")
    fonts = convert_fonts(fonts_dir, subset_dir, chars)

    body_size, base_page, base_h = choose_body_size(
        pages, blocks, continuation_keys, fonts, top, bottom, width, page_h
    )
    _log(f"全书正文字号：{body_size}pt（85% 分位基准页第 {base_page} 页，文本高度 {base_h}pt）")

    doc = pymupdf.open()
    missing = 0
    truncated_pages: list[int] = []
    rescue_pages: list[int] = []

    try:
        for page in pages:
            dense = len(page.get("blocks") or []) >= DENSE_BLOCK_THRESHOLD
            pdf_page = doc.new_page(width=page_w, height=page_h)
            writer = pymupdf.TextWriter(pdf_page.rect)
            main_items, notes = build_page_items(
                page, blocks, continuation_keys, body_size, continues_to_next=justify_through_keys
            )
            missing += sum(1 for it in main_items + notes if it["text"] == "【缺译文】")

            page_no = page["page_index"] + 1
            printed = page.get("printed_page")
            page_num_text = printed or (str(page_no) if (page.get("blocks") or printed) else "")

            floor_size = DENSE_MIN_SIZE if dense else MIN_BODY_SIZE
            scales = [1.0]
            step_sz = body_size - STEP_SIZE
            while step_sz >= floor_size - 1e-9:
                scales.append(step_sz / body_size)
                step_sz -= STEP_SIZE
            if abs(scales[-1] - floor_size / body_size) > 1e-9:
                scales.append(floor_size / body_size)

            laid = False
            main_entries: list[dict[str, Any]] = []
            note_entries: list[dict[str, Any]] = []
            for s in scales:
                main_entries, y_main, main_trunc = measure_main(main_items, fonts, top, width, page_h, s, body_size)
                note_entries, note_trunc = measure_notes(notes, fonts, width, page_h, y_main, s, body_size)
                if not main_trunc and not note_trunc:
                    laid = True
                    draw_entries(writer, left, width, main_entries)
                    draw_entries(writer, left, width, note_entries)
                    break

            if not laid:
                rescue_items = []
                for it in main_items:
                    st = dict(it["style"])
                    st.update({"indent": False, "before": 0.0, "after": 0.0})
                    rescue_items.append(dict(it, style=st, compact=True, rescue_compact=True))
                for rescue_size in RESCUE_SIZES:
                    rescue_scale = rescue_size / body_size
                    main_entries, y_main, main_trunc = measure_main(
                        rescue_items, fonts, top, width, page_h, rescue_scale, body_size
                    )
                    note_entries, note_trunc = measure_notes(
                        notes, fonts, width, page_h, y_main, rescue_scale, body_size
                    )
                    if not main_trunc and not note_trunc:
                        laid = True
                        rescue_pages.append(page_no)
                        _log(f"第 {page_no} 页采用紧凑救援排布（字号 {rescue_size}pt）")
                        draw_entries(writer, left, width, main_entries)
                        draw_entries(writer, left, width, note_entries)
                        break

            if not laid:
                truncated_pages.append(page_no)
                _log(f"警告：第 {page_no} 页降至下限仍超出页面，已截断")
                draw_entries(writer, left, width, main_entries)
                draw_entries(writer, left, width, note_entries)

            if page_num_text:
                font = get_cached_font(fonts["SourceHanSerifSC-Regular"])
                nw = font.text_length(page_num_text, PAGE_NUM_SIZE)
                writer.append(
                    ((page_w - nw) / 2, page_h - FOOTER_GAP),
                    page_num_text,
                    font=font,
                    fontsize=PAGE_NUM_SIZE,
                )

            writer.write_text(pdf_page)

        out = Path(output_path).expanduser().resolve()
        out.parent.mkdir(parents=True, exist_ok=True)
        doc.save(str(out), garbage=1, deflate=True)
    finally:
        doc.close()

    size_bytes = out.stat().st_size
    _log(f"排版完成：{out}，共 {len(pages)} 页，缺译文 {missing} 块，截断页 {truncated_pages}")
    return {
        "output_path": str(out),
        "page_count": len(pages),
        "body_size_pt": body_size,
        "canvas_pt": [page_w, page_h],
        "missing_blocks": missing,
        "rescue_pages": rescue_pages,
        "truncated_pages": truncated_pages,
        "size_bytes": size_bytes,
    }
