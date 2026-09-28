# 识别调用脚本
# 输入：原 PDF 路径、AI Studio 访问令牌
# 输出：逐段识别 JSONL 保存到 output/raw，并合并为全书 JSONL
# 流程：本地切分页码范围（默认每段 20 页）→ 逐段调用官方 API（PaddleOCR-VL-1.6）→
#       轮询取回 JSONL 落盘 → 全部完成后按段序合并
# 失败处理：每段自动重试两次（共三次尝试），仍失败则停止并报错，由 skill 询问用户是否改用网页版
# 安全：令牌不写入日志与产出文件；错误信息中的令牌会被替换为 [令牌]

import argparse
import asyncio
import json
import os
import sys
import tempfile
import time
from datetime import datetime

# 在导入 paddleocr 之前设置缓存目录，避免写入用户主目录下的 .paddlex
os.environ.setdefault('PADDLE_PDX_CACHE_HOME',
                      os.path.join(tempfile.gettempdir(), 'paddlex_cache'))

MODEL = 'PaddleOCR-VL-1.6'
MAX_ATTEMPTS = 3  # 首次调用 + 自动重试两次
DEFAULT_CHUNK_PAGES = 40
WORKSPACE = os.environ.get('PDFTRANSLATOR_WORKSPACE') or os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))


def book_stem(pdf_path):
    """从 PDF 文件名提取前缀，替换 Windows 不允许的字符。

    浏览器下载有时会留下双扩展名（如 …1850-2015.pdf.pdf），这里把所有 .pdf 后缀
    一并去掉，保证与后续阶段的文件名一致。
    """
    stem = os.path.basename(pdf_path)
    while stem.lower().endswith('.pdf'):
        stem = stem[:-4]
    for ch in '<>:"/\\|?*':
        stem = stem.replace(ch, '_')
    return stem.strip().rstrip('. ')


def sanitize(msg, token):
    if token:
        return str(msg).replace(token, '[令牌]')
    return str(msg)


def log_line(path, msg, token=''):
    line = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} {sanitize(msg, token)}"
    print(line)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'a', encoding='utf-8') as f:
            f.write(line + '\n')
    except Exception:
        pass


def build_options():
    from paddleocr import PaddleOCRVLOptions
    return PaddleOCRVLOptions(
        use_doc_orientation_classify=False,
        use_doc_unwarping=False,
        use_chart_recognition=False,
        use_seal_recognition=False,
        return_markdown_images=False,
        visualize=False,
    )


def extract_chunk(pdf_path, start, end, chunk_path):
    import pymupdf
    src = pymupdf.open(pdf_path)
    out = pymupdf.open()
    out.insert_pdf(src, from_page=start - 1, to_page=end - 1)
    out.save(chunk_path)
    out.close()
    src.close()


async def run_segment(client, chunk_path, options, out_path, seg_no, start, end, log_path, token, model):
    for attempt in range(1, MAX_ATTEMPTS + 1):
        t0 = time.monotonic()
        try:
            result = await client.parse_document(
                model=model,
                file_path=chunk_path,
                options=options,
            )
            with open(out_path, 'w', encoding='utf-8') as f:
                for page in result.pages:
                    f.write(json.dumps({'result': {'layoutParsingResults': [page.raw]}}, ensure_ascii=False) + '\n')
            cost = round(time.monotonic() - t0, 1)
            log_line(log_path, f'识别成功：第{seg_no}段（页{start}-{end}），{len(result.pages)}页，耗时{cost}秒，模型{model}，输出{out_path}', token)
            return True
        except Exception as e:
            cost = round(time.monotonic() - t0, 1)
            log_line(log_path, f'识别失败：第{seg_no}段（页{start}-{end}），第{attempt}次尝试，耗时{cost}秒，错误：{type(e).__name__}: {sanitize(e, token)}', token)
            if attempt < MAX_ATTEMPTS:
                await asyncio.sleep(3)
    return False


async def run_all(pdf_path, options, segments, outdir, log_path, token, concurrency, model):
    from paddleocr import AsyncPaddleOCRClient
    failed = []
    seg_paths = []
    async with AsyncPaddleOCRClient(token=token, request_timeout=120, poll_timeout=900) as client:
        with tempfile.TemporaryDirectory(dir=outdir) as tmp:
            sem = asyncio.Semaphore(concurrency)

            async def run_one(idx, s, e):
                async with sem:
                    chunk_path = os.path.join(tmp, f'chunk_{idx}.pdf')
                    out_path = os.path.join(outdir, f'{book_stem(pdf_path)}_识别原始_分段{idx:02d}.jsonl')
                    extract_chunk(pdf_path, s, e, chunk_path)
                    ok = await run_segment(client, chunk_path, options, out_path, idx, s, e, log_path, token, model)
                    return idx, ok, out_path

            results = await asyncio.gather(
                *(run_one(idx, s, e) for idx, (s, e) in enumerate(segments, 1)))
            for idx, ok, out_path in sorted(results):
                if ok:
                    seg_paths.append(out_path)
                else:
                    failed.append(idx)
    return failed, seg_paths


def main():
    parser = argparse.ArgumentParser(description='调用 PaddleOCR 官方 API 自动识别 PDF')
    parser.add_argument('--pdf', required=True, help='原 PDF 路径')
    parser.add_argument('--token', default=os.environ.get('PADDLE_TOKEN', ''), help='AI Studio 访问令牌（也可用环境变量 PADDLE_TOKEN）')
    parser.add_argument('--start', type=int, default=1, help='起始页（PDF 文件页码，1 起）')
    parser.add_argument('--end', type=int, default=0, help='结束页（含）；0 表示到最后一页')
    parser.add_argument('--pages', type=int, default=DEFAULT_CHUNK_PAGES, help='每段页数')
    parser.add_argument('--model', default=MODEL,
                        help=f'识别模型（默认 {MODEL}；配额按模型分别计算，可选 PaddleOCR-VL、PaddleOCR-VL-1.5）')
    parser.add_argument('--concurrency', type=int, default=1, help='并发识别的段数')
    parser.add_argument('--outdir', default=os.path.join(WORKSPACE, 'output', 'raw'), help='原始 JSONL 输出目录')
    parser.add_argument('--log', default=os.path.join(WORKSPACE, 'output', 'logs', '识别日志.txt'), help='日志文件路径')
    args = parser.parse_args()

    if not args.token:
        raise SystemExit('缺少 AI Studio 访问令牌：请通过 --token 参数或环境变量 PADDLE_TOKEN 提供')
    if not os.path.isfile(args.pdf):
        raise SystemExit(f'未找到 PDF：{args.pdf}')
    if args.pages <= 0:
        raise SystemExit('--pages 必须为正整数（每段页数）')
    if args.concurrency <= 0:
        raise SystemExit('--concurrency 必须为正整数')

    import pymupdf
    doc = pymupdf.open(args.pdf)
    total = doc.page_count
    doc.close()
    start = max(1, args.start)
    end = args.end if 0 < args.end <= total else total
    if start > end:
        raise SystemExit(f'页码范围无效：{start}-{end}（PDF 共{total}页）')

    os.makedirs(args.outdir, exist_ok=True)
    os.makedirs(os.path.dirname(args.log), exist_ok=True)

    # 清理上次运行的旧分段与合并文件（含旧命名），避免残留干扰
    stem = book_stem(args.pdf)
    for old in os.listdir(args.outdir):
        if old.endswith('.jsonl') and (old.startswith('识别原始_分段') or old.startswith(stem + '_识别原始_分段')):
            try:
                os.remove(os.path.join(args.outdir, old))
            except OSError:
                pass
    for old_merged in (os.path.join(args.outdir, '识别原始_全书.jsonl'), os.path.join(args.outdir, f'{stem}_识别原始_全书.jsonl')):
        if os.path.exists(old_merged):
            try:
                os.remove(old_merged)
            except OSError:
                pass

    segments = []
    for s in range(start, end + 1, args.pages):
        seg_end = min(s + args.pages - 1, end)
        segments.append((s, seg_end))

    log_line(args.log, f'开始识别：{os.path.basename(args.pdf)}，范围页{start}-{end}，共{len(segments)}段（每段{args.pages}页），模型{args.model}', args.token)

    failed, seg_paths = asyncio.run(run_all(
        args.pdf, build_options(), segments, args.outdir, args.log, args.token, args.concurrency, args.model))
    if failed:
        raise SystemExit(f'第{failed}段识别失败（已自动重试两次），详见日志：{args.log}')

    merged_path = os.path.join(args.outdir, f'{stem}_识别原始_全书.jsonl')
    with open(merged_path, 'w', encoding='utf-8') as f:
        for p in seg_paths:
            with open(p, encoding='utf-8') as sf:
                for line in sf:
                    f.write(line)
    log_line(args.log, f'识别完成：共{len(segments)}段、{end - start + 1}页，模型{args.model}，合并文件{merged_path}', args.token)
    print('识别完成，产出：')
    print('  分段：', ', '.join(os.path.basename(p) for p in seg_paths))
    print('  合并：', merged_path)


if __name__ == '__main__':
    main()
