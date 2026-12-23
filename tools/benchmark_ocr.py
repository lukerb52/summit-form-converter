"""Experimental local benchmark of table OCR and explicit pack extraction."""
import argparse
import json
from pathlib import Path
import sys
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from contentpacks import load_pack
from packengine import extract_pages
import tableocr


def summarize(bundle):
    sheet = bundle['primary_sheet']
    fields = [col['id'] for col in bundle['schemas'][sheet]]
    rows = [dict(zip(fields, row)) for row in bundle['sheets'][sheet][1:]]
    result = {'sheet': sheet, 'rows': len(rows),
              'review': sum(bool(row['review']) for row in rows) if 'review' in fields else None}
    for key in ('piece_count', 'board_feet'):
        if key not in fields:
            continue
        values = []
        for row in rows:
            try:
                values.append(int(str(row[key]).replace(',', '')))
            except ValueError:
                values.append(None)
        result[key] = values
        result[key + '_total'] = None if None in values else sum(values)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('pdf', type=Path)
    parser.add_argument('--pack', required=True, type=Path, help='extraction pack directory')
    parser.add_argument('--dpi', type=int, choices=tableocr.DPI_CHOICES, default=300)
    parser.add_argument('--engine', choices=('both', 'tesseract', 'florence'), default='both')
    parser.add_argument('--model-dir', type=Path, help='local Florence checkpoint')
    parser.add_argument('--truth', type=json.loads, default={}, metavar='JSON',
                        help='expected primary sheet metrics: rows, review, piece_count, '
                             'board_feet (ordered arrays), piece_count_total, board_feet_total')
    args = parser.parse_args()
    if args.engine != 'tesseract' and not (args.model_dir and args.model_dir.is_dir()):
        parser.error('Florence requires --model-dir pointing to a local directory')
    if not isinstance(args.truth, dict) or args.truth.keys() - {
            'rows', 'review', 'piece_count', 'board_feet', 'piece_count_total', 'board_feet_total'}:
        parser.error('--truth must be an object containing expected primary sheet metrics')
    pack = load_pack(args.pack)
    fitz, *_ = tableocr.dependencies()
    with fitz.open(args.pdf) as pdf:
        pages = list(range(min(len(pdf), 4)))
    options = tableocr.Options(dpi=args.dpi)
    for engine in (('tesseract', 'florence') if args.engine == 'both' else (args.engine,)):
        start = perf_counter()
        if engine == 'florence':
            from florenceocr import FlorenceRecognizer
            recognize = FlorenceRecognizer(args.model_dir)
        else:
            recognize = tableocr.tesseract
        inputs, _, metrics = tableocr.extract(args.pdf, options, recognize=recognize, page_numbers=pages)
        bundle, _ = extract_pages(inputs, pack.id, packs=[pack])
        elapsed = perf_counter() - start
        result = summarize(bundle)
        comparison = {key: {'expected': value, 'match': key in result and result[key] == value}
                      for key, value in args.truth.items()}
        print(json.dumps(dict(engine=engine, pack=pack.id, dpi=args.dpi, pages=[p + 1 for p in pages],
                              seconds=round(elapsed, 3), calls=metrics['calls'], **result,
                              comparison=comparison or None)), flush=True)


if __name__ == '__main__':
    main()
