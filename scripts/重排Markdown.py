# 重排 Markdown 脚本（识别 Markdown 模式的输出端）
# 输入：清理JSON.py 产出的清理后总 JSON
# 输出：全书单个 Markdown 文件（英文原文不翻译）
# 规则：
# - doc_title → #（章），paragraph_title → ##（节），两级制；
# - 跨页/跨块段落合并：上一块无句末标点且下一块以小写字母/数字开头时合并，
#   上一块以连字符结尾时去连字符直接拼接；标题、脚注、参考文献等作为合并屏障；
# - footnote 块按章收集，章末以“注释列表”集中输出（保守策略：正文不插锚点）；
#   reference_content（章末注/参考文献体例）作为独立段落原位保留；
# - 图表标题输出为斜体；其余标签（目录、摘要等）作为普通段落；
# - 不输出页码锚点；不改动正文文字内容（仅规范化空白与断词）。

import argparse
import json
import re

# 硬句末标点：出现即认为段落在此结束（不计尾随引号/括号）
HARD_TERMINAL = set('.!?…。？！')
# 软句末标点：分号冒号后接小写开头时更可能是跨页续句
SOFT_TERMINAL = set(';:,；：,')
# 尾随包裹符：判断句末时跳过
CLOSERS = set('"\')]}»』」”’〉》')

FOOTNOTE_LABELS = {'footnote'}
BARRIER_LABELS = {'paragraph_title', 'doc_title', 'figure_title', 'image_title',
                  'figure_caption', 'image_caption', 'reference_content',
                  'references', 'abstract', 'toc', 'table_of_contents',
                  'contents', 'content'}
CAPTION_LABELS = {'figure_title', 'image_title', 'figure_caption', 'image_caption'}

LEADING_MD = re.compile(r'^([#>*+-]|(\d+\.)(\s|$))')


def last_significant_char(text):
    s = text.rstrip()
    while s and s[-1] in CLOSERS:
        s = s[:-1]
    return s[-1] if s else ''


def ends_sentence(text):
    return last_significant_char(text) in HARD_TERMINAL


def fix_linebreaks(text):
    """块内换行合并为空格；行尾连字符与下一行首拼合（英文断词）。"""
    text = text.replace('\u00ad', '')  # 软连字符直接去掉
    lines = [ln.strip() for ln in text.split('\n')]
    out = ''
    for ln in lines:
        if not ln:
            continue
        if not out:
            out = ln
        elif out.endswith('-') and re.match(r'^[a-z]', ln):
            out = out[:-1] + ln  # 去连字符拼词
        else:
            out += ' ' + ln
    return re.sub(r'\s{2,}', ' ', out).strip()


def escape_leading_md(text):
    m = LEADING_MD.match(text)
    if not m:
        return text
    head = m.group(1)
    if head.startswith('#') or head in ('>', '-', '*', '+'):
        return '\\' + text
    # 数字列表 "1. "
    return text[:text.find('.') + 1] + '\\' + text[text.find('.') + 1:]


def should_merge(prev_text, next_text):
    """两块正文之间是否合并为同一段落（保守规则，双条件同时满足才合并）。"""
    prev_text = prev_text.rstrip()
    next_text = next_text.lstrip()
    if not prev_text or not next_text:
        return False
    if prev_text.endswith('-') and re.match(r'^[a-z]', next_text):
        return True  # 去连字符拼词
    last = last_significant_char(prev_text)
    if last in HARD_TERMINAL:
        return False
    if last in SOFT_TERMINAL:
        pass  # 软标点不阻止合并，但仍要求下一块小写/数字开头
    return bool(re.match(r"""^[a-z0-9('"“‘(\[]""", next_text))


def main():
    parser = argparse.ArgumentParser(description='从清理后 JSON 重排生成全书 Markdown')
    parser.add_argument('--input', required=True, help='清理后总 JSON')
    parser.add_argument('--output', required=True, help='Markdown 输出路径')
    parser.add_argument('--title', help='书名（作为卷首一级标题；缺省则用 JSON 内 source）')
    parser.add_argument('--notes-heading', default='Notes', help='章末注释列表标题（默认 Notes）')
    parser.add_argument('--chapter-pattern', help='章首锚定正则（对规范化后的块文本做 fullmatch，区分大小写）；'
                        '命中块成为 # 章标题，供章标题被 OCR 降级为正文/节标题的书使用')
    parser.add_argument('--merge-next-title', action='store_true',
                        help='章首命中后，把紧随的同类章号短块与一个标题样块并入同一 # 行')
    parser.add_argument('--stop-after-pattern', help='终止锚定正则（fullmatch，区分大小写）；'
                        '命中块及其后全部丢弃（如书末索引），报告中给出丢弃块数')
    parser.add_argument('--insert-chapter', action='append', metavar='页码:标题',
                        help='在指定 PDF 页（1 起）首个块之前合成一个 # 章标题；可重复。'
                        '用于章题被 OCR 误判为页眉而丢失、但章首页码已知的书')
    parser.add_argument('--drop-pattern', help='丢弃块正则（fullmatch，区分大小写），'
                        '如章号装饰块；报告中给出丢弃块数')
    parser.add_argument('--stop-at-page', type=int,
                        help='自该 PDF 页（1 起，含）起丢弃全部块（如书末索引起始页已知但无锚块）')
    args = parser.parse_args()

    with open(args.input, encoding='utf-8-sig') as f:
        data = json.load(f)

    title = args.title or data.get('source') or ''
    lines = []
    if title:
        lines += [f'# {title}', '']

    # 展平为块流（带页码，供终止锚定报告定位）
    stream = []
    for page in data['pages']:
        for blk in page['blocks']:
            stream.append((page['page_index'], blk))

    chapter_re = re.compile(args.chapter_pattern) if args.chapter_pattern else None
    stop_re = re.compile(args.stop_after_pattern) if args.stop_after_pattern else None
    drop_re = re.compile(args.drop_pattern) if args.drop_pattern else None
    TINY_MAX = 4  # 章号短块（ONE、壹）的最大长度
    dropped_pattern = 0

    # 合成章标题：页码(1 起) → [标题]，在到达该页首个块前插入；页为空白页时顺延到下一个有块的页
    insert_map = {}
    for spec in (args.insert_chapter or []):
        page_str, sep, ins_title = spec.partition(':')
        if not sep or not page_str.strip().isdigit() or not ins_title.strip():
            raise SystemExit(f'--insert-chapter 格式应为 页码:标题，收到：{spec}')
        insert_map.setdefault(int(page_str.strip()), []).append(ins_title.strip())

    def emit_insertions(printed_page):
        nonlocal chapters, prev_text
        for pg in sorted(p for p in insert_map if p <= printed_page):
            for ins_title in insert_map.pop(pg):
                flush_notes()
                if lines and lines[-1] != '':
                    lines.append('')
                lines.append(f'# {ins_title}')
                lines.append('')
                chapters += 1
                prev_text = None

    chapters = 0          # 章数（doc_title + 章首锚定命中）
    paragraphs = 0        # 输出段落数
    notes_total = 0       # 集中的脚注总数
    merged_pairs = 0      # 合并次数
    dropped_tail = 0      # 终止锚定后丢弃的块数
    dropped_tail_page = None
    notes = []            # 当前章待输出的脚注
    prev_text = None      # 上一输出段落（用于合并判断）；None 表示不可合并

    def flush_notes():
        nonlocal notes, notes_total
        if notes:
            if lines and lines[-1] != '':
                lines.append('')
            lines.append(f'## {args.notes_heading}')
            lines.append('')
            for i, t in enumerate(notes, 1):
                lines.append(f'{i}. {t}')
            lines.append('')
            notes_total += len(notes)
            notes = []

    def emit_paragraph(text, escape=True):
        nonlocal prev_text, paragraphs, merged_pairs
        if escape:
            text = escape_leading_md(text)
        if prev_text is not None and should_merge(prev_text, text):
            if prev_text.endswith('-') and re.match(r'^[a-z]', text):
                lines[-1] = prev_text[:-1] + text  # 去连字符拼词
            else:
                lines[-1] = prev_text + ' ' + text
            merged_pairs += 1
        else:
            if lines and lines[-1] != '':
                lines.append('')
            lines.append(text)
            paragraphs += 1
        prev_text = lines[-1]

    i = 0
    while i < len(stream):
        page_index, blk = stream[i]
        i += 1
        label = blk['label']
        text = fix_linebreaks(blk['text'])
        if not text:
            continue
        norm = ' '.join(text.split())
        if insert_map:
            emit_insertions(page_index + 1)
        if args.stop_at_page and page_index + 1 >= args.stop_at_page:
            if not dropped_tail:
                flush_notes()
                dropped_tail_page = page_index + 1
            dropped_tail += 1
            continue
        if drop_re is not None and re.fullmatch(drop_re, norm):
            dropped_pattern += 1
            continue
        if stop_re is not None and re.fullmatch(stop_re, norm):
            # 终止锚定：命中块及其后全部丢弃（如书末索引）
            flush_notes()
            dropped_tail = len(stream) - i + 1
            dropped_tail_page = page_index + 1
            break
        if chapter_re is not None and re.fullmatch(chapter_re, norm):
            # 章首锚定：命中块升级为 # 章标题
            flush_notes()
            heading = norm
            if args.merge_next_title:
                # 并入紧随的章号短块（如英文数字章号后还有中文数字章号）
                while i < len(stream):
                    _, nb = stream[i]
                    nt = ' '.join(fix_linebreaks(nb['text']).split())
                    if nt and len(nt) <= TINY_MAX and re.fullmatch(chapter_re, nt):
                        heading += ' ' + nt
                        i += 1
                    else:
                        break
                # 并入一个标题样块（较短、无句末标点、非章号、非待丢弃装饰块）
                if i < len(stream):
                    _, nb = stream[i]
                    nt = fix_linebreaks(nb['text'])
                    nt_norm = ' '.join(nt.split())
                    if nb['label'] in ('doc_title', 'paragraph_title', 'text') \
                            and 0 < len(nt) <= 120 and not ends_sentence(nt) \
                            and not re.fullmatch(chapter_re, nt_norm) \
                            and not (drop_re and re.fullmatch(drop_re, nt_norm)):
                        heading += ' ' + nt
                        i += 1
            if lines and lines[-1] != '':
                lines.append('')
            lines.append(f'# {escape_leading_md(heading)}')
            lines.append('')
            chapters += 1
            prev_text = None
            continue
        if label == 'doc_title':
            flush_notes()
            if lines and lines[-1] != '':
                lines.append('')
            lines.append(f'# {text}')
            lines.append('')
            chapters += 1
            prev_text = None
        elif label == 'paragraph_title':
            # 节标题不落脚注：脚注集中到章末（章边界才 flush）
            if lines and lines[-1] != '':
                lines.append('')
            lines.append(f'## {text}')
            lines.append('')
            prev_text = None
        elif label in FOOTNOTE_LABELS:
            # 脚注浮动收集：不打断正文流的跨页合并（页脚注物理上夹在两页正文之间）
            notes.append(re.sub(r'^\d{1,3}\s*[\.\)]\s+', '', text))
        elif label in CAPTION_LABELS:
            emit_paragraph('*' + escape_leading_md(text) + '*', escape=False)
            prev_text = None  # 图表标题不与后续合并
        elif label in BARRIER_LABELS:
            emit_paragraph(text)
            prev_text = None  # 屏障块独立成段
        else:
            emit_paragraph(text)

    flush_notes()
    if insert_map:
        print(f'警告：以下合成章标题页未命中任何块（页内无内容）：{sorted(insert_map)}')

    out_text = '\n'.join(lines).rstrip() + '\n'
    with open(args.output, 'w', encoding='utf-8', newline='\n') as f:
        f.write(out_text)

    print(f'Markdown 已生成：{args.output}')
    print(f'统计：章标题 {chapters} 个，段落 {paragraphs} 段（跨块合并 {merged_pairs} 次），'
          f'章末集中脚注 {notes_total} 条')
    if dropped_tail:
        print(f'终止锚定：自第 {dropped_tail_page} 页起丢弃 {dropped_tail} 块（索引等书末内容）')
    if dropped_pattern:
        print(f'丢弃锚定：{dropped_pattern} 块（--drop-pattern 命中）')

    report = {
        'chapters': chapters,
        'paragraphs': paragraphs,
        'merged_pairs': merged_pairs,
        'footnotes_collected': notes_total,
        'dropped_tail_blocks': dropped_tail,
        'dropped_tail_page': dropped_tail_page,
        'dropped_pattern_blocks': dropped_pattern,
    }
    report_path = args.output.rsplit('.', 1)[0] + '_重排报告.json'
    with open(report_path, 'w', encoding='utf-8') as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print('重排报告：', report_path)


if __name__ == '__main__':
    main()
