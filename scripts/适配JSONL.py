# 适配 JSONL 脚本
# 输入：识别调用脚本产出的 JSONL（--input 单个合并文件，或 --dir 多段目录；--book 书名前缀时只处理该书的识别分段）
# 输出：网页版 PaddleOCR JSON 结构（顶层数组，一页一项：prunedResult、markdown），
#       供清理JSON.py 直接使用

import argparse
import json
import os


def collect_files(args):
    if args.input:
        return [args.input]
    if args.dir:
        files = [
            os.path.join(args.dir, n)
            for n in sorted(os.listdir(args.dir))
            if n.endswith('.jsonl') and '识别原始_分段' in n
            and (not args.book or n.startswith(args.book + '_识别原始_分段'))
        ]
        if not files:
            raise SystemExit('目录中未找到 *识别原始_分段*.jsonl 文件')
        return files
    raise SystemExit('必须提供 --input 或 --dir')


def main():
    parser = argparse.ArgumentParser(description='JSONL 转网页版 JSON 结构')
    parser.add_argument('--input', help='合并后的 JSONL 文件')
    parser.add_argument('--dir', help='多段 JSONL 所在目录（自动按文件名排序）')
    parser.add_argument('--book', help='书名前缀（配合 --dir 时只处理该书的识别分段）')
    parser.add_argument('--output', required=True, help='输出网页版 JSON 路径')
    args = parser.parse_args()

    pages = []
    for path in collect_files(args):
        with open(path, encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                obj = json.loads(line)
                for page in obj.get('result', {}).get('layoutParsingResults', []):
                    pages.append({
                        'prunedResult': page.get('prunedResult'),
                        'markdown': page.get('markdown'),
                    })
    with open(args.output, 'w', encoding='utf-8') as f:
        json.dump(pages, f, ensure_ascii=False)
    print(f'转换完成：共{len(pages)}页，输出：{args.output}')


if __name__ == '__main__':
    main()
