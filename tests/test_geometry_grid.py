"""Synthetic-only regressions for the opt-in geometry matrix dialect."""
import copy
import json
from pathlib import Path
import unittest

import contentpacks as cp
import packengine as engine
from test_packengine import word

from testsamples import pack_root

ROOT = pack_root()


class GeometryGridTests(unittest.TestCase):
    def setUp(self):
        if ROOT is None or not (ROOT / 'dimension-bundle-tallies').is_dir():
            self.skipTest('Separate Dimension content-pack test fixtures are unavailable')
        self.pack = cp.load_pack(ROOT / 'dimension-bundle-tallies')
        self.config = copy.deepcopy(self.pack.extraction['grid'])
        self.config['geometry'].pop('subtotal_rows', None)  # exercise legacy behavior too
        self.grid = [[word('8\"', 100, 0), word("12'", 160, 0)],
                     [word('6\"', 30, 20), word('2', 100, 20), word('3', 160, 20)],
                     [word('7\"', 30, 40), word('1', 160, 40)],
                     [word('P/C', 30, 60), word('2', 100, 60), word('4', 160, 60)]]

    def run_grid(self, grid=None):
        return engine._grid_rows(grid or self.grid, 1, 'r', 'synthetic', '6', self.config, True, float('inf'))

    def test_repeated_off_axis_colon_semicolon_borders_are_not_cells(self):
        expected_rows, expected_sources, _ = self.run_grid()
        for row, group in enumerate(self.grid):
            group.insert(0 if row == 0 else 1, word(';' if row % 2 else ':', 70, row * 20))
        before = copy.deepcopy(self.grid)
        rows, sources, issues = self.run_grid()
        self.assertEqual(rows, expected_rows)
        self.assertEqual(sources, expected_sources)
        self.assertEqual(issues, [])
        self.assertEqual(self.grid, before)  # raw words and geometry stay untouched

    def test_long_printer_rule_with_ocr_letters_is_not_an_axis(self):
        self.grid.insert(0, [word('é;..................i.................................', 30, -20)])
        before = copy.deepcopy(self.grid)
        rows, sources, issues = self.run_grid()
        self.assertEqual(issues, [])
        self.assertEqual([row['value'] for row in rows], ['2', '3', '1', '2', '4'])
        self.assertEqual(sources[0]['bbox'][0], 100)
        self.assertEqual(self.grid, before)

    def test_ambiguous_punctuation_and_decimal_values_are_preserved(self):
        for value in (';', '3.5', '12:30', '12;', 'note;value'):
            with self.subTest(value=value):
                grid = copy.deepcopy(self.grid)
                grid[1][1]['text'] = value
                cleaned = engine._printed_grid_content(grid, self.config['geometry'], float('inf'))
                self.assertEqual(cleaned, grid)
                rows, _, _ = self.run_grid(grid)
                self.assertTrue(any(row['value'] == value for row in rows))

    def test_isolated_off_axis_semicolon_is_not_silently_discarded(self):
        self.grid[1].insert(1, word(';', 70, 20))
        cleaned = engine._printed_grid_content(self.grid, self.config['geometry'], float('inf'))
        self.assertEqual(cleaned, self.grid)

    def test_repeated_marks_in_quantity_column_still_require_review(self):
        for row in (1, 2, 3):
            self.grid[row].append(word(';', 100, row * 20))
        cleaned = engine._printed_grid_content(self.grid, self.config['geometry'], float('inf'))
        self.assertEqual(cleaned, self.grid)
        rows, _, issues = self.run_grid()
        self.assertEqual(sum(row['value'] == ';' for row in rows), 3)
        self.assertTrue(issues)

    def test_grid_of_only_printer_rules_is_reported_as_unreadable(self):
        rows, sources, issues = self.run_grid([[word('.:;' * 24, 30, 20)]])
        self.assertEqual(rows, [])
        self.assertEqual(sources, [])
        self.assertIn('No readable grid content', issues[0])

    def test_review_separators_do_not_alter_real_ocr_semicolons(self):
        self.grid[1][0]['text'] = 'unreadable'
        self.grid[1][1]['text'] = '12;30'
        before = copy.deepcopy(self.grid)
        rows, sources, issues = self.run_grid()
        cell = next(row for row in rows if row['value'] == '12;30')
        self.assertIn(' • ', cell['review'])
        self.assertNotIn(';', cell['review'])
        self.assertTrue(all(';' not in issue for issue in issues))
        self.assertEqual(self.grid, before)
        self.assertTrue(any(source['raw_text'] == '12;30' for source in sources))

    def test_sparse_quoted_axes_and_total_rows(self):
        rows, sources, issues = self.run_grid()
        self.assertEqual(issues, [])
        self.assertEqual([(r['row_label'], r['column_label'], r['value']) for r in rows],
                         [('6', '8', '2'), ('6', '12', '3'), ('7', '12', '1'),
                          ('TOTAL', '8', '2'), ('TOTAL', '12', '4')])
        self.assertEqual(rows[2]['grid_column'], '2')
        self.assertEqual(rows[-1]['grid_row'], 'total')
        self.assertEqual(sources[2]['bbox'][0], 160)

    def test_ocr_numeric_roles_do_not_turn_axes_into_quantities(self):
        for row in self.grid:
            for token in row:
                token['ocr_role'] = 'numeric'
                token['confidence'] = 99
        rows, _, issues = self.run_grid()
        self.assertEqual(issues, [])
        self.assertEqual([r['value'] for r in rows], ['2', '3', '1', '2', '4'])
        self.assertEqual(len(rows), 5)  # Neither header nor row-axis numbers emitted.
        self.assertNotIn('8', [r['value'] for r in rows])
        self.assertNotIn('12', [r['value'] for r in rows])

    def test_malformed_ocr_is_not_repaired(self):
        self.grid[1][1]['text'] = 'B+l'
        rows, sources, issues = self.run_grid()
        self.assertEqual(rows[0]['value'], 'B+l')
        self.assertIn('Non-numeric OCR token', rows[0]['review'])
        self.assertIsNone(sources[0]['normalized_value'])
        self.assertTrue(any('unavailable' in issue for issue in issues))

    def test_unreadable_axis_preserves_tokens_without_guessing(self):
        self.grid[0][0]['text'] = 'S!'
        rows, _, issues = self.run_grid()
        self.assertTrue(any('axes ambiguous' in issue for issue in issues))
        self.assertEqual(rows[0]['column_label'], '')
        self.assertEqual(rows[1]['column_label'], '12')
        self.assertIn('Unreadable column label', rows[0]['review'])

    def test_bad_row_and_duplicate_positions_require_review(self):
        self.grid[1][0]['text'] = 'gn'
        self.grid[1].append(word('4', 100, 20))
        rows, _, issues = self.run_grid()
        self.assertIn('Non-numeric row label', rows[0]['review'])
        self.assertIn('Ambiguous column alignment', rows[2]['review'])
        self.assertTrue(any('unavailable' in issue for issue in issues))

    def test_total_mismatch_is_reported_without_repair(self):
        self.grid[-1][-1]['text'] = '5'
        rows, _, issues = self.run_grid()
        self.assertEqual(rows[-1]['value'], '5')
        self.assertIn('Grid column totals differ from data cells', issues)
        self.assertTrue(any('differs from piece count' in issue for issue in issues))

    def test_overlapping_axes_never_assign_cells(self):
        self.grid[0][1] = word("12'", 110, 0)
        rows, _, issues = self.run_grid()
        self.assertTrue(any('axes ambiguous' in issue for issue in issues))
        self.assertTrue(all(not row['column_label'] for row in rows))

    def test_missing_total_is_not_inferred(self):
        rows, _, issues = self.run_grid(self.grid[:-1])
        self.assertTrue(any('unavailable' in issue for issue in issues))
        self.assertFalse(any(r['grid_row'] == 'total' for r in rows))

    def test_validator_rejects_invalid_geometry(self):
        documents = {name: json.loads((self.pack.root / name).read_text()) for name in
                     ('manifest.json', 'recognition.json', 'extraction.json', 'validation.json',
                      'schemas/records.json', 'schemas/details.json')}
        for key, value in [('alignment', 'nearest'), ('tolerance', True), ('tolerance', float('nan')),
                           ('column_pattern', '[0-9]+'), ('row_pattern', '')]:
            bad = copy.deepcopy(documents)
            bad['extraction.json']['grid']['geometry'][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                cp._validate(bad)

    def test_pack_synthetic_normalization(self):
        pages = json.loads((self.pack.root / 'tests/synthetic-pages.json').read_text())
        bundle = engine.parse_pages(pages, self.pack)
        expected = json.loads((self.pack.root / 'tests/normalized-grid.json').read_text())
        self.assertEqual(bundle['sheets']['Bundles'][1][-1], expected['first_record_review'])
        detail = bundle['sheets']['Bundle detail']
        keys = [column['id'] for column in bundle['schemas']['Bundle detail']]
        actual = [{key: value for key, value in zip(keys, row) if key in expected['first_record_details'][0]}
                  for row in detail[1:1 + len(expected['first_record_details'])]]
        self.assertEqual(actual, expected['first_record_details'])
        row = dict(zip(keys, detail[3]))
        self.assertEqual([row[key] for key in ('grid_row', 'grid_column', 'row_label', 'column_label', 'value')],
                         ['2', '2', '7', '12', '1'])
        self.assertIn('Non-numeric OCR token', dict(zip(keys, detail[8]))['review'])
        origins = bundle['sources']['Bundle detail']
        self.assertIsNone(origins[5][keys.index('row_label')])
        self.assertIsNone(origins[5][keys.index('value')])
        self.assertEqual(origins[5][keys.index('length_board_feet')]['raw_text'], '10')

    def test_subtotal_area_does_not_emit_unaligned_noise_or_extra_widths(self):
        grid = [*self.grid, [word('B/FT', 30, 80), word('10', 100, 80),
                            word('20', 160, 80), word('99', 250, 80)],
                [word('9"', 30, 100), word('99', 100, 100)]]
        rows, _, issues = engine._grid_rows(grid, 1, 'r', 'synthetic', '6',
                                            self.pack.extraction['grid'], True, float('inf'))
        self.assertEqual([r['value'] for r in rows if r['value']], ['2', '3', '1'])
        self.assertEqual([r['length_board_feet'] for r in rows if 'length_board_feet' in r], ['10', '20'])
        self.assertTrue(any('Unaligned subtotal token' in issue for issue in issues))
        self.assertTrue(any('Unrecognized or ambiguous subtotal-area row' in issue for issue in issues))

    def test_subtotals_flag_mismatches_without_turning_into_widths(self):
        pages = json.loads((self.pack.root / 'tests/synthetic-pages.json').read_text())
        for word_box in pages[0]['words']:
            if word_box['text'] == '20' and word_box['top'] == 315:
                word_box['text'] = '21'
        bundle = engine.parse_pages(pages[:1], self.pack)
        self.assertIn('sum 31 differs from printed total 30', bundle['sheets']['Bundles'][1][-1])
        self.assertNotIn('Grid column totals differ', bundle['sheets']['Bundles'][1][-1])

    def test_goodfellow_fixtures_unchanged(self):
        pack = cp.load_pack(ROOT / 'goodfellow-tallies')
        for fixture in (pack.root / 'tests').glob('*-pages.json'):
            pages = json.loads(fixture.read_text())
            bundle = engine.parse_pages(pages, pack)
            prefix = fixture.name.removesuffix('-pages.json')
            expected_path = fixture.with_name('expected.json' if prefix == 'synthetic' else f'expected-{prefix}.json')
            expected = json.loads(expected_path.read_text())
            count = len(bundle['sheets'][bundle['primary_sheet']]) - 1 if bundle else 0
            self.assertEqual(count, expected['record_count'])


if __name__ == '__main__':
    unittest.main()
