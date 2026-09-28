# 翻译调用工具
# 功能：读取清理后的批次 JSON，构建翻译单元，调用 OpenAI 兼容 API 完成翻译，
#       校验跨页单元回拆结果，实时落盘，并汇总失败项。
#
# 用法：
#   单批：python 翻译调用.py --batch 批次文件 --api-base 地址 --api-key Key --model 模型
#   整批目录：python 翻译调用.py --dir 批次目录 --api-base 地址 --api-key Key --model 模型 [--book 书名前缀]
#   本地验证（不调用 API）：python 翻译调用.py --dir 批次目录 --dry-run [--book 书名前缀]

import argparse
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

SENTENCE_END = set('.!?\u3002\uFF01\uFF1F')
PROMPT_DIR = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'prompts'))
WORKSPACE = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
LOG_DIR = os.path.join(WORKSPACE, 'output', 'logs')
OUT_DIR = os.path.join(WORKSPACE, 'output', 'translation')


def log(msg):
    os.makedirs(LOG_DIR, exist_ok=True)
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    with open(os.path.join(LOG_DIR, '翻译日志.txt'), 'a', encoding='utf-8') as f:
        f.write(line + '\n')
    print(line)


def block_key(page_index, block_id):
    return f"p{page_index + 1:03d}_b{block_id}"


def load_json(path):
    with open(path, encoding='utf-8-sig') as f:
        return json.load(f)


def read_prompt(name):
    with open(os.path.join(PROMPT_DIR, name), encoding='utf-8') as f:
        return f.read()


def fill_prompt(name, **kwargs):
    text = read_prompt(name)
    for key, value in kwargs.items():
        text = text.replace('{' + key + '}', value)
    return text


def is_sentence_final(text):
    s = (text or '').strip()
    s = re.sub(r'[\u201d\u2019\)\]}"\u300b]+$', '', s).rstrip()
    return bool(s) and s[-1] in SENTENCE_END


def join_texts(a, b):
    a = (a or '').strip()
    b = (b or '').strip()
    if not a:
        return b
    if a.endswith('-'):
        return a[:-1] + b
    return a + ' ' + b


def build_items(pages):
    items = []
    for page in pages:
        page_no = page['page_index'] + 1
        for blk in page['blocks']:
            items.append({
                'members': [{
                    'key': block_key(page['page_index'], blk['id']),
                    'page': page_no,
                    'label': blk['label'],
                    'text': blk['text'],
                }],
                'text': blk['text'],
            })
    return items


def boundary_info(pages, force_min_len):
    info = []
    for i in range(len(pages) - 1):
        a = pages[i]
        b = pages[i + 1]
        ta = [blk for blk in a['blocks'] if blk['label'] == 'text']
        tb = [blk for blk in b['blocks'] if blk['label'] == 'text']
        if not ta or not tb:
            info.append(None)
            continue
        last = ta[-1]
        first = tb[0]
        info.append({
            'page_a': a['page_index'] + 1,
            'block_a': last['id'],
            'page_b': b['page_index'] + 1,
            'block_b': first['id'],
            'text_a': last['text'],
            'text_b': first['text'],
            'forced': not is_sentence_final(last['text']) and len(last['text']) >= force_min_len,
        })
    return info


def apply_merges(items, info, judged):
    merged_count = 0
    for pair in info:
        if pair is None:
            continue
        same = pair['forced'] or judged.get((pair['page_a'], pair['block_a'], pair['page_b'], pair['block_b']), False)
        if not same:
            continue
        key_a = block_key(pair['page_a'] - 1, pair['block_a'])
        key_b = block_key(pair['page_b'] - 1, pair['block_b'])
        idx_a = next((i for i, it in enumerate(items) if it['members'][-1]['key'] == key_a), None)
        idx_b = next((i for i, it in enumerate(items) if it['members'][0]['key'] == key_b), None)
        if idx_a is None or idx_b is None or idx_a >= idx_b:
            continue
        item_b = items.pop(idx_b)
        items[idx_a]['members'] = items[idx_a]['members'] + item_b['members']
        items[idx_a]['text'] = join_texts(items[idx_a]['text'], item_b['text'])
        merged_count += 1
    return merged_count


def extract_json(text):
    s = (text or '').strip()
    s = re.sub(r'^```(?:json)?\s*', '', s)
    s = re.sub(r'\s*```$', '', s)
    start = s.find('{')
    end = s.rfind('}')
    if start == -1 or end <= start:
        raise ValueError('响应中没有找到 JSON')
    return json.loads(s[start:end + 1])


def norm(s):
    return re.sub(r'\s+', '', s or '')


def split_by_ratio(full, texts):
    """按各成员原文字符数比例切分完整译文，保证片段拼接后等于 full。"""
    if len(texts) <= 1:
        return [full]
    total_w = sum(len(t) for t in texts)
    total_len = len(full)
    exact = [total_len * len(t) / total_w for t in texts]
    floors = [int(x) for x in exact]
    remainder = total_len - sum(floors)
    order = sorted(range(len(exact)), key=lambda i: exact[i] - floors[i], reverse=True)
    counts = floors[:]
    for i in order[:remainder]:
        counts[i] += 1
    parts = []
    cut = 0
    for c in counts:
        parts.append(full[cut:cut + c])
        cut += c
    return parts


def call_chat(cfg, content):
    try:
        import requests
    except ImportError:
        return {'ok': False, 'error': '未安装 requests'}
    endpoint = cfg['api_base'].rstrip('/')
    if not endpoint.endswith('/chat/completions'):
        endpoint += '/chat/completions'
    payload = {
        'model': cfg['model'],
        'messages': [{'role': 'user', 'content': content}],
        **({'temperature': 0.3} if not cfg['model'].startswith('gpt-6') else {}),
        ('max_completion_tokens' if cfg['model'].startswith('gpt-6') else 'max_tokens'): cfg['max_tokens'],
        'stream': False,
        **({'thinking': {'type': 'disabled'}} if 'api.deepseek.com' in cfg['api_base'] else {}),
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
    usage = (data.get('usage') or {}).get('total_tokens')
    try:
        content_text = data['choices'][0]['message']['content']
        finish = data['choices'][0].get('finish_reason')
    except Exception as e:
        return {'ok': False, 'error': f'响应结构异常：{e}'}
    return {'ok': True, 'text': content_text, 'finish': finish, 'tokens': usage}


def check_repetition(translations):
    counts = {}
    for value in translations.values():
        v = norm(value)
        if len(v) > 10:
            counts[v] = counts.get(v, 0) + 1
    repeated = [v for v, c in counts.items() if c >= 3]
    return repeated


def persist_batch(batch_name, blocks, failures, progress_msg, units=None):
    os.makedirs(OUT_DIR, exist_ok=True)
    result_path = os.path.join(OUT_DIR, f'{batch_name}_result.json')
    tmp = result_path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump({'batch': batch_name, 'blocks': blocks, 'failures': failures, 'units': units or []}, f, ensure_ascii=False, indent=2)
    # OneDrive/杀毒软件可能短暂占用目标文件导致 os.replace 失败，重试几次；
    # 仍失败则保留 tmp 文件（内含完整数据），由收尾阶段提升为正式结果。
    replaced = False
    for attempt in range(1, 9):
        try:
            os.replace(tmp, result_path)
            replaced = True
            break
        except OSError as e:
            if attempt < 8:
                time.sleep(2 * attempt)
            else:
                log(f'[{batch_name}] 结果文件替换失败（保留 tmp）：{e}')
    if replaced:
        progress_path = os.path.join(OUT_DIR, f'{batch_name}_progress.jsonl')
        with open(progress_path, 'a', encoding='utf-8') as f:
            f.write(json.dumps({'time': time.strftime('%Y-%m-%d %H:%M:%S'), 'msg': progress_msg}, ensure_ascii=False) + '\n')
    return result_path


def translate_batch(batch_path, cfg, dry_run=False):
    data = load_json(batch_path)
    pages = data['pages']
    batch_name = os.path.splitext(os.path.basename(batch_path))[0]

    items = build_items(pages)
    info = boundary_info(pages, cfg['force_min_len'])
    ask_pairs = [p for p in info if p is not None and not p['forced']]
    forced = sum(1 for p in info if p is not None and p['forced'])
    judged = {}

    log(f'[{batch_name}] 单元数：{len(items)}，边界对数：{len(info)}，强制合并：{forced}，待判断：{len(ask_pairs)}')

    if ask_pairs and not dry_run:
        boundary_payload = json.dumps(ask_pairs, ensure_ascii=False, indent=2)
        prompt = fill_prompt('翻译_跨页判断.txt', boundary_pairs=boundary_payload)
        resp = call_chat(cfg, prompt)
        if not resp['ok']:
            log(f'[{batch_name}] 跨页判断调用失败：{resp["error"]}')
            return {'batch': batch_name, 'status': 'failed', 'blocks': {}, 'failures': [f'跨页判断：{resp["error"]}']}
        try:
            parsed = extract_json(resp['text'])
            for pair in parsed.get('pairs', []):
                judged[(pair['page_a'], pair['block_a'], pair['page_b'], pair['block_b'])] = pair.get('same_paragraph', False)
        except Exception as e:
            log(f'[{batch_name}] 跨页判断结果解析失败：{e}')
            return {'batch': batch_name, 'status': 'failed', 'blocks': {}, 'failures': [f'跨页判断解析：{e}']}

    merged_count = apply_merges(items, info, judged)
    normal_units = [it for it in items if len(it['members']) == 1]
    merged_units = [it for it in items if len(it['members']) > 1]
    log(f'[{batch_name}] 合并后：普通单元 {len(normal_units)}，跨页单元 {len(merged_units)}')

    blocks = {}
    failures = []
    units = []

    if not dry_run:
        if normal_units:
            all_normal_translations = {}
            chunk_size = 24
            for offset in range(0, len(normal_units), chunk_size):
                normal_chunk = normal_units[offset:offset + chunk_size]
                units_payload = json.dumps([{'key': it['members'][0]['key'], 'label': it['members'][0]['label'], 'text': it['text']} for it in normal_chunk], ensure_ascii=False, indent=2)
                prompt = fill_prompt(
                    '翻译_普通单元.txt',
                    chapter_summaries=cfg['summaries'],
                    glossary=cfg['glossary'],
                    style_rules=read_prompt('翻译_语言风格.txt'),
                    units=units_payload,
                )
                ok, trans = False, {}
                for attempt in (1, 2):
                    resp = call_chat(cfg, prompt)
                    if not resp['ok']:
                        log(f'[{batch_name}] 普通单元分组 {offset // chunk_size + 1} 调用失败：{resp["error"]}')
                        if attempt == 2:
                            failures.append(f'普通单元分组 {offset // chunk_size + 1}：{resp["error"]}')
                        else:
                            time.sleep(3)
                        continue
                    try:
                        parsed = extract_json(resp['text'])
                        trans = parsed.get('translations', {})
                        ok = True
                        break
                    except Exception as e:
                        log(f'[{batch_name}] 普通单元分组 {offset // chunk_size + 1} 结果解析失败：{e}')
                        raw_path = os.path.join(OUT_DIR, f'{batch_name}_普通_raw_{offset // chunk_size + 1}.txt')
                        with open(raw_path, 'w', encoding='utf-8') as rf:
                            rf.write(resp.get('text', ''))
                        log(f'[{batch_name}] 普通单元原始响应已保存：{raw_path}（finish={resp.get("finish")}，tokens={resp.get("tokens")}）')
                        if attempt == 1:
                            prompt += '\n\n上次输出不是完整的 JSON，请补全并只输出一个完整的 JSON 对象。'
                        else:
                            failures.append(f'普通单元分组 {offset // chunk_size + 1} 解析：{e}')
                if ok:
                    if resp.get('finish') == 'length':
                        failures.append(f'普通单元分组 {offset // chunk_size + 1}：达到输出上限')
                    all_normal_translations.update(trans)
                    chunk_missing = [it['members'][0]['key'] for it in normal_chunk if not trans.get(it['members'][0]['key'])]
                    if chunk_missing:
                        failures.append(f'普通单元分组 {offset // chunk_size + 1}：缺少 {len(chunk_missing)} 个块')
                    for it in normal_chunk:
                        key = it['members'][0]['key']
                        blocks[key] = trans.get(key, '')
                    repeated = check_repetition(trans)
                    if repeated:
                        failures.append(f'普通单元分组 {offset // chunk_size + 1}：检测到重复输出')
                persist_batch(batch_name, blocks, failures, f'普通单元分组 {offset // chunk_size + 1} 调用完成')
            repeated = check_repetition(all_normal_translations)
            if repeated:
                failures.append('普通单元：检测到重复输出')

        if merged_units:
            crosspage_translations = {}
            chunk_size = 8
            for offset in range(0, len(merged_units), chunk_size):
                merged_chunk = merged_units[offset:offset + chunk_size]
                units_payload = json.dumps([
                    {'unit_id': f'u{i}', 'members': [{'key': m['key'], 'page': m['page']} for m in it['members']], 'full_text': it['text']}
                    for i, it in enumerate(merged_chunk)
                ], ensure_ascii=False, indent=2)
                prompt = fill_prompt(
                    '翻译_跨页单元.txt',
                    chapter_summaries=cfg['summaries'],
                    glossary=cfg['glossary'],
                    style_rules=read_prompt('翻译_语言风格.txt'),
                    units=units_payload,
                )
                ok, parsed = False, None
                for attempt in (1, 2):
                    resp = call_chat(cfg, prompt)
                    if not resp['ok']:
                        log(f'[{batch_name}] 跨页单元分组 {offset // chunk_size + 1} 调用失败：{resp["error"]}')
                        if attempt == 2:
                            failures.append(f'跨页单元分组 {offset // chunk_size + 1}：{resp["error"]}')
                        else:
                            time.sleep(3)
                        continue
                    try:
                        parsed = extract_json(resp['text'])
                        ok = True
                        break
                    except Exception as e:
                        log(f'[{batch_name}] 跨页单元分组 {offset // chunk_size + 1} 解析失败：{e}')
                        raw_path = os.path.join(OUT_DIR, f'{batch_name}_跨页_raw_{offset // chunk_size + 1}.txt')
                        with open(raw_path, 'w', encoding='utf-8') as rf:
                            rf.write(resp.get('text', ''))
                        log(f'[{batch_name}] 跨页单元原始响应已保存：{raw_path}（finish={resp.get("finish")}，tokens={resp.get("tokens")}）')
                        if attempt == 1:
                            prompt += '\n\n上次输出不是合法 JSON，请只输出一个完整 JSON 对象。'
                        else:
                            failures.append(f'跨页单元分组 {offset // chunk_size + 1} 解析：{e}')
                if ok:
                    if resp.get('finish') == 'length':
                        failures.append(f'跨页单元分组 {offset // chunk_size + 1}：达到输出上限')
                    by_id = {unit.get('unit_id'): unit for unit in parsed.get('units', [])}
                    for i, it in enumerate(merged_chunk):
                        uid = f'u{i}'
                        unit = by_id.get(uid)
                        if not unit or not unit.get('full'):
                            failures.append(f'跨页单元 {offset + i}：模型未返回完整译文')
                            continue
                        full = unit['full']
                        crosspage_translations[f'{offset + i}'] = full
                        texts = [m.get('text', '') for m in it['members']]
                        parts = split_by_ratio(full, texts)
                        for member, part in zip(it['members'], parts):
                            blocks[member['key']] = part
                        units.append({'members': [m['key'] for m in it['members']]})
                    repeated = check_repetition({f'{offset + i}': unit.get('full', '') for i, unit in enumerate(parsed.get('units', []))})
                    if repeated:
                        failures.append(f'跨页单元分组 {offset // chunk_size + 1}：检测到重复输出')
                persist_batch(batch_name, blocks, failures, f'跨页单元分组 {offset // chunk_size + 1} 调用完成')
            repeated = check_repetition(crosspage_translations)
            if repeated:
                failures.append('跨页单元：检测到重复输出')

        expected = [m['key'] for it in items for m in it['members']]
        missing = [k for k in expected if not blocks.get(k)]
        if missing:
            failures.append(f'共缺 {len(missing)} 个块的译文')
        status = 'ok' if not failures else 'partial'
        result_path = persist_batch(batch_name, blocks, failures, f'批次完成，状态：{status}', units=units)
        log(f'[{batch_name}] 完成，状态：{status}，失败项：{len(failures)}，结果：{result_path}')
        return {'batch': batch_name, 'status': status, 'blocks': blocks, 'failures': failures, 'units': units}

    # dry-run 输出
    print(f'--- {batch_name} dry-run ---')
    print('普通单元示例：', json.dumps([{'key': it['members'][0]['key'], 'label': it['members'][0]['label'], 'text': it['text'][:40]} for it in normal_units[:3]], ensure_ascii=False))
    print('跨页单元示例：', json.dumps([{'unit_id': f'u{i}', 'members': [m['key'] for m in it['members']], 'text': it['text'][:60]} for i, it in enumerate(merged_units[:3])], ensure_ascii=False))
    print('待判断边界对数：', len(ask_pairs))
    if ask_pairs:
        bp = json.dumps(ask_pairs[:2], ensure_ascii=False, indent=2)
        prompt = fill_prompt('翻译_跨页判断.txt', boundary_pairs=bp)
        print('跨页判断提示词片段：', prompt[:200].replace('\n', '|'))
    normal_prompt = fill_prompt(
        '翻译_普通单元.txt',
        chapter_summaries=cfg['summaries'],
        glossary=cfg['glossary'],
        style_rules=read_prompt('翻译_语言风格.txt'),
        units='[{"key":"p001_b3","label":"text","text":"..."}]',
    )
    leftovers = [k for k in ('chapter_summaries', 'glossary', 'style_rules', 'units', 'boundary_pairs') if ('{' + k + '}') in normal_prompt]
    print('普通单元提示词含风格指南：', '中文语言风格指南' in normal_prompt, '未替换占位符：', leftovers)
    return {'batch': batch_name, 'status': 'dry-run', 'blocks': blocks, 'failures': failures}


def main():
    parser = argparse.ArgumentParser(description='翻译调用工具')
    parser.add_argument('--batch', help='单个批次 JSON')
    parser.add_argument('--dir', help='批次目录（处理全部批次）')
    parser.add_argument('--api-base', help='API 地址')
    parser.add_argument('--api-key', help='API Key')
    parser.add_argument('--model', help='模型名称')
    parser.add_argument('--workers', type=int, default=5, help='并发数，默认 5')
    parser.add_argument('--max-tokens', type=int, default=32768, help='单次调用最大输出 token')
    parser.add_argument('--force-min-len', type=int, default=60, help='强制合并的最小正文字符数')
    parser.add_argument('--summaries', default='（分析阶段未提供）', help='章节梗概文本')
    parser.add_argument('--glossary', default='（分析阶段未提供）', help='术语表文本')
    parser.add_argument('--chapters-json', help='分析产出的章节结构 JSON（〔书名〕_章节结构.json）')
    parser.add_argument('--glossary-json', help='分析产出的术语表 JSON（〔书名〕_术语表.json）')
    parser.add_argument('--dry-run', action='store_true', help='本地验证，不调用 API')
    parser.add_argument('--book', help='书名前缀（配合 --dir 时只处理该书的批次文件）')
    args = parser.parse_args()

    if args.dry_run and not args.batch and not args.dir:
        parser.error('--dry-run 需要 --batch 或 --dir')
    if not args.dry_run and not (args.api_base and args.api_key and args.model):
        parser.error('调用 API 需要 --api-base、--api-key、--model')

    batch_files = []
    if args.batch:
        batch_files = [args.batch]
    elif args.dir:
        batch_files = sorted(
            os.path.join(args.dir, f)
            for f in os.listdir(args.dir)
            if f.endswith('.json') and not f.endswith('_result.json')
        )
        if args.book:
            batch_files = [f for f in batch_files if os.path.basename(f).startswith(args.book + '_p')]
    if not batch_files:
        raise SystemExit('没有找到批次文件')

    summaries = args.summaries
    glossary = args.glossary
    if args.chapters_json:
        chapters_data = load_json(args.chapters_json)
        parts = []
        for i, ch in enumerate(chapters_data.get('chapters', []), 1):
            parts.append(f"【第{i}章】{ch.get('title', '')}（起始页码 {ch.get('start_page', '')}）")
            parts.append(ch.get('summary', ''))
        summaries = '\n'.join(parts) or summaries
    if args.glossary_json:
        glossary_data = load_json(args.glossary_json)
        glossary = '\n'.join(f"{t.get('source', '')} => {t.get('target', '')}" for t in glossary_data.get('terms', [])) or glossary

    cfg = {
        'api_base': args.api_base,
        'api_key': args.api_key,
        'model': args.model,
        'max_tokens': args.max_tokens,
        'summaries': summaries,
        'glossary': glossary,
        'force_min_len': args.force_min_len,
    }

    if args.dry_run:
        for path in batch_files:
            translate_batch(path, cfg, dry_run=True)
        return

    os.makedirs(OUT_DIR, exist_ok=True)
    results = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(translate_batch, path, cfg): path for path in batch_files}
        for future in as_completed(futures):
            results.append(future.result())

    summary = {'success': [], 'partial': [], 'failed': []}
    all_blocks = {}
    all_units = []
    for r in results:
        all_blocks.update(r['blocks'])
        all_units.extend(r.get('units', []))
        status_key = {'ok': 'success', 'partial': 'partial'}.get(r['status'], 'failed')
        summary[status_key].append(r['batch'])
    first_name = os.path.basename(batch_files[0])
    m = re.match(r'^(.*)_p\d+', first_name)
    book_base = m.group(1) if m else 'book'
    summary_path = os.path.join(OUT_DIR, f'{book_base}_翻译汇总.json')
    with open(summary_path, 'w', encoding='utf-8') as f:
        json.dump({'summary': summary, 'blocks': all_blocks, 'units': all_units}, f, ensure_ascii=False, indent=2)
    log(f'翻译汇总：成功 {len(summary["success"])}，部分完成 {len(summary["partial"])}，失败 {len(summary["failed"])}')
    print('汇总文件：', summary_path)


if __name__ == '__main__':
    main()
