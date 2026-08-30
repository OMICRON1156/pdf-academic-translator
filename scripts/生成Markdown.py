# 生成 Markdown 脚本
# 输入：清理后的总 JSON
# 输出：可读 Markdown（页码标记 + 标题与正文）

import argparse
import json


def main():
    parser = argparse.ArgumentParser(description='从清理后的 JSON 生成可读 Markdown')
    parser.add_argument('--input', required=True, help='清理后的总 JSON')
    parser.add_argument('--output', required=True, help='Markdown 输出路径')
    args = parser.parse_args()

    with open(args.input, encoding='utf-8-sig') as f:
        data = json.load(f)

    lines = []
    for page in data['pages']:
        marker = page.get('printed_page') or str(page['page_index'] + 1)
        lines.append('')
        lines.append(f'〔{marker}〕')
        lines.append('')
        for blk in page['blocks']:
            label = blk['label']
            text = blk['text']
            if label == 'doc_title':
                lines.append(f'# {text}')
            elif label == 'paragraph_title':
                lines.append(f'## {text}')
            else:
                lines.append(text)
            lines.append('')

    with open(args.output, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines))
    print('Markdown 已生成：', args.output)


if __name__ == '__main__':
    main()
