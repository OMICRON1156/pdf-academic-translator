# 收尾脚本：提升残留 tmp 结果、补译缺失块、重新生成翻译汇总
# 用法：python 补译缺失块.py --cleaned 清理JSON --api-base ... --api-key ... --model ...

import argparse
import glob
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import 翻译调用 as tr

WORKSPACE = os.environ.get('PDFTRANSLATOR_WORKSPACE') or os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
OUT_DIR = os.path.join(WORKSPACE, 'output', 'translation')
LOG_DIR = os.path.join(WORKSPACE, 'output', 'logs')


def log(msg):
    os.makedirs(LOG_DIR, exist_ok=True)
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    with open(os.path.join(LOG_DIR, '补译日志.txt'), 'a', encoding='utf-8') as f:
        f.write(line + '\n')
    print(line)


def batch_range(name):
    m = re.search(r'_p(\d+)-(\d+)', name)
    return int(m.group(1)), int(m.group(2))


def expected_map(cleaned, rng):
    pages = cleaned['pages'][rng[0] - 1:rng[1]]
    exp = {}
    for pg in pages:
        for blk in pg['blocks']:
            exp[tr.block_key(pg['page_index'], blk['id'])] = blk
    return exp


def load_final(result_path):
    """优先用 tmp（最终落盘数据），随后删除 tmp。"""
    tmp = result_path + '.tmp'
    if os.path.exists(tmp):
        with open(tmp, encoding='utf-8-sig') as f:
            data = json.load(f)
        os.remove(tmp)
        return data
    with open(result_path, encoding='utf-8-sig') as f:
        return json.load(f)


def save_result(result_path, data):
    tmp = result_path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    for attempt in range(1, 9):
        try:
            os.replace(tmp, result_path)
            return True
        except OSError as e:
            if attempt < 8:
                time.sleep(2 * attempt)
            else:
                log(f'保存失败（保留 tmp）：{e}')
    return False


def fill_missing(cfg, data, expected):
    blocks = data.setdefault('blocks', {})
    empty = sorted(set(
        [k for k in expected if not blocks.get(k)]
        + [k for k, v in blocks.items() if not v and k in expected]
    ))
    if not empty:
        return data, []
    units = [{'key': k, 'label': expected[k]['label'], 'text': expected[k]['text']} for k in empty]
    payload = json.dumps(units, ensure_ascii=False, indent=2)
    prompt = tr.fill_prompt(
        '翻译_普通单元.txt',
        chapter_summaries=cfg['summaries'],
        glossary=cfg['glossary'],
        style_rules=tr.read_prompt('翻译_语言风格.txt'),
        units=payload,
    )
    resp = tr.call_chat(cfg, prompt)
    if not resp['ok']:
        return data, [f'补译调用失败：{resp["error"]}']
    try:
        parsed = tr.extract_json(resp['text'])
    except Exception as e:
        raw = os.path.join(OUT_DIR, '补译_raw.txt')
        with open(raw, 'w', encoding='utf-8') as rf:
            rf.write(resp.get('text', ''))
        return data, [f'补译结果解析失败：{e}']
    trans = parsed.get('translations', {})
    filled = 0
    for k in empty:
        v = trans.get(k)
        if v:
            blocks[k] = v
            filled += 1
    problems = [] if filled == len(empty) else [f'补译后仍缺 {len(empty) - filled} 块']
    return data, problems


def main():
    parser = argparse.ArgumentParser(description='提升 tmp、补译缺失块、重建翻译汇总')
    parser.add_argument('--cleaned', required=True)
    parser.add_argument('--api-base', required=True)
    parser.add_argument('--api-key', required=True)
    parser.add_argument('--model', required=True)
    parser.add_argument('--chapters-json')
    parser.add_argument('--glossary-json')
    parser.add_argument('--max-tokens', type=int, default=32768)
    args = parser.parse_args()

    with open(args.cleaned, encoding='utf-8-sig') as f:
        cleaned = json.load(f)
    summaries = '（分析阶段未提供）'
    glossary = ''
    if args.chapters_json:
        with open(args.chapters_json, encoding='utf-8-sig') as f:
            chapters_data = json.load(f)
        parts = []
        for i, ch in enumerate(chapters_data.get('chapters', []), 1):
            parts.append(f"【第{i}章】{ch.get('title', '')}（起始页码 {ch.get('start_page', '')}）")
            parts.append(ch.get('summary', ''))
        summaries = '\n'.join(parts)
    if args.glossary_json:
        with open(args.glossary_json, encoding='utf-8-sig') as f:
            glossary_data = json.load(f)
        glossary = '\n'.join(f"{t.get('source', '')} => {t.get('target', '')}" for t in glossary_data.get('terms', []))
    cfg = {
        'api_base': args.api_base,
        'api_key': args.api_key,
        'model': args.model,
        'max_tokens': args.max_tokens,
        'summaries': summaries,
        'glossary': glossary,
    }

    book_base = cleaned.get('source', 'book')
    result_files = sorted(
        f for f in glob.glob(os.path.join(OUT_DIR, '*_result.json'))
        if os.path.basename(f).startswith(book_base + '_p')
    )
    all_blocks = {}
    all_units = []
    for path in result_files:
        name = os.path.basename(path).replace('_result.json', '')
        rng = batch_range(name)
        exp = expected_map(cleaned, rng)
        data = load_final(path)
        problems = []
        data, problems = fill_missing(cfg, data, exp)
        failures = list(data.get('failures') or []) + problems
        data['failures'] = failures
        empty = sum(1 for k in exp if not (data.get('blocks') or {}).get(k))
        save_result(path, data)
        status = 'ok' if not failures and empty == 0 else 'partial'
        log(f'[{name}] 补译后状态：{status}，缺失 {empty}，问题 {len(failures)}')
        all_blocks.update(data.get('blocks') or {})
        all_units.extend(data.get('units') or [])

    summary_path = os.path.join(OUT_DIR, f'{book_base}_翻译汇总.json')
    with open(summary_path, 'w', encoding='utf-8') as f:
        json.dump({'blocks': all_blocks, 'units': all_units}, f, ensure_ascii=False, indent=2)
    log(f'翻译汇总已重建：{summary_path}，块数 {len(all_blocks)}，跨页单元 {len(all_units)}')


if __name__ == '__main__':
    main()
