"""Source Han Serif SC font management: auto-download, OTF-to-subset-TTF conversion, and hash caching."""

from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path
from typing import Iterable

import httpx
from cu2qu.pens import Cu2QuPen
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont

from ..config import FONT_FILENAMES
from ..state import atomic_write_json, load_json

FONT_NAMES = ("SourceHanSerifSC-Regular", "SourceHanSerifSC-Heavy")
MAX_ERR = 1.0

FONT_MIRROR_BASES = (
    "https://mirrors.tuna.tsinghua.edu.cn/adobe-fonts/source-han-serif/OTF/SimplifiedChinese",
    "https://mirrors.bfsu.edu.cn/adobe-fonts/source-han-serif/OTF/SimplifiedChinese",
    "https://raw.githubusercontent.com/adobe-fonts/source-han-serif/release/OTF/SimplifiedChinese",
)

BASE_REQUIRED_CHARS = (
    " \u3000\u3001\u3002，。：；？！“”‘’（）·—…、"
    "0123456789ivxlcdmIVXLCDM〔〕《》【】缺译文待人工复核"
)


def download_source_han_serif(target_dir: str | Path, *, timeout: float = 300.0) -> dict[str, str]:
    """Download Source Han Serif SC Regular and Heavy OTF files from mirrors."""
    dst_dir = Path(target_dir).expanduser().resolve()
    dst_dir.mkdir(parents=True, exist_ok=True)
    downloaded: dict[str, str] = {}

    for fname in FONT_FILENAMES:
        target = dst_dir / fname
        if target.is_file() and target.stat().st_size > 5_000_000:
            downloaded[fname] = str(target)
            continue

        last_err = ""
        ok = False
        for base in FONT_MIRROR_BASES:
            url = f"{base}/{fname}"
            tmp = target.with_suffix(".otf.part")
            try:
                with httpx.Client(timeout=httpx.Timeout(timeout), follow_redirects=True) as client:
                    with client.stream("GET", url) as resp:
                        resp.raise_for_status()
                        with tmp.open("wb") as fh:
                            for chunk in resp.iter_bytes(chunk_size=131072):
                                fh.write(chunk)
                if tmp.stat().st_size < 5_000_000:
                    tmp.unlink(missing_ok=True)
                    last_err = f"下载文件体积异常偏小 ({url})"
                    continue
                tmp.replace(target)
                downloaded[fname] = str(target)
                ok = True
                break
            except Exception as exc:
                tmp.unlink(missing_ok=True)
                last_err = f"{url}: {exc}"
        if not ok:
            raise RuntimeError(f"下载字体 {fname} 失败（已尝试全部镜像源）：{last_err}")

    return downloaded


def build_ttf(src_otf: str | Path, dst_ttf: str | Path, wanted: set[str]) -> None:
    """Convert subset of CFF OTF glyphs to TrueType quadratic curves (glyf) for clean PyMuPDF embedding."""
    src = TTFont(str(src_otf))
    try:
        cmap = src.getBestCmap()
        glyph_names = {".notdef"}
        for uni in wanted:
            code = ord(uni)
            if code in cmap:
                glyph_names.add(cmap[code])

        glyph_order = [".notdef"]
        seen = {".notdef"}
        for gname in src.getGlyphOrder():
            if gname in glyph_names and gname not in seen:
                glyph_order.append(gname)
                seen.add(gname)

        cff = src["CFF "].cff
        top = cff[cff.fontNames[0]]
        charstrings = top.CharStrings
        glyphs = {}
        for gname in glyph_order:
            pen = TTGlyphPen(None)
            qpen = Cu2QuPen(pen, MAX_ERR, reverse_direction=True)
            charstrings[gname].draw(qpen)
            glyphs[gname] = pen.glyph()

        hmtx = {gname: src["hmtx"].metrics[gname] for gname in glyph_order}
        head = src["head"]
        hhea = src["hhea"]
        vhea = src.get("vhea")
        vmtx = src.get("vmtx")
        os2 = src["OS/2"]
        post = src["post"]
        name = src["name"]

        fb = FontBuilder(head.unitsPerEm)
        fb.setupGlyphOrder(glyph_order)
        char_map = {ord(uni): cmap[ord(uni)] for uni in wanted if ord(uni) in cmap}
        fb.setupCharacterMap(char_map)
        fb.setupGlyf(glyphs)
        fb.setupHorizontalMetrics(hmtx)
        fb.setupHorizontalHeader(ascent=hhea.ascent, descent=hhea.descent, lineGap=hhea.lineGap)
        if vhea is not None and vmtx is not None:
            v_metrics = {gname: vmtx.metrics[gname] for gname in glyph_order}
            fb.setupVerticalMetrics(v_metrics)
            fb.setupVerticalHeader(ascent=vhea.ascent, descent=vhea.descent, lineGap=vhea.lineGap)
        fb.setupPost(
            formatType=3.0,
            italicAngle=post.italicAngle,
            underlinePosition=post.underlinePosition,
            underlineThickness=post.underlineThickness,
            isFixedPitch=post.isFixedPitch,
        )
        fb.setupOS2(
            sTypoAscender=os2.sTypoAscender,
            sTypoDescender=os2.sTypoDescender,
            sTypoLineGap=os2.sTypoLineGap,
            usWinAscent=os2.usWinAscent,
            usWinDescent=os2.usWinDescent,
            ulUnicodeRange1=os2.ulUnicodeRange1,
            ulUnicodeRange2=os2.ulUnicodeRange2,
            ulUnicodeRange3=os2.ulUnicodeRange3,
            ulUnicodeRange4=os2.ulUnicodeRange4,
            fsType=os2.fsType,
            achVendID=os2.achVendID,
            usWeightClass=os2.usWeightClass,
            usWidthClass=os2.usWidthClass,
            fsSelection=os2.fsSelection,
            usFirstCharIndex=os2.usFirstCharIndex,
            usLastCharIndex=os2.usLastCharIndex,
            xAvgCharWidth=os2.xAvgCharWidth,
            sCapHeight=os2.sCapHeight,
            sxHeight=os2.sxHeight,
            ySubscriptXSize=os2.ySubscriptXSize,
            ySubscriptYSize=os2.ySubscriptYSize,
            ySubscriptXOffset=os2.ySubscriptXOffset,
            ySubscriptYOffset=os2.ySubscriptYOffset,
            ySuperscriptXSize=os2.ySuperscriptXSize,
            ySuperscriptYSize=os2.ySuperscriptYSize,
            ySuperscriptXOffset=os2.ySuperscriptXOffset,
            ySuperscriptYOffset=os2.ySuperscriptYOffset,
            yStrikeoutSize=os2.yStrikeoutSize,
            yStrikeoutPosition=os2.yStrikeoutPosition,
            panose=os2.panose,
        )
        name_strings = {
            1: name.getDebugName(1) or "",
            2: name.getDebugName(2) or "",
            3: name.getDebugName(3) or "",
            4: name.getDebugName(4) or "",
            6: name.getDebugName(6) or "",
        }
        fb.setupNameTable(name_strings)
        fb.setupHead(
            fontRevision=head.fontRevision,
            unitsPerEm=head.unitsPerEm,
            created=head.created,
            styleFlags=head.macStyle,
            lowestRecPPEM=head.lowestRecPPEM,
            fontDirectionHint=head.fontDirectionHint,
            indexToLocFormat=0,
            glyphDataFormat=0,
        )
        fb.save(str(dst_ttf))
    finally:
        src.close()


def convert_fonts(src_dir: str | Path, out_dir: str | Path, chars: Iterable[str]) -> dict[str, str]:
    """Convert Source Han Serif SC OTFs (or reuse cached subset TTFs / direct TTFs) for `chars`."""
    src_path = Path(src_dir).expanduser().resolve()
    dst_path = Path(out_dir).expanduser().resolve()
    dst_path.mkdir(parents=True, exist_ok=True)

    wanted = set(chars)
    wanted.update(BASE_REQUIRED_CHARS)

    # Hash character set + source file metadata to skip redundant cu2qu conversions
    sig_parts = ["".join(sorted(wanted))]
    source_files: dict[str, Path] = {}
    for name in FONT_NAMES:
        otf = src_path / f"{name}.otf"
        ttf = src_path / f"{name}.ttf"
        if otf.is_file():
            st = otf.stat()
            sig_parts.append(f"{otf.name}:{st.st_size}:{st.st_mtime_ns}")
            source_files[name] = otf
        elif ttf.is_file():
            st = ttf.stat()
            sig_parts.append(f"{ttf.name}:{st.st_size}:{st.st_mtime_ns}")
            source_files[name] = ttf
        else:
            raise FileNotFoundError(f"字体目录 {src_path} 中缺少 {name}.otf")

    digest = hashlib.sha256("|".join(sig_parts).encode("utf-8")).hexdigest()
    manifest_path = dst_path / "subset_manifest.json"
    cached = load_json(manifest_path, default={}) or {}
    expected_out = {name: str(dst_path / f"{name}.ttf") for name in FONT_NAMES}
    if cached.get("digest") == digest and all(os.path.isfile(p) for p in expected_out.values()):
        return expected_out

    result: dict[str, str] = {}
    for name, src_file in source_files.items():
        dst_ttf = dst_path / f"{name}.ttf"
        if src_file.suffix.lower() == ".ttf":
            shutil.copy2(src_file, dst_ttf)
        else:
            build_ttf(src_file, dst_ttf, wanted)
        result[name] = str(dst_ttf)

    atomic_write_json(manifest_path, {"digest": digest, "char_count": len(wanted), "files": result})
    return result
