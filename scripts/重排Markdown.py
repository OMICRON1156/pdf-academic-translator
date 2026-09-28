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
    args = parser.parse_args()

    with open(args.input, encoding='utf-8-sig') as f:
        data = json.load(f)

    title = args.title or data.get('source') or ''
    lines = []
    if title:
        lines += [f'# {title}', '']

    # 展平为块流
    stream = []
    for page in data['pages']:
        for blk in page['blocks']:
            stream.append(blk)

    chapters = 0          # 章数（doc_title 数）
    paragraphs = 0        # 输出段落数
    notes_total = 0       # 集中的脚注总数
    merged_pairs = 0      # 合并次数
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

    for blk in stream:
        label = blk['label']
        text = fix_linebreaks(blk['text'])
        if not text:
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
            flush_notes()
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

    out_text = '\n'.join(lines).rstrip() + '\n'
    with open(args.output, 'w', encoding='utf-8', newline='\n') as f:
        f.write(out_text)

    print(f'Markdown 已生成：{args.output}')
    print(f'统计：章标题 {chapters} 个，段落 {paragraphs} 段（跨块合并 {merged_pairs} 次），'
          f'章末集中脚注 {notes_total} 条')

    report = {
        'chapters': chapters,
        'paragraphs': paragraphs,
        'merged_pairs': merged_pairs,
        'footnotes_collected': notes_total,
    }
    report_path = args.output.rsplit('.', 1)[0] + '_重排报告.json'
    with open(report_path, 'w', encoding='utf-8') as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print('重排报告：', report_path)


if __name__ == '__main__':
    main()
