# 排版 PDF 脚本
# 输入：清理后的总 JSON（页面结构与块阅读顺序）与翻译结果（块编号到译文、跨页单元关系）
# 输出：与原书同页面的 PDF。页内不再按原书坐标回填，而是按每页块的阅读顺序重排成
#       纯文本流：正文、标题、脚注、其他类型各自套用固定字号，段落间距统一，
#       页面紧凑充实。字体用思源宋体精简 TTF（OTF 子集化嵌入会乱码）。
#
# 布局规则：
# - 统一版心（上下边距一致、左右边距一致），按原书块坐标估算；
# - 正文 10.5pt、行距 1.5、段间距 0.5 行、首行缩进两字符；
# - 章标题 14pt heavy 左对齐，二级标题 12pt heavy 左对齐，标题上留 1 行、下留 0.5 行；
# - 脚注 8pt 置页底，正文优先，可延伸到页面边缘；
# - 目录/摘要/参考文献 9.5pt，图表题/表格标题 8pt，均按普通段落排入文本流；
# - 内容超出版心先允许突破到页面边缘，整页放不下则压缩字号（正文最低 9pt）；
#   压缩按“一个字号”（1.5pt）逐级缩小，直到下限，下限仍装不下才记录截断；
# - 跨页段落续接片段不缩进、不留段间距（依据翻译结果里的 units 关系）。

import argparse
import json
import math
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pymupdf
from 转换TTF import convert_fonts

WORKSPACE = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
LOG_DIR = os.path.join(WORKSPACE, 'output', 'logs')
PDF_DIR = os.path.join(WORKSPACE, 'output', 'pdf')
DEFAULT_FONTS_DIR = r'D:\PDFTranslatorEnv\fonts'

BODY_SIZE = 10.5          # 基准正文字号（测量文本量与字号下限）
BODY_MAX = 16.0           # 正文字号上限
SIZE_STEP = 0.5           # 字号搜索步长
STEP_SIZE = 1.5           # “一个字号”的步长：脚注等小 1 个、二级标题大 2 个、章标题再大 2 个
MARGIN_RATIO = 0.10       # 版心四周边距 = 页面宽度 × 该比例，全书统一
FOOTER_GAP = 18.0         # 页面底部给页码留的空间
PAGE_NUM_SIZE = 9.0       # 页码
LINE_SCALE = 1.5          # 正文行距倍数
NOTE_LINE_SCALE = 1.2     # 脚注行距倍数
PARA_SPACING = 0.2        # 段落间距（段前+段后合计，按行距的倍数）
MIN_BODY_SIZE = 9.0       # 溢出压缩时正文最小字号
DENSE_BLOCK_THRESHOLD = 25  # 每页块数达到该值视为密集页（字符表、索引等）
COMPACT_LINE_SCALE = 1.15   # 密集页行距倍数
DENSE_MIN_SIZE = 8.0        # 密集页压缩字号下限
NOTE_PAD = 12.0           # 脚注区底部再留出的页码字形空间
FILL_RATIO = 1.0          # 字号选择时基准页内容占版心的目标比例
TAIL_FRACTION = 0.15      # 尾部 15% 页面允许降字号，全局字号以 85% 分位页为基准
SUP_SCALE = 0.65          # 注释引用上标字号 = 所在行字号的 65%
SUP_RAISE = 0.35          # 注释引用上标基线抬高 = 所在行字号的 35%
REF_SIZE = 8.0            # 参考文献固定字号（不随正文字号缩放）
REF_LABELS = {'reference_content', 'references'}
MISC_LABELS = {'abstract', 'toc', 'table_of_contents', 'contents'}
CAPTION_LABELS = {'figure_caption', 'image_caption', 'figure_title',
                  'table_caption', 'table_title', 'chart_caption', 'chart_title'}
HEAD_FORBIDDEN = '，。、；：！？）】》〉」』〕〗〙〛”’…\uE001'  # 行首禁则（不能出现在行首，含省略号整体）
TAIL_FORBIDDEN = '（〔［｛〈《「『“‘'                       # 行尾禁则（不能出现在行尾）


def log(msg):
    os.makedirs(LOG_DIR, exist_ok=True)
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    with open(os.path.join(LOG_DIR, '排版日志.txt'), 'a', encoding='utf-8') as f:
        f.write(line + '\n')
    print(line)


def load_json(path):
    with open(path, encoding='utf-8-sig') as f:
        return json.load(f)


def block_key(page_index, block_id):
    return f"p{page_index + 1:03d}_b{block_id}"


def style_for(label, body_size):
    """按正文字号返回样式字典：字号、字重、是否首行缩进、段前/段后空行数。"""
    small = body_size - STEP_SIZE
    subtitle = body_size + 2 * STEP_SIZE
    title = body_size + 4 * STEP_SIZE
    if label == 'doc_title':
        return {'size': title, 'heavy': True, 'indent': False, 'before': 1.0, 'after': 0.5}
    if label == 'paragraph_title':
        return {'size': subtitle, 'heavy': True, 'indent': False, 'before': 1.0, 'after': 0.5}
    if label == 'footnote':
        return {'size': small, 'heavy': False, 'indent': False, 'before': 0.0, 'after': 0.0}
    if label in REF_LABELS:
        return {'size': REF_SIZE, 'heavy': False, 'indent': True, 'before': PARA_SPACING / 2, 'after': PARA_SPACING / 2}
    if label in MISC_LABELS:
        return {'size': small, 'heavy': False, 'indent': True, 'before': PARA_SPACING / 2, 'after': PARA_SPACING / 2}
    if label in CAPTION_LABELS:
        return {'size': small, 'heavy': False, 'indent': True, 'before': PARA_SPACING / 2, 'after': PARA_SPACING / 2}
    return {'size': body_size, 'heavy': False, 'indent': True, 'before': PARA_SPACING / 2, 'after': PARA_SPACING / 2}


SUP_RE = re.compile(r'\$?\^\{([^}]*)\}\$?')


def wrap_text(text, font, fontsize, width):
    """按宽度换行，并做中文避头尾处理：行首禁则标点回溯到上一行，
    行尾禁则标点移到下一行，破折号、省略号作为整体不拆开。
    含 $^{...}$ 注释引用标记时按单元换行，标记整体不可拆，绘制时由 draw_entries 渲染为上标。"""
    # 把“——”与“……”视为整体，用私有占位符参与换行
    placeholder = {'\uE000': '——', '\uE001': '……'}
    if not SUP_RE.search(text):
        # 无上标标记的常规路径，行为与原先完全一致
        text = text.replace('——', '\uE000').replace('……', '\uE001')

        def ch_w(ch):
            if ch in placeholder:
                return font.text_length(placeholder[ch], fontsize)
            return font.text_length(ch, fontsize)

        lines = []
        cur = ''
        cur_w = 0.0
        last_space = -1
        for ch in text:
            w = ch_w(ch)
            if cur and cur_w + w > width:
                if last_space > 0:
                    # 优先在空格处断行，避免拆开西文单词
                    lines.append(cur[:last_space])
                    cur = cur[last_space + 1:]
                    cur_w = font.text_length(cur, fontsize) if cur else 0.0
                    last_space = -1
                    if ch == ' ':
                        continue
                else:
                    # 行尾禁则：行尾是左括号、左引号时移到下一行行首
                    nxt_prefix = ''
                    if cur and cur[-1] in TAIL_FORBIDDEN:
                        nxt_prefix = cur[-1]
                        cur = cur[:-1]
                    # 行首禁则：本行下一字符是禁则标点时挤到上一行行尾
                    if cur and ch in HEAD_FORBIDDEN:
                        cur += ch
                        ch = ''
                    lines.append(cur)
                    cur = nxt_prefix
                    cur_w = font.text_length(cur, fontsize) if cur else 0.0
                    last_space = -1
                    if not ch:
                        continue
            cur += ch
            cur_w += w
        if cur:
            lines.append(cur)
        return [line.replace('\uE000', '——').replace('\uE001', '……') for line in lines]

    # 含上标标记：先做占位符替换，再按单元（普通字符 / 上标整体）换行
    text = text.replace('——', '\uE000').replace('……', '\uE001')
    units = []
    pos = 0
    for m in SUP_RE.finditer(text):
        for ch in text[pos:m.start()]:
            units.append(('t', ch))
        units.append(('s', m.group(1)))
        pos = m.end()
    for ch in text[pos:]:
        units.append(('t', ch))

    def u_w(u):
        if u[0] == 's':
            # 换行测量按标记原样宽度（$^{44}$），与未处理标记时完全一致，
            # 避免上标变窄改变全书排版与全局字号；绘制时才渲染为窄上标
            return font.text_length('$^{' + u[1] + '}$', fontsize)
        ch = u[1]
        if ch in placeholder:
            return font.text_length(placeholder[ch], fontsize)
        return font.text_length(ch, fontsize)

    def w_of(seq):
        return sum(u_w(u) for u in seq)

    lines = []
    cur = []
    cur_w = 0.0
    last_space = -1
    for u in units:
        w = u_w(u)
        if cur and cur_w + w > width:
            if last_space > 0:
                lines.append(cur[:last_space])
                cur = cur[last_space + 1:]
                cur_w = w_of(cur)
                last_space = -1
                if u[0] == 't' and u[1] == ' ':
                    continue
            else:
                nxt_prefix = []
                if cur and cur[-1][0] == 't' and cur[-1][1] in TAIL_FORBIDDEN:
                    nxt_prefix = [cur[-1]]
                    cur = cur[:-1]
                if cur and u[0] == 't' and u[1] in HEAD_FORBIDDEN:
                    cur.append(u)
                    u = None
                lines.append(cur)
                cur = nxt_prefix
                cur_w = w_of(cur)
                last_space = -1
                if u is None:
                    continue
        cur.append(u)
        cur_w += w
    if cur:
        lines.append(cur)
    return [
        [('t', u[1].replace('\uE000', '——').replace('\uE001', '……')) if u[0] == 't' else u for u in line]
        for line in lines
    ]


def build_page_items(page, blocks, continuation_keys, body_size):
    """按阅读顺序构建本页排版条目；脚注单独收集。"""
    main = []
    notes = []
    dense = len(page['blocks']) >= DENSE_BLOCK_THRESHOLD
    for blk in page['blocks']:
        key = block_key(page['page_index'], blk['id'])
        label = blk['label']
        text = (blocks.get(key) or '【缺译文】').strip().replace('\n', ' ')
        style = style_for(label, body_size)
        if dense and label == 'text':
            # 密集页（字符表、索引等）的普通条目紧凑排列：不缩进、无段距
            style = dict(style, indent=False, before=0.0, after=0.0)
        item = {
            'key': key,
            'label': label,
            'text': text,
            'style': style,
            'continuation': key in continuation_keys and label == 'text',
            'compact': dense,
        }
        if label == 'footnote':
            notes.append(item)
        else:
            main.append(item)
    return main, notes


def page_text_height(page, blocks, continuation_keys, fonts, left, top, width, page_h, body_size):
    """测量一页文本流占用高度（含段距，不含脚注区定位），用于文本量统计。"""
    main_items, notes = build_page_items(page, blocks, continuation_keys, body_size)
    main_items = [it for it in main_items if it['label'] not in REF_LABELS]
    _, y_main, main_trunc = measure_main(main_items, fonts, top, width, page_h, 1.0, body_size)
    _, note_trunc = measure_notes(notes, fonts, width, page_h, y_main, 1.0, body_size)
    return y_main - top, main_trunc or note_trunc


def choose_body_size(pages, blocks, continuation_keys, fonts, left, top, bottom, width, page_h):
    """统计各页文本量，取 85% 分位基准页，搜索能充实版心的最大正文字号。"""
    heights = []
    for i, page in enumerate(pages):
        h, _ = page_text_height(page, blocks, continuation_keys, fonts, left, top, width, page_h, BODY_SIZE)
        heights.append((h, i))
    heights.sort(reverse=True)
    rank = max(1, math.ceil(len(heights) * TAIL_FRACTION))
    base_h, base_idx = heights[rank - 1]
    avail = (page_h - top - bottom) * FILL_RATIO
    chosen = BODY_SIZE
    size = BODY_MAX
    while size >= BODY_SIZE - 1e-9:
        main_items, notes = build_page_items(pages[base_idx], blocks, continuation_keys, size)
        main_items = [it for it in main_items if it['label'] not in REF_LABELS]
        _, y_main, main_trunc = measure_main(main_items, fonts, top, width, page_h, 1.0, size)
        _, note_trunc = measure_notes(notes, fonts, width, page_h, y_main, 1.0, size)
        if not main_trunc and not note_trunc and (y_main - top) <= avail:
            chosen = size
            break
        size -= SIZE_STEP
    return chosen, pages[base_idx]['page_index'] + 1, round(base_h, 1)


def measure_main(page_items, fonts, top, width, page_h, scale, body_size):
    """测量主文本流（正文/标题/其他），返回条目基线数据与最终 y。"""
    entries = []
    y = top
    line_unit = body_size * LINE_SCALE * scale
    truncated = False
    for item in page_items:
        st = item['style']
        size = st['size'] * scale
        fontfile = fonts['SourceHanSerifSC-Heavy'] if st['heavy'] else fonts['SourceHanSerifSC-Regular']
        fontname = 'shsheavy' if st['heavy'] else 'shstext'
        before = 0.0 if item['continuation'] else st['before'] * line_unit
        after = 0.0 if item['continuation'] else st['after'] * line_unit
        y += before
        text = item['text']
        if st['indent'] and not item['continuation']:
            text = '\u3000\u3000' + text
        font = pymupdf.Font(fontfile=fontfile)
        lines = wrap_text(text, font, size, width)
        step = size * (COMPACT_LINE_SCALE if item.get('compact') else LINE_SCALE)
        baselines = []
        for line in lines:
            y += step
            if y > page_h:
                truncated = True
                break
            baselines.append((y, line))
        y += after
        entries.append({'item': item, 'size': size, 'fontfile': fontfile,
                        'fontname': fontname, 'lines': baselines, 'truncated': truncated})
        if truncated:
            break
    return entries, y, truncated


def measure_notes(notes, fonts, width, page_h, y_main, scale, body_size):
    """测量脚注区：正文优先，脚注从页底向上排，必要时下移并允许延伸。"""
    if not notes:
        return [], False
    # 脚注比正文小 1 个字号，与 style_for 中 footnote 的尺寸一致，随正文字号缩放
    note_size = (body_size - STEP_SIZE) * scale
    step = note_size * NOTE_LINE_SCALE
    font = pymupdf.Font(fontfile=fonts['SourceHanSerifSC-Regular'])
    note_lines = []
    total = 0.0
    for item in notes:
        lines = wrap_text(item['text'], font, note_size, width)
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
            if y > page_h:
                truncated = True
                break
            baselines.append((y, line))
        entries.append({'item': item, 'size': note_size,
                        'fontfile': fonts['SourceHanSerifSC-Regular'],
                        'fontname': 'shsnote', 'lines': baselines})
        if truncated:
            break
    return entries, truncated


def draw_entries(pdf_page, left, entries):
    for e in entries:
        for y, line in e['lines']:
            if isinstance(line, str):
                pdf_page.insert_text((left, y), line, fontsize=e['size'],
                                     fontname=e['fontname'], fontfile=e['fontfile'])
                continue
            # 含上标标记的行：普通文本按原字号绘制，标记用 65% 字号并抬高基线
            font = pymupdf.Font(fontfile=e['fontfile'])
            x = left
            buf = []
            for u in line:
                if u[0] == 't':
                    buf.append(u[1])
                    continue
                if buf:
                    s = ''.join(buf)
                    pdf_page.insert_text((x, y), s, fontsize=e['size'],
                                         fontname=e['fontname'], fontfile=e['fontfile'])
                    x += font.text_length(s, e['size'])
                    buf = []
                sup_size = e['size'] * SUP_SCALE
                pdf_page.insert_text((x, y - e['size'] * SUP_RAISE), u[1], fontsize=sup_size,
                                     fontname=e['fontname'], fontfile=e['fontfile'])
                x += font.text_length(u[1], sup_size)
            if buf:
                s = ''.join(buf)
                pdf_page.insert_text((x, y), s, fontsize=e['size'],
                                     fontname=e['fontname'], fontfile=e['fontfile'])


def main():
    parser = argparse.ArgumentParser(description='排版：按页文本流生成同页面 PDF')
    parser.add_argument('--cleaned', required=True, help='清理后的总 JSON')
    parser.add_argument('--translations', required=True, help='翻译汇总 JSON（含 blocks、units）')
    parser.add_argument('--fonts-dir', default=DEFAULT_FONTS_DIR, help='完整 OTF 字体目录')
    parser.add_argument('--range', help='页码范围，如 85-94（PDF 文件页码，1 起）；不填则全部页面')
    parser.add_argument('--output', help='输出 PDF 路径')
    args = parser.parse_args()

    cleaned = load_json(args.cleaned)
    trans = load_json(args.translations)
    blocks = trans.get('blocks', {})
    units = trans.get('units', [])
    pages = cleaned['pages']
    source = cleaned.get('source', 'book')
    os.makedirs(PDF_DIR, exist_ok=True)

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

    continuation_keys = set()
    for unit in units:
        members = unit.get('members', [])
        if len(members) > 1:
            continuation_keys.update(members[1:])

    page_w = pages[0]['size_pt'][0]
    page_h = pages[0]['size_pt'][1]
    margin = round(page_w * MARGIN_RATIO)
    left = right = top = bottom = margin
    log(f'统一版心边距：上{top} 下{bottom} 左{left} 右{right}（pt，页面宽度 {page_w}pt 的 {MARGIN_RATIO:.0%}）')
    width = page_w - left - right

    chars = set()
    for value in blocks.values():
        chars.update(value or '')
    chars.update(' \u3000\u3001\u3002，。：；？！“”‘’（）·—…、0123456789ivxlcdmIVXLCDM〔〕《》【】缺译文')
    subset_dir = os.path.join(PDF_DIR, '字体子集', source)
    fonts = convert_fonts(args.fonts_dir, subset_dir, chars)
    log(f'精简 TTF：regular {os.path.getsize(fonts["SourceHanSerifSC-Regular"])} 字节，'
        f'heavy {os.path.getsize(fonts["SourceHanSerifSC-Heavy"])} 字节')

    body_size, base_page, base_h = choose_body_size(
        pages, blocks, continuation_keys, fonts, left, top, bottom, width, page_h)
    log(f'全书正文字号：{body_size}pt（{round((1 - TAIL_FRACTION) * 100)}% 分位基准页第 {base_page} 页，文本量 {base_h}pt，'
        f'版心高 {page_h - top - bottom}pt，目标占比 {FILL_RATIO}）')

    doc = pymupdf.open()
    missing = 0
    truncated_pages = []
    for page in pages:
        dense = len(page['blocks']) >= DENSE_BLOCK_THRESHOLD
        pdf_page = doc.new_page(width=page['size_pt'][0], height=page['size_pt'][1])
        main_items, notes = build_page_items(page, blocks, continuation_keys, body_size)
        missing += sum(1 for it in main_items + notes if it['text'] == '【缺译文】')

        page_no = page['page_index'] + 1
        printed = page.get('printed_page')
        page_num_text = printed or (str(page_no) if (page['blocks'] or printed) else '')

        # 装不下基准字号时按 1.5pt 一档逐级缩小，直到下限；
        # 下限仍装不下才按下限绘制并记录截断
        floor_size = DENSE_MIN_SIZE if dense else MIN_BODY_SIZE
        scales = [1.0]
        step_size = body_size - STEP_SIZE
        while step_size >= floor_size - 1e-9:
            scales.append(step_size / body_size)
            step_size -= STEP_SIZE
        if abs(scales[-1] - floor_size / body_size) > 1e-9:
            scales.append(floor_size / body_size)

        laid = False
        used_scale = 1.0
        for s in scales:
            main_entries, y_main, main_trunc = measure_main(main_items, fonts, top, width, page_h, s, body_size)
            note_entries, note_trunc = measure_notes(notes, fonts, width, page_h, y_main, s, body_size)
            if not main_trunc:
                laid = True
                used_scale = s
                draw_entries(pdf_page, left, main_entries)
                draw_entries(pdf_page, left, note_entries)
                if note_trunc:
                    log(f'警告：第 {page_no} 页脚注超出页面，已截断')
                break
        if not laid:
            truncated_pages.append(page_no)
            log(f'警告：第 {page_no} 页字号降至下限 {floor_size}pt 后仍超出页面，已截断')
            draw_entries(pdf_page, left, main_entries)
            draw_entries(pdf_page, left, note_entries)
        elif used_scale < 1.0 - 1e-9:
            log(f'第 {page_no} 页内容超出页面，字号降至 {round(body_size * used_scale, 1)}pt 排布')

        if page_num_text:
            font = pymupdf.Font(fontfile=fonts['SourceHanSerifSC-Regular'])
            nw = font.text_length(page_num_text, PAGE_NUM_SIZE)
            pdf_page.insert_text(
                ((page['size_pt'][0] - nw) / 2, page['size_pt'][1] - FOOTER_GAP),
                page_num_text,
                fontsize=PAGE_NUM_SIZE,
                fontname='shspage',
                fontfile=fonts['SourceHanSerifSC-Regular'],
            )

    out = args.output or os.path.join(PDF_DIR, f'{source}_translated.pdf')
    doc.save(out, garbage=4, deflate=True)
    doc.close()
    log(f'排版完成：{out}，页数 {len(pages)}，缺译文 {missing} 块，'
        f'截断页 {truncated_pages}，文件 {os.path.getsize(out)} 字节')


if __name__ == '__main__':
    main()
