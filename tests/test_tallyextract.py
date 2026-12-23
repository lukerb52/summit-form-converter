"""Structured-form regression tests, including the real OCR scan when available."""
import csv
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from tallyextract import HEADERS, parse_pages
from pdftotable import PDFToTable, extract_in_subprocess


def word(value, x, y):
    return dict(text=value, x0=x, x1=x + len(value) * 3, top=y, bottom=y + 6)


def block(x, y, tally, pack, count='5'):
    result = []
    for offset, tokens in [
        (0, [(0, 'Tally:'), (24, tally), (150, 'Pack:'), (172, pack)]),
        (12, [(0, 'HARD'), (22, 'MAPLE'), (50, '5/4')]),
        (22, [(0, 'KILN'), (22, 'DRIED'), (50, 'ROUGH'), (90, 'FAS')]),
        (34, [(0, 'Gross:'), (25, '600'), (65, 'Net:'), (85, '556'), (115, 'Pce'), (130, 'Count:'), (155, count)]),
        (46, [(0, 'W'), (25, '6'), (50, '7'), (75, 'Tot#')]),
        (56, [(0, '8'), (25, '2'), (50, '3'), (75, '5')]),
    ]:
        result.extend(word(value, x + dx, y + offset) for dx, value in tokens)
    return result


def page(words):
    return {'width': 612, 'height': 792, 'words': words}


def fixture():
    return page([word('GOODFELLOW', 30, 20), word('Order:', 30, 40), word('00123', 60, 40),
                 word('P.O.:', 30, 50), word('00999', 60, 50), word('12/12/2025', 30, 60)]
                + block(30, 100, '000001', '00011') + block(320, 105, '000002', '00012')
                + block(30, 250, '000003', '00013'))


class TallyTests(unittest.TestCase):
    def setUp(self):
        if self._testMethodName != 'test_all_generic_candidates_compete_even_if_first_succeeds':
            from testsamples import pack_root
            if pack_root() is None:
                self.skipTest('Separate supplier content-pack test fixtures are unavailable')

    def test_side_by_side_staggered_blocks_and_leading_zero_ids(self):
        bundle = parse_pages([fixture()])
        rows = [dict(zip(HEADERS, row)) for row in bundle['sheets']['Tallies'][1:]]
        self.assertEqual([(r['Tally ID'], r['Pack ID']) for r in rows],
                         [('000001', '00011'), ('000003', '00013'), ('000002', '00012')])
        self.assertTrue(all(r['Order'] == '00123' and r['PO'] == '00999' for r in rows))
        self.assertTrue(all(r['Review'] == '' for r in rows))
        self.assertEqual(len(bundle['sheets']['Tally detail']) - 1, 24)
        source = bundle['sources']['Tallies'][2][1]
        self.assertGreater(source['bbox'][0], 319)
        self.assertEqual(source['text'], '000002')

    def test_reconciliation_and_ambiguous_values_are_not_corrected(self):
        p = fixture()
        for w in p['words']:
            if w['text'] == 'FAS':
                w['text'] = '182 WHITE'
            if w['text'] == '5' and w['top'] == 134:
                w['text'] = '6'
        b = parse_pages([p])
        row = dict(zip(HEADERS, b['sheets']['Tallies'][1]))
        self.assertEqual(row['Grade'], '182 WHITE')
        self.assertIn('Grade contains ambiguous', row['Review'])
        self.assertIn('Grid total 5 differs from piece count 6', row['Review'])
        self.assertTrue(b['sources']['Tallies'][0][9]['issues'])

    def test_missing_fields_duplicate_tallies_and_unrecognized_page(self):
        p = fixture()
        for w in p['words']:
            if w['text'] == '000003':
                w['text'] = '000001'
            if w['text'] == '00011':
                w['text'] = '00O11'
        b = parse_pages([p, page([word('unparsed material', 20, 20)])])
        self.assertIn('Duplicate Tally ID', b['sheets']['Tallies'][1][-1])
        self.assertIn('Pack ID contains ambiguous', b['sheets']['Tallies'][1][-1])
        self.assertIn('Page 2', b['warnings'][0])
        self.assertEqual(b['sheets']['Raw extraction'][-1][-1], 'unparsed material')
        self.assertIsNone(parse_pages([page([word('ordinary table', 20, 20)])]))

    def test_inherited_metadata_keeps_original_page_provenance(self):
        second = page([word('Detailed', 20, 20), word('Tallys', 60, 20)] + block(30, 100, '000004', '00014'))
        b = parse_pages([fixture(), second])
        self.assertEqual(b['sheets']['Tallies'][-1][4], '00123')
        self.assertEqual(b['sources']['Tallies'][-1][4]['page'], 1)
        self.assertEqual(b['sources']['Tallies'][-1][1]['page'], 2)

    def test_all_generic_candidates_compete_even_if_first_succeeds(self):
        with tempfile.NamedTemporaryFile(suffix='.pdf') as handle:
            converter = PDFToTable(handle.name)
            with patch('packengine.extract_document', return_value=(None, {'recognition': [], 'warnings': []})), \
                 patch.object(converter, '_camelot_tables', return_value=[[['a', 'b'], ['1', '2']]]) as a, \
                 patch.object(converter, '_pdfplumber_tables', return_value=[[['a', 'b'], ['1', '2'], ['3', '4']]]) as b, \
                 patch.object(converter, '_layout_rows', return_value=None) as c:
                rows = converter.extract_rows()
                self.assertEqual(rows, [['a', 'b'], ['1', '2'], ['3', '4']])
                for engine in (a, b, c):
                    engine.assert_called_once()

    def test_real_pdf_subprocess_bundle_and_all_sheet_exports(self):
        from testsamples import goodfellow_pdf_bytes
        data = goodfellow_pdf_bytes()
        if data is None:
            self.skipTest('Local sample PDF unavailable')
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'scan.pdf'
            path.write_bytes(data)
            output = extract_in_subprocess(str(path))
            bundle = json.loads(Path(output + '.extraction.json').read_text())
            with open(output, newline='', encoding='utf-8-sig') as handle:
                rows = list(csv.reader(handle))
            self.assertEqual(rows, bundle['sheets']['Tallies'])
            self.assertEqual(len(rows) - 1, 17)
            self.assertEqual(rows[1][1:3], ['00827656', '3911094'])
            self.assertEqual(rows[1][11:14], ['600', '556', '104'])
            self.assertEqual(len(bundle['sheets']['Tally detail']) - 1, 469)
            self.assertEqual(bundle['original_raw']['rows'], bundle['sheets']['Raw extraction'])
            self.assertTrue(all(row[-1] for row in rows[1:]))
            converter = PDFToTable(str(path))
            xlsx = converter.to_table(filetype='excel')
            import openpyxl
            workbook = openpyxl.load_workbook(xlsx)
            self.assertEqual(workbook.sheetnames, ['Tallies', 'Tally detail', 'Raw extraction'])
            self.assertEqual(workbook['Tallies']['B2'].value, '00827656')
            workbook.close()
            json_path = converter.to_table(filetype='json')
            self.assertEqual(json.loads(Path(json_path).read_text())['kind'], 'content_pack')


if __name__ == '__main__':
    unittest.main()
