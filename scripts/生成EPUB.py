# 生成 EPUB 脚本
# 输入：清理后的总 JSON、翻译结果、可选的章节结构文件与元数据
# 输出：按章组织的 EPUB（流式排版，无脚注，无空白页）

import argparse
import html
import json
import os
import re
import uuid

from ebooklib import epub

WORKSPACE = os.environ.get('PDFTRANSLATOR_WORKSPACE') or os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
EPUB_DIR = os.path.join(WORKSPACE, 'output', 'epub')
SUP_RE = re.compile(r'\$?\^\{([^}]*)\}\$?')


def load_json(path):
    with open(path, encoding='utf-8-sig') as f:
        return json.load(f)


def block_key(page_index, block_id):
    return f"p{page_index + 1:03d}_b{block_id}"


def collect_items(pages, blocks):
    items = []
    for page in pages:
        if not page['blocks']:
            continue
        for blk in page['blocks']:
            if blk['label'] == 'footnote':
                continue
            key = block_key(page['page_index'], blk['id'])
            text = blocks.get(key) or '【缺译文】'
            items.append({
                'page_index': page['page_index'],
                'label': blk['label'],
                'key': key,
                'text': text,
            })
    return items


def build_chapters_with_file(items, pages, chapters_path):
    data = load_json(chapters_path)
    chs = data.get('chapters', [])
    valid = []
    for i, ch in enumerate(chs):
        sp = str(ch.get('start_page'))
        # start_page 以 PDF 文件页码（1 起）为准，直接换算 page_index；
        # 转换失败时才回退到印刷页码匹配。
        try:
            idx = int(sp) - 1
        except Exception:
            idx = next((pg['page_index'] for pg in pages if str(pg.get('printed_page')) == sp), None)
        if idx is not None:
            # 保留原始章节序号，个别章节无法映射时跳过而不影响后续章节的标题对应
            valid.append((i, idx, ch.get('title', '')))
    if not valid:
        raise SystemExit('章节文件中的起始页码无法对应到任何页面')

    chapters = []
    for k, (orig_i, start, fallback_title) in enumerate(valid):
        end = valid[k + 1][1] if k + 1 < len(valid) else float('inf')
        ch = chs[orig_i]
        seg = [it for it in items if start <= it['page_index'] < end]
        title = ch.get('title_zh') or fallback_title
        if seg and seg[0]['label'] in ('doc_title', 'paragraph_title'):
            seg.pop(0)  # 标题块已由 title_zh 用作章节标题，避免正文重复
        chapters.append({'title': title, 'body': seg})
    return chapters


def build_chapters_fallback(items):
    chapters = []
    current = None
    for it in items:
        if it['label'] in ('doc_title', 'paragraph_title'):
            current = {'title': it['text'], 'body': []}
            chapters.append(current)
        elif current is not None:
            current['body'].append(it)
    if not chapters:
        chapters = [{'title': '正文', 'body': items}]
    return chapters


def render_chapter(ch):
    parts = [f'<h1>{html.escape(ch["title"])}</h1>']
    for it in ch['body']:
        # 注释引用标记转为 HTML 上标，与排版 PDF 的上标渲染保持一致
        text = SUP_RE.sub(r'<sup>\1</sup>', html.escape(it['text']))
        if it['label'] == 'paragraph_title':
            parts.append(f'<h2>{text}</h2>')
        else:
            parts.append(f'<p>{text}</p>')
    return '<html><head><title></title></head><body>' + ''.join(parts) + '</body></html>'


def main():
    parser = argparse.ArgumentParser(description='生成按章组织的 EPUB')
    parser.add_argument('--cleaned', required=True, help='清理后的总 JSON')
    parser.add_argument('--translations', required=True, help='翻译汇总 JSON（含 blocks 字段）')
    parser.add_argument('--range', help='页码范围，如 85-94（PDF 文件页码，1 起）；不填则全部页面')
    parser.add_argument('--chapters', help='分析阶段章节结构 JSON（可选）')
    parser.add_argument('--title', help='书名')
    parser.add_argument('--author', help='作者')
    parser.add_argument('--language', default='zh-CN', help='语言')
    parser.add_argument('--publisher', help='出版社')
    parser.add_argument('--date', help='出版日期')
    parser.add_argument('--description', help='简介')
    parser.add_argument('--output', help='输出路径')
    args = parser.parse_args()

    cleaned = load_json(args.cleaned)
    trans = load_json(args.translations)
    blocks = trans.get('blocks', {})
    pages = cleaned['pages']
    source = cleaned.get('source', 'book')
    os.makedirs(EPUB_DIR, exist_ok=True)

    if args.range:
        try:
            rstart, rend = args.range.split('-')
            rstart = int(rstart)
            rend = int(rend)
        except Exception:
            raise SystemExit('--range 格式应为 起始页-结束页，例如 85-94（1 起）')
        if rstart < 1 or rend > len(pages) or rstart > rend:
            raise SystemExit('页数范围超出全书范围')
        pages = pages[rstart - 1:rend]

    items = collect_items(pages, blocks)
    chapters = build_chapters_with_file(items, pages, args.chapters) if args.chapters else build_chapters_fallback(items)
    print('章节数：', len(chapters))

    book = epub.EpubBook()
    book.set_identifier(str(uuid.uuid4()))
    book.set_title(args.title or source)
    book.set_language(args.language)
    if args.author:
        book.add_author(args.author)
    if args.publisher:
        book.add_metadata('DC', 'publisher', args.publisher)
    if args.date:
        book.add_metadata('DC', 'date', args.date)
    if args.description:
        book.add_metadata('DC', 'description', args.description)

    css = (
        'body { font-family: serif; line-height: 1.5; text-align: justify; } '
        'h1 { font-size: 1.4em; } h2 { font-size: 1.2em; } '
        'p { text-indent: 2em; margin: 0.4em 0; }'
    )
    style = epub.EpubItem(uid='style', file_name='style.css', media_type='text/css', content=css.encode('utf-8'))
    book.add_item(style)

    chapter_items = []
    for i, ch in enumerate(chapters):
        item = epub.EpubHtml(title=ch['title'], file_name=f'chap_{i + 1:03d}.xhtml', lang=args.language)
        item.content = render_chapter(ch)
        item.add_item(style)
        book.add_item(item)
        chapter_items.append(item)

    book.toc = chapter_items
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ['nav'] + chapter_items

    out = args.output or os.path.join(EPUB_DIR, f'{source}_translated.epub')
    epub.write_epub(out, book)
    print('EPUB 已生成：', out, '大小：', os.path.getsize(out))


if __name__ == '__main__':
    main()
