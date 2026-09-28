# -*- coding: utf-8 -*-
"""范围外原样回填：将排版结果（前 N 页译文）与原 PDF 第 N+1 页起的原页拼成一个 PDF。

用于「只处理指定页码范围」的场景：范围内排版为中文，范围外保持原书页面不变，
最终 PDF 页数与页码与原书完全一致。
用法：python 拼接原页.py --typeset 排版PDF --original 原PDF --until N --output 最终PDF
"""

import argparse
import os

import pymupdf


def main():
    parser = argparse.ArgumentParser(description='拼接排版页与原书剩余原页')
    parser.add_argument('--typeset', required=True, help='排版结果 PDF（前 N 页）')
    parser.add_argument('--original', required=True, help='原 PDF')
    parser.add_argument('--until', type=int, required=True, help='已排版（已翻译）的最后页，PDF 页码，1 起，含')
    parser.add_argument('--output', required=True, help='最终 PDF 输出路径')
    args = parser.parse_args()

    typeset = pymupdf.open(args.typeset)
    original = pymupdf.open(args.original)
    if typeset.page_count != args.until:
        print(f'警告：排版结果 {typeset.page_count} 页，与 --until {args.until} 不一致，按排版结果页序拼接')
    if args.until > original.page_count:
        raise SystemExit(f'--until {args.until} 超出原 PDF 页数 {original.page_count}')

    out = pymupdf.open()
    out.insert_pdf(typeset)
    kept = 0
    if original.page_count > args.until:
        out.insert_pdf(original, from_page=args.until, to_page=original.page_count - 1)
        kept = original.page_count - args.until

    meta = original.metadata or {}
    out.set_metadata({
        'title': meta.get('title') or os.path.splitext(os.path.basename(args.original))[0],
        'author': meta.get('author') or '',
        'producer': 'pdf-academic-translator',
    })
    os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
    out.save(args.output, garbage=1, deflate=True)
    total = out.page_count
    orig_total = original.page_count
    out.close()
    typeset.close()
    original.close()

    print(f'拼接完成：译文排版页 {args.until} 页 + 原书原页 {kept} 页 = 共 {total} 页（原书 {orig_total} 页）')
    print('输出：', args.output)
    if total != orig_total:
        raise SystemExit(f'页数不一致：产出 {total} 页，原书 {orig_total} 页')


if __name__ == '__main__':
    main()
