# 转换 TTF 脚本
# 思源宋体官方只有 OTF（CFF 轮廓）。PyMuPDF 直接嵌入 OTF 时，
# 子集化后字形渲染会乱码，因此排版前先用 cu2qu 把 CFF 轮廓转为
# TrueType 二次曲线（glyf），生成只含译文所需字符的精简 TTF 供嵌入。
#
# 用法：python 转换TTF.py --src D:\PDFTranslatorEnv\fonts --out D:\PDFTranslatorEnv\fonts --text 译文.txt
# 说明：输出 Regular/Heavy 两个精简 TTF；排版脚本会以相同函数按需转换。

import argparse
import os
import time

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont
from cu2qu.pens import Cu2QuPen

NAMES = ['SourceHanSerifSC-Regular', 'SourceHanSerifSC-Heavy']
MAX_ERR = 1.0


def convert_fonts(src_dir, out_dir, chars):
    """按字符集把思源宋体 OTF 转为精简 TTF，返回 {名称: TTF 路径}。"""
    os.makedirs(out_dir, exist_ok=True)
    wanted = set(chars)
    wanted.update(' \u3000\u3001\u3002，。：；？！“”‘’（）·—…、')
    wanted.update('0123456789ivxlcdmIVXLCDM〔〕《》')
    result = {}
    for name in NAMES:
        src = os.path.join(src_dir, name + '.otf')
        dst = os.path.join(out_dir, name + '.ttf')
        if not os.path.exists(src):
            raise FileNotFoundError(src)
        build_ttf(src, dst, wanted)
        result[name] = dst
    return result


def build_ttf(src_otf, dst_ttf, wanted):
    """把 OTF 中 wanted 集合（unicode）对应的字形转换为 TTF 并保存。"""
    src = TTFont(src_otf)
    cmap = src.getBestCmap()
    glyph_names = set()
    for uni in wanted:
        if ord(uni) in cmap:
            glyph_names.add(cmap[ord(uni)])
    glyph_names.add('.notdef')

    glyph_order = ['.notdef']
    seen = {'.notdef'}
    for gname in src.getGlyphOrder():
        if gname in glyph_names and gname not in seen:
            glyph_order.append(gname)
            seen.add(gname)

    cff = src['CFF '].cff
    top = cff[cff.fontNames[0]]
    charstrings = top.CharStrings
    glyphs = {}
    for gname in glyph_order:
        pen = TTGlyphPen(None)
        qpen = Cu2QuPen(pen, MAX_ERR, reverse_direction=True)
        charstrings[gname].draw(qpen)
        glyphs[gname] = pen.glyph()

    hmtx = {}
    for gname in glyph_order:
        adv, lsb = src['hmtx'].metrics[gname]
        hmtx[gname] = (adv, lsb)

    head = src['head']
    hhea = src['hhea']
    vhea = src.get('vhea')
    vmtx = src.get('vmtx')
    os2 = src['OS/2']
    post = src['post']
    name = src['name']

    fb = FontBuilder(head.unitsPerEm)
    fb.setupGlyphOrder(glyph_order)
    char_map = {ord(uni): cmap[ord(uni)] for uni in wanted if ord(uni) in cmap}
    fb.setupCharacterMap(char_map)
    fb.setupGlyf(glyphs)
    fb.setupHorizontalMetrics(hmtx)
    fb.setupHorizontalHeader(ascent=hhea.ascent, descent=hhea.descent, lineGap=hhea.lineGap)
    if vhea is not None and vmtx is not None:
        v_metrics = {}
        for gname in glyph_order:
            adv, tsb = vmtx.metrics[gname]
            v_metrics[gname] = (adv, tsb)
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
        1: name.getDebugName(1) or '',
        2: name.getDebugName(2) or '',
        3: name.getDebugName(3) or '',
        4: name.getDebugName(4) or '',
        6: name.getDebugName(6) or '',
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
    fb.save(dst_ttf)
    src.close()


def main():
    parser = argparse.ArgumentParser(description='思源宋体 OTF 转精简 TTF')
    parser.add_argument('--src', required=True, help='完整 OTF 目录')
    parser.add_argument('--out', required=True, help='TTF 输出目录')
    parser.add_argument('--text', required=True, help='译文文本文件（UTF-8），用于收集字符')
    args = parser.parse_args()

    with open(args.text, encoding='utf-8') as f:
        chars = set(f.read())
    t0 = time.time()
    result = convert_fonts(args.src, args.out, chars)
    for name, dst in result.items():
        print('%s -> %s  %d 字节  %.1f 秒' % (
            name, dst, os.path.getsize(dst), time.time() - t0))


if __name__ == '__main__':
    main()
