# 分析调用工具
# 输入：标题候选清单、分析正文、API 配置
# 输出：章节结构（JSON/Markdown）、术语表（JSON/Markdown）

import argparse
import json
import os
import re
import time

import requests

WORKSPACE = os.environ.get('PDFTRANSLATOR_WORKSPACE') or os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
PROMPT_DIR = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'prompts'))
ANALYSIS_DIR = os.path.join(WORKSPACE, 'output', 'analysis')
LOG_DIR = os.path.join(WORKSPACE, 'output', 'logs')


def log(msg):
    os.makedirs(LOG_DIR, exist_ok=True)
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    with open(os.path.join(LOG_DIR, '分析日志.txt'), 'a', encoding='utf-8') as f:
        f.write(line + '\n')
    print(line)


def read_prompt(name):
    with open(os.path.join(PROMPT_DIR, name), encoding='utf-8') as f:
        return f.read()


def fill_prompt(name, **kwargs):
    text = read_prompt(name)
    for key, value in kwargs.items():
        text = text.replace('{' + key + '}', value)
    # 临时措施：中转接入点的模型（如 right.codes 的 gemini）无法关闭思维链，推理 token 会计入
    # 输出上限并挤占额度。实测在提示词末尾追加硬性禁令可把推理压到 0 且不影响正文长度。
    # 由调用方通过环境变量开启，未设置时行为与原来完全一致。
    extra = os.environ.get('PDFTRANSLATOR_EXTRA_INSTRUCTION', '').strip()
    if extra:
        text += '\n\n' + extra
    return text


def call_chat(cfg, content):
    endpoint = cfg['api_base'].rstrip('/')
    if not endpoint.endswith('/chat/completions'):
        endpoint += '/chat/completions'
    payload = {
        'model': cfg['model'],
        'messages': [{'role': 'user', 'content': content}],
        'temperature': 0.3,
        'max_tokens': cfg['max_tokens'],
        'stream': False,
        'thinking': {'type': 'disabled'},
        'response_format': {'type': 'json_object'},
    }
    headers = {'Authorization': f"Bearer {cfg['api_key']}", 'Content-Type': 'application/json'}
    try:
        r = requests.post(endpoint, headers=headers, json=payload, timeout=600)
    except Exception as e:
        return {'ok': False, 'error': f'请求异常：{e}'}
    if r.status_code != 200:
        return {'ok': False, 'error': f'HTTP {r.status_code}：{r.text[:300]}'}
    try:
        data = r.json()
    except Exception as e:
        return {'ok': False, 'error': f'响应不是 JSON：{e}'}
    return {
        'ok': True,
        'text': data['choices'][0]['message']['content'],
        'tokens': (data.get('usage') or {}).get('total_tokens'),
    }


def extract_json(text):
    s = (text or '').strip()
    s = re.sub(r'^```(?:json)?\s*', '', s)
    s = re.sub(r'\s*```$', '', s)
    start = s.find('{')
    end = s.rfind('}')
    if start == -1 or end <= start:
        raise ValueError('响应中没有找到 JSON')
    return json.loads(s[start:end + 1])


def extract_term_pairs(text):
    """从（可能被截断的）响应中提取完整词条，按原文去重（保留首次出现）。"""
    terms = []
    seen = set()
    # 逐段尝试解析扁平 JSON 对象，支持值中含转义引号的情况
    for candidate in re.findall(r'\{[^{}]*\}', text or ''):
        try:
            obj = json.loads(candidate)
        except Exception:
            continue
        if not isinstance(obj, dict):
            continue
        src = (obj.get('source') or '').strip()
        tgt = (obj.get('target') or '').strip()
        if not src or not tgt or src in seen:
            continue
        seen.add(src)
        terms.append({'source': src, 'target': tgt})
    return terms


def range_suffix(candidates_path):
    """从标题候选文件名提取页码范围后缀，如 85_94；全书分析返回空串。"""
    name = os.path.basename(candidates_path)
    m = re.search(r'_(\d+_\d+)\.txt$', name)
    return m.group(1) if m else ''


def book_base(candidates_path):
    """从标题候选文件名提取书名前缀，如 red_spears_标题候选_all.txt -> red_spears。"""
    name = os.path.basename(candidates_path)
    m = re.match(r'^(.*)_标题候选_(?:\d+_\d+|all)\.txt$', name)
    return m.group(1) if m else 'book'


def save(path, text):
    with open(path, 'w', encoding='utf-8') as f:
        f.write(text)


def main():
    parser = argparse.ArgumentParser(description='分析调用：章节结构、梗概与术语表')
    parser.add_argument('--candidates', required=True, help='标题候选清单文件')
    parser.add_argument('--full-text', required=True, help='分析正文文件')
    parser.add_argument('--api-base', required=True, help='API 地址')
    parser.add_argument('--api-key', required=True, help='API Key')
    parser.add_argument('--model', required=True, help='模型名称')
    parser.add_argument('--outdir', default=ANALYSIS_DIR, help='输出目录')
    parser.add_argument('--max-tokens', type=int, default=8192, help='单次调用最大输出 token')
    parser.add_argument('--step', choices=['all', 'chapters', 'glossary'], default='all', help='执行哪一步')
    args = parser.parse_args()

    with open(args.candidates, encoding='utf-8') as f:
        candidates = f.read()
    with open(args.full_text, encoding='utf-8') as f:
        full_text = f.read()
    cfg = {
        'api_base': args.api_base,
        'api_key': args.api_key,
        'model': args.model,
        'max_tokens': args.max_tokens,
    }
    os.makedirs(args.outdir, exist_ok=True)
    suffix = range_suffix(args.candidates)
    base = book_base(args.candidates)
    tag = f'_{suffix}' if suffix else ''

    if args.step in ('all', 'chapters'):
        log(f'开始第一次分析调用（章节结构与梗概），模型 {args.model}')
        prompt1 = fill_prompt('分析_章节与梗概.txt', candidates=candidates, full_text=full_text)
        resp1 = call_chat(cfg, prompt1)
        if not resp1['ok']:
            raise SystemExit(f'章节分析失败：{resp1["error"]}')
        parsed1 = extract_json(resp1['text'])
        log(f'章节分析完成，token：{resp1["tokens"]}')

        save(os.path.join(args.outdir, f'{base}_章节结构{tag}.json'), json.dumps(parsed1, ensure_ascii=False, indent=2))
        md_lines = ['# 章节结构', '']
        for i, ch in enumerate(parsed1.get('chapters', []), 1):
            md_lines.append(f"## {i}. {ch.get('title', '')}（起始页码 {ch.get('start_page', '')}）")
            md_lines.append('')
            md_lines.append(ch.get('summary', ''))
            md_lines.append('')
        save(os.path.join(args.outdir, f'{base}_章节结构{tag}.md'), '\n'.join(md_lines))
        print('章节结构：', os.path.join(args.outdir, f'{base}_章节结构{tag}.json'))

    if args.step in ('all', 'glossary'):
        log('开始第二次分析调用（术语表）')
        prompt2 = fill_prompt('分析_术语表.txt', full_text=full_text)
        glossary_cfg = dict(cfg)
        glossary_cfg['max_tokens'] = max(8192, cfg['max_tokens'])
        # 默认仍是 8192（避免模型超长重复循环，截断由本地提取去重兜底）；若调用方显式提高了
        # --max-tokens，则沿用该上限——带思维链的模型会把推理 token 计入上限，8192 会被推理吃光、
        # 正文为空，此时必须给推理留出空间。
        parsed2 = None
        last_raw = ''
        for attempt in (1, 2):
            resp2 = call_chat(glossary_cfg, prompt2)
            if not resp2['ok']:
                raise SystemExit(f'术语表分析失败：{resp2["error"]}')
            last_raw = resp2['text']
            try:
                parsed2 = extract_json(resp2['text'])
                break
            except ValueError as e:
                log(f'术语表结果解析失败（第 {attempt} 次）：{e}')
                save(os.path.join(args.outdir, f'{base}_术语表_raw_{attempt}.txt'), resp2['text'])
                if attempt == 1:
                    prompt2 += '\n\n上次输出不是合法 JSON，请只输出 JSON；术语数量不得超过 250 条，宁缺毋滥，不要超出上限。'
        if parsed2 is None:
            log('术语表两次调用均未返回完整 JSON，改用本地修复：从原始响应提取完整词条并去重')
            parsed2 = {'terms': extract_term_pairs(last_raw)}
        log(f'术语表分析完成，token：{resp2["tokens"]}')

        terms = parsed2.get('terms', [])
        seen = set()
        deduped = []
        for t in terms:
            src = (t.get('source') or '').strip()
            tgt = (t.get('target') or '').strip()
            if src and tgt and src not in seen:
                seen.add(src)
                deduped.append({'source': src, 'target': tgt})
        terms = deduped
        if len(terms) > 250:
            log(f'术语表超出 250 条上限（实际 {len(terms)}），已截断保留前 250 条')
            terms = terms[:250]
            parsed2['terms'] = terms
        save(os.path.join(args.outdir, f'{base}_术语表{tag}.json'), json.dumps(parsed2, ensure_ascii=False, indent=2))
        md_lines = ['# 术语表', '', '| 原文 | 建议译文 |', '| --- | --- |']
        for term in terms:
            md_lines.append(f"| {term.get('source', '')} | {term.get('target', '')} |")
        save(os.path.join(args.outdir, f'{base}_术语表{tag}.md'), '\n'.join(md_lines))
        print('术语表：', os.path.join(args.outdir, f'{base}_术语表{tag}.json'))


if __name__ == '__main__':
    main()
