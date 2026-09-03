# -*- coding: utf-8 -*-
"""通用排版回填合并：指定页之前用翻译汇总，之后用清理 JSON 的原文识别文本。"""
import argparse
import json


def block_key(page_index, block_id):
    return 'p%03d_b%s' % (page_index + 1, block_id)


def main():
    parser = argparse.ArgumentParser(description='合并译文与原文识别块供排版')
    parser.add_argument('--cleaned', required=True, help='清理后的总 JSON')
    parser.add_argument('--summary', required=True, help='翻译汇总 JSON（blocks/units）')
    parser.add_argument('--output', required=True, help='排版回填 JSON 输出')
    parser.add_argument('--until', type=int, required=True,
                        help='此 PDF 页码（含）之前用译文，之后用原文识别文本')
    args = parser.parse_args()

    with open(args.cleaned, encoding='utf-8-sig') as f:
        cleaned = json.load(f)
    with open(args.summary, encoding='utf-8-sig') as f:
        summary = json.load(f)
    translated = summary.get('blocks', {})
    units = summary.get('units', [])

    blocks = {}
    missing = []
    translated_used = 0
    original_used = 0
    for page in cleaned['pages']:
        idx = page['page_index']
        for blk in page['blocks']:
            key = block_key(idx, blk['id'])
            if idx < args.until:
                value = (translated.get(key) or '').strip()
                if not value:
                    missing.append(key)
                blocks[key] = value
                translated_used += 1
            else:
                blocks[key] = blk['text']
                original_used += 1

    if missing:
        raise SystemExit('仍有缺失译文：%s' % missing[:20])

    with open(args.output, 'w', encoding='utf-8') as f:
        json.dump({'blocks': blocks, 'units': units}, f, ensure_ascii=False, indent=2)
    print('排版回填 JSON 已生成：', args.output)
    print('译文块：', translated_used, '；原文块：', original_used, '；跨页单元：', len(units))


if __name__ == '__main__':
    main()
