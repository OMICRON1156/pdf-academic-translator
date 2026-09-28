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
from collections import Counter
import json
import math
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pymupdf
from 转换TTF import convert_fonts

WORKSPACE = os.environ.get('PDFTRANSLATOR_WORKSPACE') or os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
LOG_DIR = os.path.join(WORKSPACE, 'output', 'logs')
PDF_DIR = os.path.join(WORKSPACE, 'output', 'pdf')
DEFAULT_FONTS_DIR = os.environ.get('PDFTRANSLATOR_FONTS_DIR')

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
RESCUE_LINE_SCALE = 1.0     # 溢出页紧凑救援行距倍数
RESCUE_SIZES = [8.0, 7.0, 6.0, 5.5, 5.0]  # 紧凑救援尝试字号（pt）；常规档位下限为 9.0，
                                          # 先试 8.0，避免直接跳到 7.0 而留下大片空白
DENSE_MIN_SIZE = 8.0        # 密集页压缩字号下限
NOTE_PAD = 12.0           # 脚注区底部再留出的页码字形空间
FILL_RATIO = 1.0          # 字号选择时基准页内容占版心的目标比例
TAIL_FRACTION = 0.15      # 尾部 15% 页面允许降字号，全局字号以 85% 分位页为基准
SUP_SCALE = 0.65          # 注释引用上标字号 = 所在行字号的 65%
SUP_RAISE = 0.35          # 注释引用上标基线抬高 = 所在行字号的 35%
REF_SIZE = 8.0            # 参考文献固定字号（不随正文字号缩放）
MIN_FILL_RATIO = 0.75     # 行宽低于版心该比例时不两端对齐，避免行内被拉出大洞
REF_LABELS = {'reference_content', 'references'}
MISC_LABELS = {'abstract', 'toc', 'table_of_contents', 'contents', 'content'}
CAPTION_LABELS = {'figure_caption', 'image_caption', 'figure_title',
                  'table_caption', 'table_title', 'chart_caption', 'chart_title'}
LINE_LABELS = {'content', 'toc', 'table_of_contents', 'contents',
               'reference_content', 'references'}
HEAD_FORBIDDEN = '，。、；：！？）】》〉」』〕〗〙〛”’….,;:!?)]}'  # 行首禁则（不能出现在行首）
TAIL_FORBIDDEN = '（〔［｛〈《「『“‘([{<"'                       # 行尾禁则（不能出现在行尾）

FULLWIDTH_ALNUM = {}
for i in range(10):
    FULLWIDTH_ALNUM[0xFF10 + i] = chr(0x30 + i)   # ０-９ -> 0-9
for i in range(26):
    FULLWIDTH_ALNUM[0xFF21 + i] = chr(0x41 + i)   # Ａ-Ｚ -> A-Z
    FULLWIDTH_ALNUM[0xFF41 + i] = chr(0x61 + i)   # ａ-ｚ -> a-z
HALFWIDTH_TABLE = str.maketrans(FULLWIDTH_ALNUM)

SUPERSCRIPT_DIGITS = {
    '\u2070': '0',  # ⁰
    '\u00B9': '1',  # ¹
    '\u00B2': '2',  # ²
    '\u00B3': '3',  # ³
    '\u2074': '4',  # ⁴
    '\u2075': '5',  # ⁵
    '\u2076': '6',  # ⁶
    '\u2077': '7',  # ⁷
    '\u2078': '8',  # ⁸
    '\u2079': '9',  # ⁹
}


def to_halfwidth_alnum(text):
    """本地把全角英文字母与数字转为半角，不动中文与全角标点。"""
    return text.translate(HALFWIDTH_TABLE)


def normalize_unicode_superscripts(text):
    """把 Unicode 上标数字（¹⁸、² 等）归一化为 ^{...} 标记，交给上标单元处理。
    连续的多个上标数字合并为一个标记，例如 ¹⁸ -> ^{18}。"""
    out = []
    buf = []
    for ch in text:
        digit = SUPERSCRIPT_DIGITS.get(ch)
        if digit is None:
            if buf:
                out.append('^{' + ''.join(buf) + '}')
                buf = []
            out.append(ch)
        else:
            buf.append(digit)
    if buf:
        out.append('^{' + ''.join(buf) + '}')
    return ''.join(out)


def clean_superscript_dollar_wrappers(text):
    """清理包裹上标标记的美元符号：$ ^{18} $ -> ^{18}。
    只处理紧邻上标标记的美元包裹，不影响正文中表示货币的 $。"""
    # 完整包裹：$ 与 ^ 之间、} 与 $ 之间允许空格
    text = re.sub(r'\$\s*(\^\{[^}]*\})\s*\$', r'\1', text)
    # 只剩前导 $（如 $ ^{18} 无后随 $）
    text = re.sub(r'\$\s*(?=\^\{[^}]*\})', '', text)
    # 只剩后随 $（如 ^{18} $，且 $ 后不是数字或字母）
    text = re.sub(r'(\^\{[^}]*\})\s*\$(?=\s|$)', r'\1', text)
    return text


def normalize_marker_content_brackets(text):
    """去掉 ^{[11]} 这类上标标记内容两侧的数字括号，统一为 ^{11}。"""
    return re.sub(r'\^\{[\[（(]?([0-9]{1,4})[\]）)]?\}', r'^{\1}', text)


def convert_bracketed_annotation_numbers(text):
    """把正文里的注释编号写法转成上标标记：〔49〕 -> ^{49}、[11] -> ^{11}。"""
    text = normalize_marker_content_brackets(text)
    text = re.sub('\u3014([0-9]{1,4})\u3015', r'^{\1}', text)
    text = re.sub(r'\[([0-9]{1,4})\]', r'^{\1}', text)
    return text



def normalize_bare_caret_markers(text):
    """把裸 ^数字（OCR/译文常见的注释标记）转成 ^{数字}，交给上标渲染。"""
    return re.sub(r'(?<![\\\^])\^([0-9]{1,4})', r'^{\1}', text)

def log(msg):
    os.makedirs(LOG_DIR, exist_ok=True)
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    with open(os.path.join(LOG_DIR, '排版日志.txt'), 'a', encoding='utf-8') as f:
        f.write(line + '\n')
    print(line)


_FONT_CACHE = {}


def get_cached_font(fontfile):
    """按字体文件路径复用 pymupdf.Font，避免测量与绘制时反复加载字体。"""
    font = _FONT_CACHE.get(fontfile)
    if font is None:
        font = pymupdf.Font(fontfile=fontfile)
        _FONT_CACHE[fontfile] = font
    return font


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


def contains_cjk(text):
    return any(ord(ch) >= 0x2E80 for ch in text)


def split_paragraph_text(text, label):
    """把文本块拆成自然段；目录与参考文献类按行拆，避免把列表行误当普通段。"""
    text = (text or '').replace('\r', '')
    if label in LINE_LABELS:
        parts = [line.strip() for line in text.split('\n') if line.strip()]
    else:
        parts = [para.strip() for para in text.split('\n') if para.strip()]
    return parts or ['']


def shift_crosspage_punct(blocks, units):
    """跨页合并单元里，若后续页片段以行首禁则标点开头，把这段标点移给上一页片段，
    保证页首与行首不出现“，”“。”等标点。"""
    for unit in units:
        members = unit.get('members', [])
        prev_key = None
        for key in members:
            if prev_key is None:
                prev_key = key
                continue
            text = blocks.get(key, '')
            moved = ''
            while text and text[0] in HEAD_FORBIDDEN:
                moved += text[0]
                text = text[1:]
            if moved:
                blocks[prev_key] = (blocks.get(prev_key, '') + moved)
                blocks[key] = text
            prev_key = key


def wrap_plain(text, font, fontsize, width):
    """无上标路径的换行：优先在空格处断行；开启型标点不留在行尾；
    行首禁则标点在行满时允许悬挂到右边距，最多悬挂两个全角字符；
    破折号与省略号作为整体不拆开。"""
    text = text.replace('——', '\uE000').replace('……', '\uE001')
    units = []
    for ch in text:
        if ch == '\uE000':
            units.append(('w', '——'))
        elif ch == '\uE001':
            units.append(('w', '……'))
        else:
            units.append(('c', ch))

    def u_width(u):
        return font.text_length(u[1], fontsize)

    lines = []
    line = []
    line_w = 0.0
    last_space = -1
    hang_max = 2.0 * fontsize + 0.5
    eps = 0.5

    def flush():
        nonlocal line, line_w, last_space
        if line:
            lines.append(''.join(u[1] for u in line))
        line = []
        line_w = 0.0
        last_space = -1

    def begin(seq):
        nonlocal line, line_w, last_space
        line = []
        for t in seq:
            if t[1] == ' ' and not line:
                continue
            line.append(t)
        line_w = sum(u_width(t) for t in line)
        last_space = max((i for i, t in enumerate(line) if t[1] == ' '), default=-1)

    i = 0
    while i < len(units):
        u = units[i]
        w = u_width(u)
        if not line:
            if u[1] == ' ':
                i += 1
                continue
            line.append(u)
            line_w = w
            last_space = 0 if u[1] == ' ' else -1
            i += 1
            continue
        if line_w + w <= width + eps:
            line.append(u)
            line_w += w
            if u[1] == ' ':
                last_space = len(line) - 1
            i += 1
            continue

        if last_space >= 0:
            # 优先在空格处断行，避免拆开西文单词。
            # 例外：断在空格会留下明显不满的行，例如编号条目“8. 正文……”里唯一的空格
            # 紧跟短标记，或“2. 参考资料……”这类编号标题。成立条件是二选一：
            # 溢出的单元本身可安全断开（中文字、中文标点、破折号整体），或者空格前
            # 只剩一个裸编号——此时改由下面的通用断行处理，免得留下只有编号的孤行，
            # 也免得两端对齐把整行空缺全塞进那一个空格。
            head = line[:last_space]
            tail = line[last_space + 1:]
            head_w = sum(u_width(t) for t in head)
            safe_break = u[0] == 'w' or (len(u[1]) == 1 and ord(u[1]) >= 0x2E80)
            bare_marker = re.fullmatch(
                r'[0-9]{1,4}[.、)）]?',
                re.sub(r'[\s\u3000]', '', ''.join(t[1] for t in head))) is not None
            if not ((safe_break or bare_marker) and head_w < width - 2.0 * fontsize):
                line = []
                line_w = 0.0
                if head:
                    lines.append(''.join(t[1] for t in head))
                begin(tail)
                continue

        txt = u[1]
        if txt in TAIL_FORBIDDEN:
            # 开启型标点不能留在行尾：换行后放到下一行行首
            flush()
            continue

        if txt in HEAD_FORBIDDEN or u[0] == 'w':
            # 行首禁则标点、破折号、省略号优先留在行尾，允许悬挂两个全角字符
            if line_w + w <= width + hang_max:
                line.append(u)
                line_w += w
                i += 1
                continue
            if txt in HEAD_FORBIDDEN and u[0] == 'c':
                # 悬挂额度不足时，向前弹出字符（含已悬挂的整体单元）给标点腾出位置，
                # 避免标点被挤到下一行行首
                moved = []
                while line and line_w + w > width + hang_max:
                    last = line[-1]
                    lw = u_width(last)
                    line.pop()
                    line_w -= lw
                    moved.insert(0, last)
                if line:
                    line.append(u)
                    line_w += w
                    flush()
                    begin(moved)
                    i += 1
                    continue
            flush()
            continue

        flush()
        continue
    flush()
    return lines


def draw_justified_line(writer, x, y, line, size, font, wrap_width):
    """把一行文本拉伸到 wrap_width 宽度：有空格时按词间距分配，否则按字符间距分配。
    用 TextWriter 登记字符落点，整页收尾时一次写入 PDF。"""
    line_width = font.text_length(line, size)
    extra = wrap_width - line_width
    if extra <= 0.5:
        writer.append((x, y), line, font=font, fontsize=size)
        return
    if ' ' in line and len(line.split()) > 1:
        words = line.split(' ')
        gap = extra / (len(words) - 1)
        # 中文行里空格本来就少（常只有西文引证前后各一个），把整行空缺全塞进
        # 那几个空格会在行中间拉出大洞。此时改按字符间距摊开，仍然是两端对齐，
        # 但空缺平摊后看不出来。
        if gap > size * 0.5 and contains_cjk(line):
            gap = extra / (len(line) - 1)
            for i, ch in enumerate(line):
                writer.append((x, y), ch, font=font, fontsize=size)
                x += font.text_length(ch, size)
                if i < len(line) - 1:
                    x += gap
            return
        for i, word in enumerate(words):
            if word:
                writer.append((x, y), word, font=font, fontsize=size)
                x += font.text_length(word, size)
            if i < len(words) - 1:
                x += gap
        return
    if len(line) > 1 and contains_cjk(line):
        gap = extra / (len(line) - 1)
        for i, ch in enumerate(line):
            writer.append((x, y), ch, font=font, fontsize=size)
            x += font.text_length(ch, size)
            if i < len(line) - 1:
                x += gap
        return
    writer.append((x, y), line, font=font, fontsize=size)


def natural_unit_width(line, size, font):
    """计算含上标单元行的自然宽度：文本按原字号、上标按 65% 字号。"""
    sup_size = size * SUP_SCALE
    total = 0.0
    buf = []
    for u in line:
        if u[0] == 't':
            buf.append(u[1])
        else:
            if buf:
                total += font.text_length(''.join(buf), size)
                buf = []
            total += font.text_length(u[1], sup_size)
    if buf:
        total += font.text_length(''.join(buf), size)
    return total


def draw_natural_unit_line(writer, x, y, line, size, font):
    """按自然字距绘制含上标行。"""
    sup_size = size * SUP_SCALE
    sup_raise = size * SUP_RAISE
    buf = []
    for u in line:
        if u[0] == 't':
            buf.append(u[1])
            continue
        if buf:
            s = ''.join(buf)
            writer.append((x, y), s, font=font, fontsize=size)
            x += font.text_length(s, size)
            buf = []
        writer.append((x, y - sup_raise), u[1], font=font, fontsize=sup_size)
        x += font.text_length(u[1], sup_size)
    if buf:
        s = ''.join(buf)
        writer.append((x, y), s, font=font, fontsize=size)


def draw_justified_unit_line(writer, x, y, line, size, font, wrap_width):
    """两端对齐绘制含上标行：空隙只加在相邻正文文字之间（或词间），
    上标紧贴前文，不额外产生前后空隙。"""
    sup_size = size * SUP_SCALE
    sup_raise = size * SUP_RAISE
    extra = wrap_width - natural_unit_width(line, size, font)
    if extra <= 0.5:
        draw_natural_unit_line(writer, x, y, line, size, font)
        return

    def emit_char(ch):
        nonlocal x
        writer.append((x, y), ch, font=font, fontsize=size)
        x += font.text_length(ch, size)

    def emit_sup(content):
        nonlocal x
        writer.append((x, y - sup_raise), content, font=font, fontsize=sup_size)
        x += font.text_length(content, sup_size)

    # 有空格且多于一个词时按词间距分配，与普通行的处理一致
    plain_text = ''.join(u[1] for u in line if u[0] == 't')
    if ' ' in plain_text and len(plain_text.split()) > 1:
        words = []
        cur_chars = []
        cur_sups = []
        for u in line:
            if u[0] == 's':
                cur_sups.append(u[1])
            elif u[1] == ' ':
                if cur_chars or cur_sups:
                    words.append((cur_chars, cur_sups))
                    cur_chars = []
                    cur_sups = []
            else:
                cur_chars.append(u[1])
        if cur_chars or cur_sups:
            words.append((cur_chars, cur_sups))
        if len(words) > 1:
            gap = extra / (len(words) - 1)
            # 与 draw_justified_line 同：词间空格太少时改按字符间隙摊开，
            # 否则整行空缺会堆在那一两个空格上形成大洞
            if not (gap > size * 0.5 and contains_cjk(plain_text)):
                for wi, (chars, sups) in enumerate(words):
                    for ch in chars:
                        emit_char(ch)
                    for content in sups:
                        emit_sup(content)
                    if wi < len(words) - 1:
                        x += gap
                return

    # 无词间空格时按相邻正文文字间隙分配；上标两侧不参与加隙
    runs = []
    buf = []
    for u in line:
        if u[0] == 't':
            buf.append(u[1])
        else:
            if buf:
                runs.append(('t', ''.join(buf)))
                buf = []
            runs.append(('s', u[1]))
    if buf:
        runs.append(('t', ''.join(buf)))
    slots = sum(max(len(text) - 1, 0) for kind, text in runs if kind == 't')
    if slots <= 0:
        draw_natural_unit_line(writer, x, y, line, size, font)
        return
    gap = extra / slots
    for kind, text in runs:
        if kind == 's':
            emit_sup(text)
            continue
        for i, ch in enumerate(text):
            emit_char(ch)
            if i < len(text) - 1:
                x += gap


def wrap_text(text, font, fontsize, width):
    """按宽度换行，并做中文避头尾处理：行首禁则标点回溯到上一行，
    行尾禁则标点移到下一行，破折号、省略号作为整体不拆开。
    含 $^{...}$ 注释引用标记时按单元换行，标记整体不可拆，绘制时由 draw_entries 渲染为上标。"""
    # 把“——”与“……”视为整体，用私有占位符参与换行
    placeholder = {'\uE000': '——', '\uE001': '……'}
    if not SUP_RE.search(text):
        # 无上标标记的常规路径：自然段内换行，标点悬挂由 wrap_plain 处理
        return wrap_plain(text, font, fontsize, width)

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
            # 上标实际以缩小字号渲染，断行按其真实宽度计算，
            # 避免按字面标记宽度测量导致上标虚占空间、把行强制截短
            return font.text_length(u[1], fontsize * SUP_SCALE)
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
            # 与 wrap_plain 同：当前溢出的单元可以安全断开且断在空格会让行明显
            # 不满时，不用空格断行，交给下面的按单元断行，避免编号条目留下孤行
            if last_space > 0:
                head = cur[:last_space]
                safe_break = u[0] == 't' and (len(u[1]) == 1 and
                                              (ord(u[1]) >= 0x2E80 or u[1] in placeholder))
                # 与 wrap_plain 同：空格前只剩一个裸编号时也不在空格处断行
                bare_marker = re.fullmatch(
                    r'[0-9]{1,4}[.、)）]?',
                    re.sub(r'[\s\u3000]', '',
                           ''.join(uu[1] for uu in head if uu[0] == 't'))) is not None
                space_break = not ((safe_break or bare_marker)
                                   and w_of(head) < width - 2.0 * fontsize)
            else:
                space_break = False
            if space_break:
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
                if cur and u[0] == 's':
                    # 上标与前一文字绑定：当前行放不下时把前一字符一起移到下一行，
                    # 不让上标成为触发断行的独立单元
                    if not nxt_prefix:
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


def build_page_items(page, blocks, continuation_keys, body_size, continues_to_next=frozenset()):
    """按阅读顺序构建本页排版条目；一个文本块按自然段拆成多个条目，脚注单独收集。
    目录与参考文献类标签按行拆，行与行之间不加段落间距也不缩进。"""
    main = []
    notes = []
    dense = len(page['blocks']) >= DENSE_BLOCK_THRESHOLD
    # 同一页内若下一个正文块以行首禁则标点开头，说明它只是上一句的延续，
    # 先与前一正文块合并，避免段首出现“，”“？”这类标点
    display = []
    pending = None
    for blk in page['blocks']:
        key = block_key(page['page_index'], blk['id'])
        label = blk['label']
        raw_value = blocks.get(key)
        raw_text = '' if raw_value is None else str(raw_value).strip()
        if raw_value is None:
            raw_text = '【缺译文】'
        if not raw_text:
            if pending is not None:
                display.append(pending)
                pending = None
            continue
        if label == 'text':
            lead = raw_text.lstrip()[:1]
            if pending is not None and lead and lead[0] in HEAD_FORBIDDEN:
                pending[1] += raw_text
                continue
            if pending is not None:
                display.append(pending)
                pending = None
            pending = [blk, raw_text]
        else:
            if pending is not None:
                display.append(pending)
                pending = None
            display.append([blk, raw_text])
    if pending is not None:
        display.append(pending)

    for blk, raw_text in display:
        key = block_key(page['page_index'], blk['id'])
        label = blk['label']
        style = style_for(label, body_size)
        compact = dense
        if (dense and label == 'text') or label in LINE_LABELS:
            style = dict(style, indent=False, before=0.0, after=0.0)
            compact = True
        paragraphs = split_paragraph_text(raw_text, label)
        para_count = len(paragraphs)
        for para_idx, para_text in enumerate(paragraphs):
            item = {
                'key': key,
                'label': label,
                'text': para_text,
                'style': style,
                'continuation': key in continuation_keys and label == 'text' and para_idx == 0,
                'para_last': para_idx == para_count - 1,
                'block_continues': key in continues_to_next and para_idx == para_count - 1,
                'compact': compact,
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


def text_bottom_limit(page_h, size):
    """正文/脚注可用的最下沿基线：页码带（页底 FOOTER_GAP 内、字号 PAGE_NUM_SIZE）
    以下不再排字，避免正文或脚注压到居中的页码上。"""
    return page_h - FOOTER_GAP - PAGE_NUM_SIZE - size * 0.25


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
        font = get_cached_font(fontfile)
        lines = wrap_text(text, font, size, width)
        if item.get('rescue_compact'):
            step = size * RESCUE_LINE_SCALE
        else:
            step = size * (COMPACT_LINE_SCALE if item.get('compact') else LINE_SCALE)
        baselines = []
        for line in lines:
            y += step
            if y > text_bottom_limit(page_h, size):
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
    font = get_cached_font(fonts['SourceHanSerifSC-Regular'])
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
            if y > text_bottom_limit(page_h, note_size):
                truncated = True
                break
            baselines.append((y, line))
        entries.append({'item': item, 'size': note_size,
                        'fontfile': fonts['SourceHanSerifSC-Regular'],
                        'fontname': 'shsnote', 'lines': baselines})
        if truncated:
            break
    return entries, truncated


def draw_entries(writer, left, wrap_width, entries):
    for e in entries:
        font = get_cached_font(e['fontfile'])
        total_lines = len(e['lines'])
        for line_idx, (y, line) in enumerate(e['lines']):
            if isinstance(line, str):
                line_width = font.text_length(line, e['size'])
                can_fill = line_width < wrap_width - 0.5
                last_line = line_idx == total_lines - 1
                # 段落末行与跨页段在上一页的页尾行都不强制两端对齐，
                # 避免行内字数少时被塞入过大空隙；同理，因为行尾紧接不可拆的西文
                # 引证而不得不提前断行的行也留作自然排布——否则整行空缺会被压进
                # 那一个空格，在行中间拉出一个大洞。
                full_enough = line_width >= wrap_width * MIN_FILL_RATIO
                if can_fill and not last_line and full_enough:
                    has_gaps = (' ' in line and len(line.split()) > 1) or (len(line) > 1 and contains_cjk(line))
                    if has_gaps:
                        draw_justified_line(writer, left, y, line, e['size'], font, wrap_width)
                    else:
                        writer.append((left, y), line, font=font, fontsize=e['size'])
                else:
                    writer.append((left, y), line, font=font, fontsize=e['size'])
                continue
            # 含上标标记的行：普通文本按原字号绘制，标记用 65% 字号并抬高基线；
            # 能两端对齐且不是末行时同样撑满行宽，空隙不落在上标两侧
            natural = natural_unit_width(line, e['size'], font)
            can_fill = natural < wrap_width - 0.5
            last_line = line_idx == total_lines - 1
            if can_fill and not last_line and natural >= wrap_width * MIN_FILL_RATIO:
                draw_justified_unit_line(writer, left, y, line, e['size'], font, wrap_width)
            else:
                draw_natural_unit_line(writer, left, y, line, e['size'], font)
            continue


def main():
    parser = argparse.ArgumentParser(description='排版：按页文本流生成同页面 PDF')
    parser.add_argument('--cleaned', required=True, help='清理后的总 JSON')
    parser.add_argument('--translations', required=True, help='翻译汇总 JSON（含 blocks、units）')
    parser.add_argument('--fonts-dir', default=DEFAULT_FONTS_DIR,
                        help='完整 OTF 字体目录（默认取环境变量 PDFTRANSLATOR_FONTS_DIR）')
    parser.add_argument('--range', help='页码范围，如 85-94（PDF 文件页码，1 起）；不填则全部页面')
    parser.add_argument('--output', help='输出 PDF 路径')
    parser.add_argument('--canvas', help='输出画布尺寸 宽x高（pt），如 499x709（B5）')
    args = parser.parse_args()

    cleaned = load_json(args.cleaned)
    trans = load_json(args.translations)
    blocks = trans.get('blocks', {})
    units = trans.get('units', [])
    pages = cleaned['pages']
    source = cleaned.get('source', 'book')
    os.makedirs(PDF_DIR, exist_ok=True)
    shift_crosspage_punct(blocks, units)
    for key in list(blocks):
        value = to_halfwidth_alnum(blocks[key])
        value = normalize_unicode_superscripts(value)
        value = normalize_bare_caret_markers(value)
        value = clean_superscript_dollar_wrappers(value)
        value = convert_bracketed_annotation_numbers(value)
        blocks[key] = value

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
    justify_through_keys = set()
    for unit in units:
        members = unit.get('members', [])
        if len(members) > 1:
            continuation_keys.update(members[1:])
            justify_through_keys.update(members[:-1])

    # 全书统一页面尺寸：按页数取页高众数，再取该高度中最宽的页作为标准画布，
    # 避免页面大小逐页跳动
    mode_height = Counter(p['size_pt'][1] for p in pages).most_common(1)[0][0]
    page_w = max(p['size_pt'][0] for p in pages if abs(p['size_pt'][1] - mode_height) < 0.01)
    page_h = mode_height
    if args.canvas:
        try:
            cw, ch = args.canvas.lower().split('x')
            page_w = float(cw)
            page_h = float(ch)
        except Exception:
            raise SystemExit('--canvas 格式应为 宽x高（pt），例如 499x709')
    margin = int(page_w * MARGIN_RATIO + 0.5)
    left = right = top = bottom = margin
    log(f'统一页面尺寸：{page_w}x{page_h}pt；统一版心边距：上{top} 下{bottom} 左{left} 右{right}（pt，页面宽度 {page_w}pt 的 {MARGIN_RATIO:.0%}）')
    width = page_w - left - right

    chars = set()
    for value in blocks.values():
        chars.update(value or '')
    chars.update(' \u3000\u3001\u3002，。：；？！“”‘’（）·—…、0123456789ivxlcdmIVXLCDM〔〕《》【】缺译文')
    subset_dir = os.path.join(PDF_DIR, '字体子集', source)
    fonts_dir = args.fonts_dir or os.environ.get('PDFTRANSLATOR_FONTS_DIR')
    if not fonts_dir:
        raise SystemExit('未指定字体目录：请用 --fonts-dir 指定，或设置环境变量 PDFTRANSLATOR_FONTS_DIR')
    fonts = convert_fonts(fonts_dir, subset_dir, chars)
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
        pdf_page = doc.new_page(width=page_w, height=page_h)
        writer = pymupdf.TextWriter(pdf_page.rect)
        main_items, notes = build_page_items(page, blocks, continuation_keys, body_size,
                                             continues_to_next=justify_through_keys)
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
            if not main_trunc and not note_trunc:
                laid = True
                used_scale = s
                draw_entries(writer, left, width, main_entries)
                draw_entries(writer, left, width, note_entries)
                break
        if not laid:
            # 常规降档仍溢出时，改用紧凑救援：取消段距与缩进，行距收敛到字号，
            # 逐档缩小直到放下；仅对确实溢出的页面生效。
            rescue_items = []
            for it in main_items:
                st = dict(it['style'])
                st.update({'indent': False, 'before': 0.0, 'after': 0.0})
                rescue_items.append(dict(it, style=st, compact=True, rescue_compact=True))
            for rescue_size in RESCUE_SIZES:
                rescue_scale = rescue_size / body_size
                main_entries, y_main, main_trunc = measure_main(
                    rescue_items, fonts, top, width, page_h, rescue_scale, body_size)
                note_entries, note_trunc = measure_notes(
                    notes, fonts, width, page_h, y_main, rescue_scale, body_size)
                if not main_trunc and not note_trunc:
                    laid = True
                    used_scale = rescue_scale
                    log(f'第 {page_no} 页采用紧凑救援排布，字号降至 {rescue_size}pt')
                    draw_entries(writer, left, width, main_entries)
                    draw_entries(writer, left, width, note_entries)
                    break
        if not laid:
            truncated_pages.append(page_no)
            log(f'警告：第 {page_no} 页字号降至下限 {floor_size}pt 后仍超出页面，已截断')
            draw_entries(writer, left, width, main_entries)
            draw_entries(writer, left, width, note_entries)
        elif used_scale < 1.0 - 1e-9:
            log(f'第 {page_no} 页内容超出页面，字号降至 {round(body_size * used_scale, 1)}pt 排布')

        if page_num_text:
            font = get_cached_font(fonts['SourceHanSerifSC-Regular'])
            nw = font.text_length(page_num_text, PAGE_NUM_SIZE)
            writer.append(
                ((page_w - nw) / 2, page_h - FOOTER_GAP),
                page_num_text,
                font=font,
                fontsize=PAGE_NUM_SIZE,
            )

        writer.write_text(pdf_page)

    out = args.output or os.path.join(PDF_DIR, f'{source}_translated.pdf')
    doc.save(out, garbage=1, deflate=True)
    doc.close()
    log(f'排版完成：{out}，页数 {len(pages)}，缺译文 {missing} 块，'
        f'截断页 {truncated_pages}，文件 {os.path.getsize(out)} 字节')


if __name__ == '__main__':
    main()
