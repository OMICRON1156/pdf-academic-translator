# 合并 JSON 脚本
# 输入：多个清理后的精简 JSON（多段上传时）
# 输出：按段序和页序合并的总 JSON

import argparse
import json
import os


def load(path):
    with open(path, encoding='utf-8-sig') as f:
        return json.load(f)


def main():
    parser = argparse.ArgumentParser(description='合并多个清理后的精简 JSON')
    parser.add_argument('--files', nargs='+', required=True, help='清理后的 JSON，按段序排列')
    parser.add_argument('--output', required=True, help='合并后的总 JSON 路径')
    parser.add_argument('--source', help='书名（默认取第一个文件名）')
    args = parser.parse_args()

    merged_pages = []
    for path in args.files:
        data = load(path)
        for page in data.get('pages', []):
            page = dict(page)
            page['page_index'] = len(merged_pages)
            merged_pages.append(page)

    source = args.source or os.path.splitext(os.path.basename(args.files[0]))[0].replace('_cleaned', '')
    result = {
        'source': source,
        'page_count': len(merged_pages),
        'pages': merged_pages,
    }
    with open(args.output, 'w', encoding='utf-8') as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print('合并完成：', args.output, '总页数：', len(merged_pages))


if __name__ == '__main__':
    main()
