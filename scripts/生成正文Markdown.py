import argparse
import json
import re
from pathlib import Path
import opencc

SUP = re.compile(r'\$?\^\{[^}]*\}\$?')
SUP_CHARS = str.maketrans('', '', '⁰¹²³⁴⁵⁶⁷⁸⁹⁽⁾⁺⁻⁼ⁱ')

def load(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))

def clean_text(text):
    return SUP.sub('', text or '').translate(SUP_CHARS).strip()

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--cleaned', required=True)
    ap.add_argument('--output', required=True)
    ap.add_argument('--translations')
    ap.add_argument('--t2s', action='store_true')
    args = ap.parse_args()
    data = load(args.cleaned)
    trans = load(args.translations) if args.translations else {'blocks': {}}
    blocks = trans.get('blocks', {})
    converter = opencc.OpenCC('t2s') if args.t2s else None
    lines = []
    for page in data.get('pages', []):
        for block in page.get('blocks', []):
            label = block.get('label', '')
            if label in {'footnote', 'number'}:
                continue
            key = f"p{page['page_index'] + 1:03d}_b{block['id']}"
            text = clean_text(blocks.get(key, block.get('text', '')))
            if converter:
                text = converter.convert(text)
            if not text:
                continue
            if label == 'doc_title':
                lines.extend([f'# {text}', ''])
            elif label == 'paragraph_title':
                lines.extend([f'## {text}', ''])
            else:
                lines.append(text)
        lines.append('')
    Path(args.output).write_text('\n'.join(lines).rstrip() + '\n', encoding='utf-8')

if __name__ == '__main__':
    main()
