"""Synthetic regressions for grid total columns (capability grid-total-columns)."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

import contentpacks as cp
import packengine as engine
from test_contentpacks import extraction_documents

INF = float('inf')
WIDTHS = {3: 98.0, 4: 115.0, 5: 132.0}  # right edges of the 3" 4" 5" headings


def word(text, x0, top, x1=None):
    return {'text': text, 'x0': x0, 'x1': x0 + 4 * len(text) if x1 is None else x1, 'top': top, 'bottom': top + 6}


def right(text, x1, top):
    return word(text, x1 - 4 * len(text), top, x1)


def heading(top=0, labels=('3"', '4"', '5"')):
    return [word('Length', 50, top, 73), *(right(text, x1, top) for text, x1 in zip(labels, WIDTHS.values())),
            word('Pieces', 475, top, 497), word('Footage', 522, top, 549)]


def row(top, label, counts, pieces, footage):
    return [*([right(label, 65, top)] if label else []),
            *(right(text, WIDTHS[width], top) for width, text in counts.items()),
            *([right(pieces, 492, top)] if pieces else []), *([right(footage, 547, top)] if footage else [])]


def config(**geometry):
    rules = [{'field': 'row_count', 'pattern': '(?i)Pieces', 'total_field': 'count'},
             {'field': 'row_feet', 'pattern': '(?i)Footage', 'total_field': 'feet', 'rounded': True}]
    spec = {'column_pattern': '([0-9]{1,2})["]?', 'row_pattern': '([0-9]{1,2})',
            'total_row_pattern': '(?i)Totals?', 'alignment': 'right', 'tolerance': 6, 'total_columns': rules}
    spec.update(geometry)
    return {'after_pattern': 'Pack', 'exclude_pattern': 'Ignore', 'axis_marker': '(?i)Length',
            'total_pattern': 'Pieces', 'count_field': 'count', 'id_field': 'tally_id', 'geometry': spec}


def run(grid, cfg=None, record=None):
    printed = {}
    rows, sources, issues = engine._grid_rows(grid, 1, 'r', 'P1', '', cfg or config(), True, INF,
                                              record_totals=record or {}, printed_totals=printed)
    return rows, sources, issues, {key: w['text'] for key, w in printed.items()}


def clean_grid():
    # Length 8: 2 + 3 = 5 pieces, 18.7 BF; length 9: 1 + 4 = 5 pieces, 18.75 BF -> rows 19 + 19, total 37.
    return [heading(), row(15, '8', {4: '2', 5: '3'}, '5', '19'), row(26.5, '9', {3: '1', 5: '4'}, '5', '19'),
            row(41, '', {}, '10', '37')]


class TotalColumnGridTests(unittest.TestCase):
    def test_rows_totals_and_printed_totals(self):
        rows, sources, issues, printed = run(clean_grid())
        self.assertEqual(issues, [])
        self.assertEqual(printed, {'count': '10', 'feet': '37'})
        cells = [(r['row_label'], r['column_label'], r['value']) for r in rows if r['value']]
        self.assertEqual(cells, [('8', '4', '2'), ('8', '5', '3'), ('9', '3', '1'), ('9', '5', '4')])
        totals = [(r['grid_row'], r['row_label'], r.get('row_count', ''), r.get('row_feet', '')) for r in rows
                  if not r['value']]
        self.assertEqual(totals, [('1', '8', '5', ''), ('1', '8', '', '19'), ('2', '9', '5', ''),
                                  ('2', '9', '', '19'), ('total', 'TOTAL', '10', ''), ('total', 'TOTAL', '', '37')])
        self.assertTrue(all(not r['review'] for r in rows))
        feet = next(s for r, s in zip(rows, sources) if r.get('row_feet') == '37')
        self.assertEqual(feet['_axis_sources']['row_feet']['raw_text'], '37')
        self.assertIsNone(feet['_axis_sources']['value'])

    def test_row_count_mismatch_is_flagged_not_repaired(self):
        grid = clean_grid()
        grid[1] = row(15, '8', {4: '2', 5: '3'}, '6', '19')
        rows, _, issues, printed = run(grid)
        self.assertIn('Length 8: counts sum to 5, printed Pieces 6', issues)
        self.assertEqual(printed['count'], '10')  # the printed total stays as printed
        self.assertTrue(all('counts sum to 5' in r['review'] for r in rows if r['row_label'] == '8'))
        self.assertFalse(any('counts sum' in r['review'] for r in rows if r['row_label'] == '9'))

    def test_rounded_rows_may_miss_the_total_by_half_a_unit_per_row(self):
        grid = clean_grid()
        grid[3] = row(41, '', {}, '10', '38')
        self.assertEqual(run(grid)[2], [])  # 19 + 19 = 38, total printed 37: rounding
        grid[3] = row(41, '', {}, '10', '40')
        self.assertIn('Footage rows sum to 38; printed total 40', run(grid)[2])
        strict = config()
        strict['geometry']['total_columns'][1].pop('rounded')
        grid[3] = row(41, '', {}, '10', '37')
        self.assertIn('Footage rows sum to 38; printed total 37', run(grid, strict)[2])

    def test_strict_thousands_only(self):
        grid = [heading(), row(15, '8', {4: '2'}, '2', '1,050'), row(30, '', {}, '2', '1,050')]
        rows, _, issues, printed = run(grid)
        self.assertEqual((issues, printed['feet']), ([], '1,050'))
        grid = [heading(), row(15, '8', {4: '2'}, '2', '1,05'), row(30, '', {}, '2', '1,050')]
        rows, _, issues, _ = run(grid)
        self.assertIn('Non-numeric OCR token', next(r['review'] for r in rows if r.get('row_feet') == '1,05'))
        self.assertIn('Footage total check unavailable — verify detail grid', issues)

    def test_counts_prove_the_total_when_a_row_total_is_unreadable(self):
        grid = clean_grid()
        grid[1] = row(15, '8', {4: '2', 5: '3'}, 'k_5', '19')
        _, _, issues, _ = run(grid)
        self.assertNotIn('Pieces total check unavailable — verify detail grid', issues)
        self.assertEqual(issues, ['Detail grid contains uncertain tokens'])

    def test_ink_right_of_the_table_and_rule_rows_are_not_grid_data(self):
        grid = clean_grid()
        grid[1].append(word('1', 605.8, 15, 606.1))
        grid.insert(3, [word('—', 506, 36, 517), word('|', 605.8, 36, 606)])
        rows, _, issues, printed = run(grid)
        self.assertEqual(issues, [])
        self.assertEqual(printed, {'count': '10', 'feet': '37'})
        self.assertFalse(any(r['value'] in ('1', '—') and not r['row_label'] for r in rows))

    def test_missing_totals_row(self):
        rows, _, issues, printed = run(clean_grid()[:3])
        self.assertEqual(printed, {})
        self.assertEqual(issues, ['Printed totals row not found — verify the raw OCR'])

    def test_total_only_fragment_before_the_last_row_is_flagged(self):
        grid = clean_grid()
        grid[2] = row(26.5, '9', {3: '1', 5: '4'}, '5', '')
        grid.insert(2, row(21, '', {}, '', '19'))
        rows, _, issues, printed = run(grid)
        self.assertEqual(printed, {'count': '10', 'feet': '37'})
        self.assertIn('Row label missing', next(r['review'] for r in rows if r.get('row_feet') == '19'
                                                and not r['row_label']))
        self.assertIn('Footage total check unavailable — verify detail grid', issues)

    def test_unreadable_heading_keeps_the_count_check(self):
        grid = clean_grid()
        grid[0] = heading(labels=('3"', '&', '5"'))
        rows, _, issues, _ = run(grid)
        self.assertIn('Column heading unreadable — verify the column labels in the detail grid', issues)
        self.assertIn('Unreadable column label', next(r['review'] for r in rows if r['value'] == '2'))
        self.assertFalse(any('counts sum' in issue for issue in issues))
        grid[1] = row(15, '8', {4: '2', 5: '3'}, '6', '19')
        self.assertIn('Length 8: counts sum to 5, printed Pieces 6', run(grid)[2])

    def test_heading_problems(self):
        self.assertEqual(run(clean_grid()[1:])[2], ['Grid heading not found — verify the raw OCR'])
        grid = clean_grid()
        grid[0].append(word('Pieces', 560, 0, 582))
        self.assertIn('Grid axes ambiguous — verify raw grid tokens', run(grid)[2])

    def test_lines_before_the_heading_are_not_rows(self):
        grid = [[word('x', 220, -12), word('7.7', 260, -12)], *clean_grid()]
        self.assertEqual(run(grid)[2], [])

    def test_stray_marks_before_the_heading_and_pack_labels_in_messages(self):
        grid = clean_grid()
        grid[0].insert(0, word('‘', 30, 0, 31))
        grid[0][-2]['text'] = 'Dieces'  # OCR misread; still a heading for the (?i)[PD]ieces rule below
        grid[1] = row(15, '8', {4: '2', 5: '3'}, '6', '19')
        cfg = config()
        cfg['geometry']['total_columns'][0]['pattern'] = '(?i)[PD]ieces'
        printed = {}
        _, _, issues = engine._grid_rows(grid, 1, 'r', 'P1', '', cfg, True, INF, printed_totals=printed,
                                         labels={'count': 'Pcs', 'feet': 'BF'})
        self.assertIn('Length 8: counts sum to 5, printed Pcs 6', issues)
        self.assertEqual(printed['count']['text'], '10')

    def test_printed_column_totals_are_checked(self):
        grid = clean_grid()
        grid[3] = row(41, '', {3: '1', 4: '2', 5: '7'}, '10', '37')
        self.assertEqual(run(grid)[2], [])
        grid[3] = row(41, '', {3: '1', 4: '2', 5: '8'}, '10', '37')
        self.assertIn('Grid column totals differ from data cells', run(grid)[2])

    def test_block_field_total_must_agree(self):
        issues = run(clean_grid(), record={'feet': '36'})[2]
        self.assertIn('Printed Footage total 37 differs from feet 36', issues)


def documents():
    docs = extraction_documents()
    docs['manifest.json']['requires'] = ['pdf.words', 'repeating-blocks', 'numeric-grid', 'geometry-grid',
                                         'grid-total-columns']
    docs['recognition.json'] = {'all': ['Example'], 'any': [], 'min_anchors': 1}
    digits = r'^([0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)$'
    docs['extraction.json'] = {
        'layout': {'anchor_pattern': 'Pack', 'column_gap_ratio': 1, 'padding': 3, 'line_tolerance': 3},
        'fields': [{'id': 'tally_id', 'label': 'Pack', 'scope': 'block', 'pattern': r'Pack (\w+)',
                    'required': True, 'type': 'text', 'inherit': False},
                   {'id': 'count', 'label': 'Pieces', 'scope': 'grid', 'pattern': digits,
                    'required': True, 'type': 'integer', 'inherit': False},
                   {'id': 'feet', 'label': 'Footage', 'scope': 'grid', 'pattern': digits,
                    'required': True, 'type': 'integer', 'inherit': False}],
        'grid': config()}
    columns = lambda ids: [{'id': key, 'label': key, 'type': 'text'} for key in ids]  # noqa: E731
    docs['schemas/records.json'] = {'name': 'Packs', 'columns': columns(
        ['record_id', 'tally_id', 'count', 'feet', 'page', 'review'])}
    docs['schemas/details.json'] = {'name': 'Tally', 'columns': columns(
        ['record_id', 'tally_id', 'page', 'grid_row', 'grid_column', 'row_label', 'column_label', 'value',
         'row_count', 'row_feet', 'review'])}
    docs['validation.json'] = {'unique_fields': [], 'ambiguous': [], 'reconcile_count': True}
    return docs


class GridFieldTests(unittest.TestCase):
    def test_grid_fields_come_from_the_printed_totals(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name, data in documents().items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(json.dumps(data), encoding='utf-8')
            pack = cp.load_pack(root)
        shift = lambda line: [dict(w, top=w['top'] + 100, bottom=w['bottom'] + 100) for w in line]  # noqa: E731
        words = [word('Example', 30, 20), word('Pack', 45, 80), word('A1', 70, 80),
                 *(w for line in clean_grid() for w in shift(line))]
        words[-1]['text'] = '1,037'
        words[-2]['text'] = '10'
        bundle = engine.parse_pages([{'width': 612, 'height': 792, 'words': words}], pack)
        header, record = bundle['sheets']['Packs']
        values = dict(zip(header, record))
        self.assertEqual((values['count'], values['feet']), ('10', '1,037'))
        self.assertIn('Footage rows sum to 38; printed total 1037', values['review'])
        feet = bundle['sources']['Packs'][0][header.index('feet')]
        self.assertEqual((feet['parsed_value'], feet['raw_text']), (1037, '1,037'))
        self.assertEqual(feet['bbox'][1], 141)  # the printed total's own box

    def test_validation(self):
        cp._validate(documents())
        cases = {
            'capability grid-total-columns': lambda d: d['manifest.json']['requires'].remove('grid-total-columns'),
            r'need grid\.geometry\.total_columns': lambda d: d['extraction.json']['grid']['geometry'].pop(
                'total_columns'),
            'total_field of a total column': lambda d: d['extraction.json']['fields'].append(
                {'id': 'other', 'label': 'Other', 'scope': 'grid', 'pattern': '(x)', 'required': False,
                 'type': 'text', 'inherit': False}),
            'cannot inherit': lambda d: d['extraction.json']['fields'][1].update(inherit=True),
            'cannot be combined': lambda d: (
                d['manifest.json']['requires'].append('grid-subtotals'),
                d['extraction.json']['grid']['geometry'].update(
                    subtotal_rows=[{'field': 'sub', 'pattern': 'P/C', 'total_field': 'count'}])),
            'cannot be rounded': lambda d: d['extraction.json']['grid']['geometry']['total_columns'][0].update(
                rounded=True),
            'must be boolean': lambda d: d['extraction.json']['grid']['geometry']['total_columns'][1].update(
                rounded='yes'),
            'distinct extraction total field': lambda d: d['extraction.json']['grid']['geometry'][
                'total_columns'][1].update(total_field='count'),
            'missing required columns': lambda d: d['schemas/details.json'].update(columns=[
                c for c in d['schemas/details.json']['columns'] if c['id'] != 'row_feet']),
            'id_field cannot be a grid-scope field': lambda d: (
                d['extraction.json']['grid'].update(id_field='count')),
        }
        for message, change in cases.items():
            with self.subTest(message):
                docs = copy.deepcopy(documents())
                change(docs)
                with self.assertRaisesRegex(ValueError, message):
                    cp._validate(docs)


if __name__ == '__main__':
    unittest.main()
