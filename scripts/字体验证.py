# 字体转换验证脚本
# 用译文字符集把思源宋体 OTF 转为精简 TTF，生成一页测试 PDF 与预览图，
# 供人工目检字形是否正常（OTF 子集化嵌入会乱码，TTF 转换后应正常）。

import argparse
import os

import pymupdf

from 转换TTF import convert_fonts


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--fontdir', default=None,
                        help='完整 OTF 所在目录（默认取环境变量 PDFTRANSLATOR_FONTS_DIR）')
    parser.add_argument('--text', required=True, help='译文文本文件（UTF-8），用于收集字符')
    args = parser.parse_args()

    OUT_DIR = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'output', 'pdf'))
    os.makedirs(OUT_DIR, exist_ok=True)
    tmp_dir = os.path.join(OUT_DIR, '字体子集', '字体验证')

    with open(args.text, encoding='utf-8') as f:
        chars = set(f.read())
    font_dir = args.fontdir or os.environ.get('PDFTRANSLATOR_FONTS_DIR')
    if not font_dir:
        raise SystemExit('未指定字体目录：请用 --fontdir 指定，或设置环境变量 PDFTRANSLATOR_FONTS_DIR')
    fonts = convert_fonts(font_dir, tmp_dir, chars)
    regular = fonts['SourceHanSerifSC-Regular']
    heavy = fonts['SourceHanSerifSC-Heavy']

    text_title = '第一章 现代性与宗教空间的创造'
    text_body = '十九世纪的国家试图重塑宗教，其方式是建立新的礼拜机构。'

    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_textbox(
        pymupdf.Rect(72, 72, 523, 120),
        text_title,
        fontsize=16,
        fontname='sourcehan-heavy',
        fontfile=heavy,
    )
    page.insert_textbox(
        pymupdf.Rect(72, 140, 523, 800),
        text_body * 60,
        fontsize=10.5,
        fontname='sourcehan-regular',
        fontfile=regular,
        lineheight=1.5,
    )
    out = os.path.join(OUT_DIR, '字体验证.pdf')
    pix = doc[0].get_pixmap(dpi=150)
    preview = os.path.join(OUT_DIR, '字体验证_预览.png')
    pix.save(preview)
    doc.save(out, garbage=4, deflate=True)
    doc.close()

    print('regular ttf size:', os.path.getsize(regular))
    print('heavy ttf size:', os.path.getsize(heavy))
    print('output pdf size:', os.path.getsize(out))
    print('preview png:', preview)


if __name__ == '__main__':
    main()
