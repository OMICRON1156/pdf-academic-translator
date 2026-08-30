# 切分批次脚本
# 输入：清理后的总 JSON
# 输出：按固定页数切分的批次文件（默认 20 页/批）；可指定页码范围
#       只切出范围内的批次（页码范围按 PDF 文件页码，1 起）

import argparse
import json
import os


def main():
    parser = argparse.ArgumentParser(description='按固定页数切分批次')
    parser.add_argument('--input', required=True, help='清理后的总 JSON')
    parser.add_argument('--pages', type=int, default=20, help='每批页数')
    parser.add_argument('--range', help='页码范围，如 85-94（PDF 文件页码，1 起）；不填则全书')
    parser.add_argument('--outdir', required=True, help='批次输出目录')
    args = parser.parse_args()

    if args.pages <= 0:
        raise SystemExit('每批页数必须为正整数')

    with open(args.input, encoding='utf-8-sig') as f:
        data = json.load(f)
    pages = data['pages']
    os.makedirs(args.outdir, exist_ok=True)
    base = data.get('source', 'book')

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

    batch_count = (len(pages) + args.pages - 1) // args.pages
    total = 0
    for i in range(batch_count):
        chunk = pages[i * args.pages:(i + 1) * args.pages]
        start = chunk[0]['page_index'] + 1
        end = chunk[-1]['page_index'] + 1
        name = f'{base}_p{start:03d}-{end:03d}.json'
        with open(os.path.join(args.outdir, name), 'w', encoding='utf-8') as f:
            json.dump({'source': base, 'page_count': len(chunk), 'pages': chunk}, f, ensure_ascii=False, indent=2)
        total += len(chunk)
        print(name, '页数：', len(chunk))
    print('批次总数：', batch_count, '合计页数：', total)


if __name__ == '__main__':
    main()
