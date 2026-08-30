# 生成分析输入脚本
# 输入：清理后的总 JSON
# 输出：章节标题候选清单与正文全文（每页开头带页码标记，只含标题与正文）

import argparse
import json
import os

TITLE_LABELS = {'doc_title', 'paragraph_title'}
TEXT_LABELS = {'text'}


def page_marker(page):
    # 分析输入统一用 PDF 物理页码（1 起）作标记，使章节 start_page
    # 与后续生成EPUB.py 的物理页码换算直接对应，不依赖印刷页码
    return str(page['page_index'] + 1)


def select_pages(pages, page_range):
    if not page_range:
        return pages
    try:
        start, end = page_range.split('-')
        start = int(start)
        end = int(end)
    except Exception:
        raise SystemExit('--pages 格式应为 起始页-结束页，例如 55-64（1 起）')
    if start < 1 or end > len(pages) or start > end:
        raise SystemExit('页数范围超出全书范围')
    return pages[start - 1:end]


def main():
    parser = argparse.ArgumentParser(description='生成分析阶段输入（标题候选与正文全文）')
    parser.add_argument('--input', required=True, help='清理后的总 JSON')
    parser.add_argument('--outdir', required=True, help='输出目录')
    parser.add_argument('--pages', help='页数范围，如 55-64；不填则使用全书')
    args = parser.parse_args()

    with open(args.input, encoding='utf-8-sig') as f:
        data = json.load(f)
    pages = select_pages(data['pages'], args.pages)
    os.makedirs(args.outdir, exist_ok=True)
    base = data.get('source', 'book')

    candidate_lines = []
    full_lines = []
    for page in pages:
        marker = page_marker(page)
        full_lines.append('')
        full_lines.append(f'⟦{marker}⟧')
        full_lines.append('')
        for blk in page['blocks']:
            label = blk['label']
            text = blk['text']
            if label in TITLE_LABELS:
                candidate_lines.append(f'⟦{marker}⟧ {text}')
                full_lines.append(f'## {text}')
            elif label in TEXT_LABELS:
                full_lines.append(text)
            full_lines.append('')

    range_suffix = args.pages.replace('-', '_') if args.pages else 'all'
    cand_path = os.path.join(args.outdir, f'{base}_标题候选_{range_suffix}.txt')
    text_path = os.path.join(args.outdir, f'{base}_分析正文_{range_suffix}.txt')
    with open(cand_path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(candidate_lines))
    with open(text_path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(full_lines))

    print('标题候选：', cand_path, '条数：', len(candidate_lines))
    print('分析正文：', text_path, '字符数：', sum(len(x) for x in full_lines))


if __name__ == '__main__':
    main()
