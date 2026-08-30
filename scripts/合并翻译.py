# 合并翻译脚本
# 输入：各批次翻译结果（output/translation/*_result.json）与清理后的总 JSON
# 输出：全文校对用 Markdown（纯译文、区分标题与正文、不含脚注、页码标识符分页）

import argparse
import glob
import json
import os


def load_json(path):
    with open(path, encoding='utf-8-sig') as f:
        return json.load(f)


def block_key(page_index, block_id):
    return f"p{page_index + 1:03d}_b{block_id}"


def main():
    parser = argparse.ArgumentParser(description='合并各批次翻译结果生成校对 Markdown')
    parser.add_argument('--cleaned', required=True, help='清理后的总 JSON')
    parser.add_argument('--dir', help='翻译结果目录（默认 output/translation）')
    parser.add_argument('--output', help='校对稿输出路径')
    args = parser.parse_args()

    workspace = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
    results_dir = args.dir or os.path.join(workspace, 'output', 'translation')
    cleaned = load_json(args.cleaned)
    source = cleaned.get('source', 'book')
    # 只合并当前书名的批次结果，与补译缺失块.py 的过滤行为一致，防止多本书结果混用
    result_files = sorted(
        f for f in glob.glob(os.path.join(results_dir, '*_result.json'))
        if os.path.basename(f).startswith(source + '_p')
    )
    if not result_files:
        raise SystemExit('没有找到翻译结果文件')

    blocks = {}
    failures = {}
    for path in result_files:
        data = load_json(path)
        for key, value in data.get('blocks', {}).items():
            if key in blocks and blocks[key] != value:
                print(f'警告：块 {key} 在多个批次中出现且译文不同')
            blocks[key] = value
        for item in data.get('failures', []):
            failures.setdefault(os.path.basename(path), []).append(item)

    pages = cleaned['pages']

    missing_all = []
    lines = []
    for page in pages:
        marker = page.get('printed_page') or str(page['page_index'] + 1)
        lines.append('')
        lines.append(f'〔{marker}〕')
        lines.append('')
        for blk in page['blocks']:
            key = block_key(page['page_index'], blk['id'])
            label = blk['label']
            text = blocks.get(key, '')
            if not text:
                missing_all.append(key)
            if label == 'footnote':
                continue
            if not text:
                text = '【缺译文】'
            if label == 'doc_title':
                lines.append(f'# {text}')
            elif label == 'paragraph_title':
                lines.append(f'## {text}')
            else:
                lines.append(text)
            lines.append('')

    out = args.output or os.path.join(results_dir, f'{source}_校对.md')
    with open(out, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines))

    print('校对稿：', out)
    print('缺失译文块数：', len(missing_all), '示例：', missing_all[:20])
    print('失败项：', failures if failures else '无')


if __name__ == '__main__':
    main()
