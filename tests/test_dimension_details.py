"""Dimension 1.2: preserve sparse counts, expose OCR labels, keep source links correct."""
import copy
import json
from pathlib import Path
import unittest
import contentpacks as cp
import packengine as engine
from source_navigation import source_cell_at
from test_packengine import word

from testsamples import pack_root

ROOT = pack_root()


class DimensionDetailsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if ROOT is None or not (ROOT / 'dimension-bundle-tallies').is_dir():
            raise unittest.SkipTest('Separate Dimension content-pack test fixtures are unavailable')
        cls.pack = cp.load_pack(ROOT / 'dimension-bundle-tallies')

    def run_grid(self, grid):
        return engine._grid_rows(grid, 1, 'r', 'bundle', '5', self.pack.extraction['grid'], True, float('inf'))

    def test_missing_row_label_does_not_eat_first_quantity(self):
        grid = [[word("8'", 100, 0), word("12'", 160, 0)],
                [word('2', 100, 20), word('3', 160, 20)]]
        rows, sources, issues = self.run_grid(grid)
        self.assertEqual([r['value'] for r in rows], ['2', '3'])
        self.assertTrue(all(not r['row_label'] for r in rows))
        self.assertTrue(all('Non-numeric row label' in r['review'] for r in rows))
        self.assertTrue(all(s['_axis_sources']['row_label'] is None for s in sources))
        self.assertTrue(issues)

    def test_single_count_without_a_label_is_not_dropped(self):
        rows, _, _ = self.run_grid([[word("8'", 100, 0)], [word('5', 100, 20)]])
        self.assertEqual([r['value'] for r in rows], ['5'])

    def test_split_heading_glyph_is_one_axis_not_a_third_column(self):
        rows, origins, _ = self.run_grid([
            [word('11', 100, 0), word('*', 110, 0), word('12"', 160, 0)],
            [word('6"', 30, 20), word('2', 100, 20), word('3', 160, 20)]])
        self.assertEqual([r['column_label'] for r in rows], ['11', '12'])
        self.assertEqual(rows[0]['column_label_raw'], '11 *')
        self.assertIn('Length label punctuation uncertain', rows[0]['review'])
        self.assertFalse(any('Ambiguous column alignment' in r['review'] for r in rows))
        self.assertNotEqual(origins[0]['bbox'], origins[0]['_axis_sources']['column_label']['bbox'])

    def test_split_width_label_is_not_an_extra_quantity(self):
        rows, origins, _ = self.run_grid([
            [word("8'", 100, 0)],
            [word('6', 30, 20), word('"', 34, 20), word('5', 100, 20)]])
        self.assertEqual([r['value'] for r in rows], ['5'])
        self.assertEqual(rows[0]['row_label'], '6')
        self.assertEqual(rows[0]['row_label_raw'], '6 "')
        self.assertEqual(origins[0]['_axis_sources']['row_label']['bbox'][0], 30)

    def test_fragmented_quantity_is_retained_and_flagged_not_merged_or_guessed(self):
        grid = [[word('13!', 100, 0)],
                [word('7"', 30, 20), word('6', 94, 20), word('B', 100, 20), word('1', 106, 20)]]
        before = copy.deepcopy(grid)
        rows, sources, _ = self.run_grid(grid)
        self.assertEqual([r['value'] for r in rows], ['6', 'B', '1'])
        self.assertIn('Non-numeric OCR token', rows[1]['review'])
        self.assertEqual(grid, before)
        self.assertEqual([s['raw_text'] for s in sources], ['6', 'B', '1'])

    def test_context_and_axis_provenance_are_projected_by_column(self):
        pages = json.loads((self.pack.root / 'tests' / 'synthetic-pages.json').read_text())
        bundle = engine.parse_pages(pages, self.pack)
        name = self.pack.details['name']
        ids = [c['id'] for c in bundle['schemas'][name]]
        row = dict(zip(ids, bundle['sheets'][name][1]))
        parent_ids = [c['id'] for c in bundle['schemas'][self.pack.records['name']]]
        parent = dict(zip(parent_ids, bundle['sheets'][self.pack.records['name']][1]))
        origins = dict(zip(ids, bundle['sources'][name][0]))
        parent_origins = dict(zip(parent_ids, bundle['sources'][self.pack.records['name']][0]))
        for field in ('material', 'grade', 'thickness'):
            self.assertEqual(row[field], parent[field])
            self.assertEqual(origins[field], parent_origins[field])
        self.assertEqual(row['row_label_raw'], '6"')
        self.assertNotEqual(origins['row_label']['bbox'], origins['value']['bbox'])
        self.assertNotEqual(origins['column_label']['bbox'], origins['value']['bbox'])
        for field in ('row_label', 'column_label', 'value'):
            box = origins[field]['bbox']
            hit = source_cell_at(bundle, 0, (box[0]+box[2])/2, (box[1]+box[3])/2, name)
            self.assertEqual(hit[:3], (name, 0, ids.index(field)))

    def test_footer_ocr_never_becomes_another_piece_count(self):
        pages = json.loads((self.pack.root / 'tests' / 'synthetic-pages.json').read_text())
        pages[0]['words'].extend([word('A4j.BFT', 100, 400), word('5532', 160, 400)])
        result = engine.parse_pages(pages, self.pack)
        ids = [c['id'] for c in result['schemas'][self.pack.details['name']]]
        values = [row[ids.index('value')] for row in result['sheets'][self.pack.details['name']][1:]]
        self.assertNotIn('5532', values)
        self.assertIn('5532', str(result['sheets']['Raw extraction']))

    def documents(self):
        return {name: json.loads((self.pack.root / name).read_text()) for name in
                ('manifest.json', 'recognition.json', 'extraction.json', 'validation.json',
                 'schemas/records.json', 'schemas/details.json')}

    def test_extended_geometry_requires_opt_in(self):
        docs = self.documents()
        docs['manifest.json']['requires'].remove('geometry-grid-v2')
        with self.assertRaisesRegex(ValueError, 'geometry-grid-v2'):
            cp._validate(docs)

    def test_context_columns_require_opt_in(self):
        docs = self.documents()
        docs['manifest.json']['requires'].remove('detail-context')
        with self.assertRaisesRegex(ValueError, 'unknown field'):
            cp._validate(docs)


if __name__ == '__main__':
    unittest.main()
