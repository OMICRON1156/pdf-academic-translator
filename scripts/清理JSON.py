# 清理 JSON 脚本
# 输入：网页版 PaddleOCR 下载的原始 JSON
# 输出：精简中间格式 JSON 与清理统计报告
#
# 精简规则：
# - 只保留页码、正文、标题、脚注四类内容；
# - 页码（number）转为页面条目里的 printed_page，不保留为块；
# - 丢弃模型配置、远程图片链接、markdown 副本、版面检测重复信息、
#   置信度、多边形坐标、group_id 等冗余字段；
# - 去掉块内容里的 Markdown 前缀（#、####）；
# - 空白页保留为独立页面条目，页序与页码映射不变。

import argparse
import json
import os
import re

KEEP_LABELS = {
    'text',
    'paragraph_title',
    'doc_title',
    'footnote',
    'abstract',
    'reference_content',
    'references',
    # 目录
    'toc',
    'table_of_contents',
    'contents',
    'content',
    # 图标题
    'figure_caption',
    'image_caption',
    'figure_title',
    # 表格标题
    'table_caption',
    'table_title',
    # 图表标题
    'chart_caption',
    'chart_title',
    # 竖排正文（本地转为横排简体时保留）
    'vertical_text',
}
PAGE_NUMBER_LABELS = {'number'}
DEFAULT_PAGE_SIZE = [595.0, 842.0]


def normalize_page_number(raw):
    s = (raw or '').strip()
    if not s:
        return None
    if re.fullmatch(r'[0-9]+', s):
        return str(int(s))
    m = re.fullmatch(r'[ivxlcdm]+', s, re.IGNORECASE)
    if m:
        return m.group(0).lower()
    return None


def clean_text(text, converter=None):
    s = (text or '').strip()
    s = re.sub(r'^#{1,6}\s*', '', s)
    if converter is not None:
        s = converter.convert(s)
    return s.strip()


def parse_page_size(text):
    try:
        w, h = text.lower().split('x')
        return [round(float(w), 2), round(float(h), 2)]
    except Exception:
        raise SystemExit('页面尺寸格式应为 宽x高，例如 595x842')


def read_pdf_sizes(pdf_path):
    try:
        import pymupdf
    except ImportError:
        raise SystemExit('未安装 pymupdf，无法读取 PDF 页面尺寸')
    doc = pymupdf.open(pdf_path)
    sizes = []
    for page in doc:
        r = page.rect
        sizes.append([round(r.width, 2), round(r.height, 2)])
    doc.close()
    return sizes


def clean_page(page, page_index, page_size, converter=None):
    blocks = []
    printed = None
    consumed = 0
    dropped = {}
    for blk in page.get('prunedResult', {}).get('parsing_res_list', []):
        label = blk.get('block_label', '') or ''
        text = clean_text(blk.get('block_content', ''), converter)
        if label in PAGE_NUMBER_LABELS:
            if printed is None:
                printed = normalize_page_number(text)
            consumed += 1
            continue
        if label not in KEEP_LABELS:
            dropped[label] = dropped.get(label, 0) + 1
            continue
        if not text:
            dropped['empty'] = dropped.get('empty', 0) + 1
            continue
        # 个别块可能没有 block_id（实测页码/页眉/页脚类），保留块缺失时本地生成
        # 页内唯一编号，避免多个块共用一个 key 导致译文互相覆盖
        blocks.append({
            'id': blk.get('block_id') if blk.get('block_id') is not None else f'auto_{len(blocks)}',
            'label': label,
            'order': blk.get('block_order'),
            'bbox': blk.get('block_bbox'),
            'text': text,
        })
    blocks.sort(key=lambda b: (b['order'] is None, b['order'] if b['order'] is not None else 0))
    return {
        'page_index': page_index,
        'printed_page': printed,
        'size_pt': page_size,
        'blocks': blocks,
    }, consumed, dropped


def main():
    parser = argparse.ArgumentParser(description='清理网页版 PaddleOCR 下载的 JSON')
    parser.add_argument('--input', required=True, help='原始 JSON 路径')
    parser.add_argument('--output', help='清理后 JSON 输出路径（默认与输入同目录）')
    parser.add_argument('--pdf', help='原 PDF 路径（可选，用于读取页面尺寸）')
    parser.add_argument('--pagesize', default='595x842', help='无 PDF 时使用的页面尺寸，宽x高')
    parser.add_argument('--source', help='书名（默认取输入文件名）')
    parser.add_argument('--simplify', action='store_true', help='OCR 繁体文本本地转简体后再保留')
    args = parser.parse_args()

    with open(args.input, encoding='utf-8-sig') as f:
        data = json.load(f)
    if not isinstance(data, list):
        raise SystemExit('原始 JSON 顶层应为数组（一页一项）')

    pdf_sizes = read_pdf_sizes(args.pdf) if args.pdf else None
    if pdf_sizes is not None and len(pdf_sizes) != len(data):
        print(f'警告：PDF 页数 {len(pdf_sizes)} 与 JSON 页数 {len(data)} 不一致')

    fallback_size = parse_page_size(args.pagesize)
    source = args.source or os.path.splitext(os.path.basename(args.input))[0]
    out_path = args.output or os.path.join(os.path.dirname(os.path.abspath(args.input)), source + '_cleaned.json')

    converter = None
    if args.simplify:
        try:
            from opencc import OpenCC
        except ImportError:
            raise SystemExit('未安装 opencc-python-reimplemented，无法执行繁转简')
        converter = OpenCC('t2s')

    pages = []
    kept_total = {}
    dropped_total = {}
    consumed_total = 0
    blank_pages = []
    unnumbered_pages = []
    for idx, page in enumerate(data):
        # 页数不一致时按警告继续：JSON 页数超出 PDF 的部分回退默认尺寸，不越界崩溃
        size = pdf_sizes[idx] if pdf_sizes and idx < len(pdf_sizes) else fallback_size
        cleaned, consumed, dropped = clean_page(page, idx, size, converter)
        pages.append(cleaned)
        consumed_total += consumed
        for label, count in dropped.items():
            dropped_total[label] = dropped_total.get(label, 0) + count
        for blk in cleaned['blocks']:
            kept_total[blk['label']] = kept_total.get(blk['label'], 0) + 1
        if not cleaned['blocks']:
            blank_pages.append(idx + 1)
        if cleaned['printed_page'] is None:
            unnumbered_pages.append(idx + 1)

    result = {
        'source': source,
        'page_count': len(pages),
        'pages': pages,
    }
    with open(out_path, 'w', encoding='utf-8') as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    report_lines = [
        f'书名：{source}',
        f'总页数：{len(pages)}',
        f'保留块数：{kept_total}',
        f'页码块数（转页码字段）：{consumed_total}',
        f'丢弃块数：{dropped_total}',
        f'空白页（无保留内容）：{blank_pages}',
        f'无有效页码的页：{unnumbered_pages}',
    ]
    report = '\n'.join(report_lines)
    print(report)
    report_path = os.path.splitext(out_path)[0] + '_清理报告.txt'
    with open(report_path, 'w', encoding='utf-8') as f:
        f.write(report + '\n')
    print('清理结果：', out_path)
    print('清理报告：', report_path)


if __name__ == '__main__':
    main()
