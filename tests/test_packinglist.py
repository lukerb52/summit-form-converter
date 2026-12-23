"""Synthetic packing-list profile and GUI PDF regression tests."""
import copy
from dataclasses import replace
import json
import os
from pathlib import Path
import tempfile
import unittest
import zipfile
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
try:
    import pymupdf
except ModuleNotFoundError:
    import fitz as pymupdf
from PyQt6.QtWidgets import QApplication, QFileDialog, QMessageBox

from contentpacks import _validate, load_pack
from gui import MainWindow
from packengine import apply_profile, extract_pages, profile_reads_pack
from packinglist import OPTIONAL_DETAIL_LABELS, PACKING_LIST_FIELDS, packing_list_loads, write_packing_list_pdf


PACK_ROOT = Path(__file__).resolve().parents[2]
PACK = next((path for path in (PACK_ROOT / 'sfp_content_packs/packs/summit-packing-list',
                              PACK_ROOT / 'sfp-content-packs/packs/summit-packing-list') if path.is_dir()),
            PACK_ROOT / 'sfp_content_packs/packs/summit-packing-list')
ROWS = [['TEST-99', '5/4', 'Ash', 'Select', 'KD', '1,000', '3'],
        ['TEST-99', '5/4', 'ash', 'Select', 'KD', '250.5', '4'],
        ['TEST-99', '6/4', 'Cedar', 'No. 1', 'Green', '100', '5']]


def source(rows, fields=PACKING_LIST_FIELDS):
    return {'version': 1, 'kind': 'synthetic', 'summary': 'Synthetic invoice',
            'pack': {'id': 'org.summit.turman-mercer'}, 'primary_sheet': 'Invoice',
            'schemas': {'Invoice': [{'id': field, 'label': field, 'type': 'text'} for field in fields]},
            'sheets': {'Invoice': [list(fields), *copy.deepcopy(rows)]},
            'sources': {'Invoice': [[{'page': 1, 'text': value} for value in r] for r in rows]}}


@unittest.skipUnless(PACK.is_dir(), 'Summit packing-list content pack not checked out')
class PackingListTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.bundle_profile = load_pack(PACK)
        # Keep exercising legacy invoice-based reports without shipping that profile.
        cls.profile = replace(cls.bundle_profile, profile={
            **cls.bundle_profile.profile, 'base_pack': 'org.summit.turman-mercer',
            'columns': [{'field': field, 'label': field} for field in PACKING_LIST_FIELDS],
        })
        cls.sheet = cls.profile.profile['name']

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = str(Path(temp.name) / 'packing.pdf')

    def _render(self, rows, fields=PACKING_LIST_FIELDS):
        write_packing_list_pdf(self.path, apply_profile(source(rows, fields), self.profile))
        with pymupdf.open(self.path) as pdf:
            return [page.get_text() for page in pdf]

    def test_profile_materializes_report_as_first_main_edit_sheet(self):
        fields = ('bundle_id', 'thickness', 'material', 'grade', 'treatment', 'board_feet', 'lengths')
        rows = [['B-1', '8/4', 'Poplar', 'FAS', 'Kiln Dried', '1,026', '7, 8'],
                ['B-2', '8/4', 'Poplar', 'FAS', 'Kiln Dried', '1,033', '8']]
        bundle = source(rows, fields)
        bundle['pack']['id'] = self.bundle_profile.profile['base_pack']
        apply_profile(bundle, self.bundle_profile)
        self.assertEqual(next(iter(bundle['sheets'])), 'Summit Packing List')
        main = bundle['sheets']['Summit Packing List']
        self.assertEqual(main[0], ['Count', 'Bundle #', 'Thickness', 'Species', 'Grade', 'Status',
                                    'BF', 'M³', 'Length(s)'])
        self.assertEqual(main[-1], ['2', '', '', '', '', 'TOTAL', '2,059', '4.859', ''])
        self.assertEqual(bundle['sheet_roles']['Summit Packing List'], 'main')
        self.assertEqual(bundle['sheet_roles']['Bundle Data'], 'extra')
        self.assertEqual(bundle['sheets']['Bundle Data'][1][0], 'B-1')

    def test_raw_extraction_is_always_the_last_sheet(self):
        fields = ('bundle_id', 'thickness', 'material', 'grade', 'treatment', 'board_feet', 'lengths')
        bundle = source([['B-1', '8/4', 'Poplar', 'FAS', 'Kiln Dried', '1,026', '7']], fields)
        bundle['pack']['id'] = self.bundle_profile.profile['base_pack']
        bundle['sheets']['Raw extraction'] = [['Page', 'Text'], ['1', 'B-1']]
        bundle['sources']['Raw extraction'] = [[None, None]]
        bundle['sheet_roles'] = {'Invoice': 'main', 'Raw extraction': 'extra'}
        apply_profile(bundle, self.bundle_profile)
        order = ['Summit Packing List', 'Invoice', 'Bundle Data', 'Raw extraction']
        self.assertEqual(list(bundle['sheets']), order)

        # A project saved with the old order still opens with the raw sheet last.
        bundle['sheets'] = {name: bundle['sheets'][name] for name in
                            ('Raw extraction', 'Summit Packing List', 'Bundle Data', 'Invoice')}
        window = MainWindow()
        self.addCleanup(window.deleteLater)
        window._set_extraction(bundle)
        picker = [window.sheet_selector.itemData(i) for i in range(window.sheet_selector.count())]
        self.assertEqual(picker, ['Summit Packing List', 'Invoice', 'Bundle Data', 'Raw extraction'])
        self.assertEqual(list(window.extraction_bundle['sheets']), picker)
        self.assertEqual(window.active_sheet, 'Summit Packing List')

    def test_pack_validates_only_allowed_layout_and_packing_fields(self):
        documents = {name: json.loads((PACK / name).read_text(encoding='utf-8'))
                     for name in ('manifest.json', 'profile.json')}
        self.assertEqual(self.profile.name, 'Summit Forest Products Packing List')
        self.assertEqual(documents['profile.json']['group_heading'], 'blank')
        _validate(documents)
        for key, value in [('pdf_layout', 'customer-template.html'), ('pdf_layout', None),
                           ('columns', documents['profile.json']['columns'][:-1]), ('template', 'unsafe'),
                           ('group_heading', 'heading'), ('group_heading', None), ('group_heading', ['blank'])]:
            invalid = copy.deepcopy(documents)
            invalid['profile.json'][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                _validate(invalid)
        invalid = copy.deepcopy(documents)
        del invalid['profile.json']['pdf_layout']
        with self.assertRaisesRegex(ValueError, 'group_heading'):
            _validate(invalid)

    def test_pack_puts_a_blank_row_above_each_thickness_instead_of_a_title(self):
        from openpyxl import load_workbook
        from gui import FORMULA_ROLE
        fields = ('bundle_id', 'thickness', 'material', 'grade', 'treatment', 'board_feet', 'lengths')
        rows = [['B-1', '4/4', 'Poplar', 'FAS', 'Kiln Dried', '320', '8'],
                ['B-2', '4/4', 'Poplar', 'FAS', 'Kiln Dried', '228', '8'],
                ['B-3', '8/4', 'Poplar', 'FAS', 'Kiln Dried', '1,026', '7, 8']]

        def report(profile):
            bundle = source(rows, fields)
            bundle['pack']['id'] = self.bundle_profile.profile['base_pack']
            return apply_profile(bundle, profile)

        titled = report(replace(self.bundle_profile, profile={
            **self.bundle_profile.profile, 'group_heading': 'title'}))
        self.assertEqual(titled['sheet_row_styles'][self.sheet][0], 'group')
        self.assertEqual(titled['sheets'][self.sheet][1][2:6], ['4/4', 'Poplar', 'FAS', 'Kiln Dried'])

        bundle = report(self.bundle_profile)
        main = bundle['sheets'][self.sheet]
        self.assertEqual(bundle['sheet_row_styles'][self.sheet],
                         ['blank', 'data', 'data', 'subtotal', 'blank', 'data', 'subtotal', 'total'])
        self.assertEqual(main[1], [''] * 9)
        self.assertEqual(main[5], [''] * 9)
        self.assertEqual(main[4][2:6], ['4/4', 'Poplar', 'FAS', 'Kiln Dried — Subtotal'])
        self.assertEqual(bundle['sources'][self.sheet][0], [None] * 9)

        window = MainWindow()
        self.addCleanup(window.deleteLater)
        window._set_extraction(bundle)
        # Header is Excel row 4 and the spacer row 5: the subtotal sums the 4/4 bundles only.
        self.assertEqual(window.table.item(3, 6).data(FORMULA_ROLE), '=SUM(G6:G7)')
        self.assertEqual(window.table.item(3, 6).text(), '548')
        self.assertEqual(window.table.item(6, 6).data(FORMULA_ROLE), '=SUM(G10)')
        path = str(Path(self.path).with_suffix('.xlsx'))
        window._write_excel(path)
        sheet = load_workbook(path)['Summit Packing List']
        self.assertEqual(sheet.cell(8, 7).value, '=SUM(G6:G7)')
        for row in (5, 9):
            self.assertTrue(all(sheet.cell(row, c).value in (None, '') for c in range(1, 10)))
            self.assertIsNone(sheet.cell(row, 1).border.bottom.style)
            self.assertTrue(sheet.cell(row, 1).fill.fgColor.rgb.endswith('FFFFFF'))
        self.assertEqual(sheet.cell(6, 1).border.bottom.style, 'thin')

        # Typing into a spacer makes it an ordinary row, counted by its subtotal; undo restores it.
        window.table.item(0, 6).setText('100')
        kinds = window.extraction_bundle['sheet_row_styles'][self.sheet]
        self.assertEqual(kinds[0], 'data')
        self.assertEqual(window.table.item(3, 6).data(FORMULA_ROLE), '=SUM(G5:G7)')
        self.assertEqual(window.table.item(3, 6).text(), '648')
        window.undo()
        self.assertEqual(window.extraction_bundle['sheet_row_styles'][self.sheet][0], 'blank')
        self.assertEqual(window.table.item(3, 6).data(FORMULA_ROLE), '=SUM(G6:G7)')
        self.assertEqual(window.table.item(3, 6).text(), '548')

    def test_scan_flags_on_bundle_values_are_ticked_on_the_report(self):
        from PyQt6.QtGui import QColor
        fields = ('bundle_id', 'thickness', 'material', 'grade', 'treatment', 'board_feet', 'lengths')
        bundle = source([['B-1', '4/4', 'Poplar', 'FAS', 'Kiln Dried', '320', '8'],
                         ['B-2', '4/4', 'Poplar', 'FAS', 'Kiln Dried', '228', '8']], fields)
        bundle['sources']['Invoice'][0][0]['confidence'] = 40           # B-1's ID read poorly
        bundle['sources']['Invoice'][1][5]['issues'] = ['Board feet total check unavailable']
        bundle['pack']['id'] = self.bundle_profile.profile['base_pack']
        apply_profile(bundle, self.bundle_profile)
        marks = bundle['sheet_rechecks'][self.sheet]
        # Body rows: spacer, B-1, B-2, subtotal, total. Only the values shown as read are
        # ticked: Bundle # of B-1 and BF of B-2 — not the worked-out Count, M³ or totals.
        self.assertEqual([(r, c) for r, line in enumerate(marks) for c, marked in enumerate(line) if marked],
                         [(1, 1), (2, 6)])
        window = MainWindow()
        self.addCleanup(window.deleteLater)
        window._set_extraction(bundle)
        yellow = QColor('#FDE68A')
        self.assertEqual(window.table.item(2, 6).background().color(), yellow)
        self.assertNotEqual(window.table.item(2, 7).background().color(), yellow)
        window._switch_sheet('Bundle Data')
        self.assertEqual(window.table.item(1, 5).background().color(), yellow)
        self.assertEqual(window.table.item(0, 0).background().color(), yellow)

    def test_application_preserves_source_and_rejects_incompatible_schema(self):
        bundle = source(ROWS)
        before = copy.deepcopy(bundle)
        apply_profile(bundle, self.profile)
        self.assertEqual(bundle['sheets']['Invoice'], before['sheets']['Invoice'])
        self.assertEqual(bundle['sources']['Invoice'], before['sources']['Invoice'])
        self.assertEqual(bundle['sources']['Bundle Data'][0][5]['text'], '1,000')
        self.assertEqual(bundle['profile']['sheet'], self.sheet)
        self.assertEqual(len(packing_list_loads(bundle)[0][1]), 2)
        with self.assertRaisesRegex(ValueError, 'unknown extracted field'):
            apply_profile(source([row[:-1] for row in ROWS], PACKING_LIST_FIELDS[:-1]), self.profile)

    def test_companion_extraction_pack_feeds_the_profile(self):
        companion = PACK.parent / 'turman-mercer-packing-list'
        fixture = companion / 'tests/synthetic-pages.json'
        if not fixture.is_file():
            self.skipTest('Companion extraction fixture not checked out')
        extraction = load_pack(companion)
        pages = json.loads(fixture.read_text(encoding='utf-8'))
        self.assertEqual(self.bundle_profile.profile['base_pack'], '*')
        self.assertTrue(profile_reads_pack(self.bundle_profile, extraction))
        bundle, _ = extract_pages(pages, pack_id=extraction.id, profile_id=self.bundle_profile.id,
                                  packs=[extraction, self.bundle_profile])
        self.assertEqual(bundle['profile']['sheet'], self.sheet)
        self.assertGreater(len(bundle['sheets'][self.sheet]), 1)
        write_packing_list_pdf(self.path, bundle)
        with pymupdf.open(self.path) as pdf:
            report = '\n'.join(page.get_text() for page in pdf)
        self.assertIn('Subtotal', report)
        self.assertIn('Bundle #', report)
        self.assertIn('Length(s)', report)
        self.assertNotIn('Pieces', report.splitlines())
        self.assertEqual([c['id'] for c in bundle['schemas'][self.sheet]].count('bundle_id'), 1)
        # Invoice rows list products, not bundles: there is no bundle ID to list.
        with self.assertRaisesRegex(ValueError, 'Bundle ID'):
            apply_profile(source(ROWS), self.bundle_profile)

    def test_grouped_summary_matches_reference_style_and_does_not_invent_bundle_data(self):
        page, = self._render(ROWS)
        for text in ('SUMMIT FOREST PRODUCTS', 'PACKING LIST | LOAD TEST-99', '5/4 Ash Select KD',
                     '6/4 Cedar No. 1 Green', '1,250.5', '2.951', '1,350.5', '3.187',
                     'Subtotal', 'TOTAL', 'bundle counts, bundle IDs and lengths not available'):
            self.assertIn(text, page)
        self.assertNotIn('Bundle #', page)
        with pymupdf.open(self.path) as pdf:
            self.assertEqual(tuple(pdf[0].rect), (0, 0, 612, 792))
            self.assertTrue(any(tuple(round(c * 255) for c in d['fill']) == (23, 115, 77)
                                for d in pdf[0].get_drawings() if d['fill']))

    def test_missing_and_invalid_values_are_not_zero_and_zero_is_real(self):
        page, = self._render([ROWS[0], [*ROWS[1][:5], 'bad', '3.5'], [*ROWS[2][:5], '0', '']])
        for text in ('1,000*', '2.360*', '0.000', 'Not available', 'Partial total'):
            self.assertIn(text, page)

    def test_detail_is_optional_and_mixed_summary_is_labelled(self):
        fields = (*PACKING_LIST_FIELDS, *OPTIONAL_DETAIL_LABELS)
        page, = self._render([[*ROWS[0], '', 'SYN-BUNDLE', '10 ft'], [*ROWS[1], '', '', '']], fields)
        for text in ('Bundle #', 'SYN-BUNDLE', '10 ft', 'Not available', 'Summary only', '1,250.5'):
            self.assertIn(text, page)

    def test_multipage_and_multiple_loads_repeat_headers_and_calculate_grand_total(self):
        rows = [['TEST-1', '5/4', f'Test wood {i}', '', '', '100', '1'] for i in range(40)]
        pages = self._render([*rows, ['TEST-2', *ROWS[0][1:]]])
        self.assertGreater(len(pages), 2)
        self.assertTrue(all('Description' in page and 'SUMMIT FOREST PRODUCTS' in page for page in pages))
        self.assertIn('CONTINUED', pages[1])
        self.assertIn('LOAD TEST-2', pages[-1])
        self.assertIn('GRAND TOTAL', pages[-1])
        self.assertIn('5,000', pages[-1])
        self.assertIn('11.799', pages[-1])

    def test_gui_summit_export_without_a_supplier_profile(self):
        window = MainWindow()
        self.addCleanup(window.deleteLater)
        fields = ('bundle_id', 'material', 'thickness', 'grade', 'treatment',
                  'board_feet', 'lengths')
        bundle = source([['TEST-BUNDLE', 'Ash', '5/4', 'Select', 'KD', '500', '8, 10']], fields)
        bundle['pack']['id'] = 'org.example.other-supplier'
        window._set_extraction(bundle)
        with patch.object(window, '_confirm_unverified_export', return_value=True), \
             patch.object(QFileDialog, 'getSaveFileName', return_value=(self.path, '')), \
             patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.No), \
             patch.object(window, '_show_operation_error') as error:
            window.export_data('pdf')
        error.assert_not_called()
        with pymupdf.open(self.path) as pdf:
            page = pdf[0].get_text()
        for value in ('bundle_id', 'TEST-BUNDLE', 'board_feet', '500', 'lengths', '8, 10'):
            self.assertIn(value, page)
        self.assertNotIn('M³', page)
        self.assertNotIn('Summit Packing List', page)

    def test_unprofiled_summary_does_not_acquire_fabricated_bundle_details(self):
        from packinglist import packing_list_export_bundle
        with self.assertRaisesRegex(ValueError, 'needs bundle rows'):
            packing_list_export_bundle(source([ROWS[0]]))

    def test_gui_export_uses_edited_profile_even_when_invoice_is_visible(self):
        window = MainWindow()
        self.addCleanup(window.deleteLater)
        fields = ('bundle_id', 'thickness', 'material', 'grade', 'treatment', 'board_feet', 'lengths')
        bundle = source([['B-1', '5/4', 'Ash', 'Select', 'KD', '1,000', '8']], fields)
        bundle['sources']['Invoice'][0][5]['bbox'] = [1, 2, 3, 4]
        bundle['pack']['id'] = self.bundle_profile.profile['base_pack']
        apply_profile(bundle, self.bundle_profile)
        window._set_extraction(bundle)
        window.table.setCurrentCell(1, 6)
        self.assertIn("'Bundle Data'!F2", window.reference_viewer.text())
        self.assertIn('PDF[page=1; rect=(1.0, 2.0, 3.0, 4.0)]', window.reference_viewer.text())
        window.table.item(1, 6).setText('2,000')
        window._switch_sheet('Invoice')
        with patch.object(window, '_confirm_unverified_export', return_value=True), \
             patch.object(QFileDialog, 'getSaveFileName', return_value=(self.path, '')), \
             patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.No), \
             patch.object(window, '_show_operation_error') as error:
            window.export_data('pdf')
        error.assert_not_called()
        with pymupdf.open(self.path) as pdf:
            page = pdf[0].get_text()
        self.assertIn('2,000', page)
        self.assertIn('Bundle #', page)
        self.assertIn('Invoice', page)
        self.assertIn('Bundle Data', page)
        self.assertNotIn('4.719', page)
        self.assertEqual(list(bundle['sheets'])[0], self.sheet)
        self.assertEqual(bundle['sheets']['Invoice'][1][5], '1,000')
        workbook_path = str(Path(self.path).with_suffix('.xlsx'))
        window._write_excel(workbook_path)
        from openpyxl import load_workbook
        workbook = load_workbook(workbook_path, data_only=False)
        self.assertEqual(workbook.sheetnames[0], 'Summit Packing List')
        main = workbook['Summit Packing List']
        self.assertEqual([main.cell(4, column).value for column in range(1, 10)],
                         ['Count', 'Bundle #', 'Thickness', 'Species', 'Grade', 'Status',
                          'BF', 'M³', 'Length(s)'])
        self.assertEqual(main.cell(6, 7).value, 2000)
        subtotal_rows = [row for row in range(5, main.max_row + 1)
                         if 'Subtotal' in str(main.cell(row, 6).value)]
        self.assertTrue(subtotal_rows)
        self.assertEqual(main.cell(subtotal_rows[0], 3).value, '5/4')
        self.assertTrue(str(main.cell(subtotal_rows[0], 7).value).startswith('=SUM('))
        self.assertIn('Bundle Data', workbook.sheetnames)
        self.assertEqual(workbook['Bundle Data'].cell(2, 6).value, '1,000')
        csv_path = str(Path(self.path).with_suffix('.zip'))
        window._write_csv_bundle(csv_path)
        with zipfile.ZipFile(csv_path) as archive:
            manifest = json.loads(archive.read('summit-export.json'))
            self.assertEqual([sheet['name'] for sheet in manifest['sheets']],
                             ['Summit Packing List', 'Invoice', 'Bundle Data'])
            main_csv = archive.read(manifest['sheets'][0]['file']).decode('utf-8-sig')
            self.assertIn('Count,Bundle #,Thickness,Species,Grade,Status,BF,M³,Length(s)', main_csv)

    def test_dragged_column_order_is_saved_and_exported(self):
        window = MainWindow()
        self.addCleanup(window.deleteLater)
        fields = ('bundle_id', 'thickness', 'material', 'grade', 'treatment', 'board_feet', 'lengths')
        bundle = source([['B-1', '5/4', 'Ash', 'Select', 'KD', '1,000', '8']], fields)
        bundle['pack']['id'] = self.bundle_profile.profile['base_pack']
        apply_profile(bundle, self.bundle_profile)
        window._set_extraction(bundle)
        header = window.table.horizontalHeader()
        header.moveSection(header.visualIndex(3), 1)
        self.assertEqual([c['label'] for c in bundle['schemas'][self.sheet]][:3],
                         ['Count', 'Species', 'Bundle #'])
        self.assertEqual(window.rows[0][:3], ['Count', 'Species', 'Bundle #'])
        self.assertEqual([window.table.horizontalHeaderItem(c).text() for c in range(3)],
                         ['Count', 'Species', 'Bundle #'])

    def test_recheck_uncheck_restores_colour_and_formula_bar_does_math(self):
        window = MainWindow()
        self.addCleanup(window.deleteLater)
        fields = ('bundle_id', 'thickness', 'material', 'grade', 'treatment', 'board_feet', 'lengths')
        bundle = source([['B-1', '5/4', 'Ash', 'Select', 'KD', '1,000', '8'],
                         ['B-2', '5/4', 'Ash', 'Select', 'KD', '500', '8']], fields)
        bundle['pack']['id'] = self.bundle_profile.profile['base_pack']
        apply_profile(bundle, self.bundle_profile)
        window._set_extraction(bundle)
        window.table.setCurrentCell(1, 2)
        item = window.table.item(1, 2)
        window.recheck_cell.setChecked(True)
        window.recheck_cell.setChecked(False)
        self.assertNotEqual(item.background().color().name(), '#000000')
        self.assertEqual(window.formula_bar.text(), item.text())
        # Header is Excel row 4; rows 1 and 2 of the table are the two bundles (rows 6, 7).
        window.table.setCurrentCell(1, 8)
        window.formula_bar.setText('=SUM(G6:G7)*2 + 1')
        window._commit_formula_bar()
        self.assertEqual(window.table.item(1, 8).text(), '3,001')
        window.table.setCurrentCell(1, 7)
        window.table.setCurrentCell(1, 8)
        self.assertEqual(window.formula_bar.text(), '=SUM(G6:G7)*2 + 1')
        from gui import evaluate_formula
        with self.assertRaises(ValueError):
            evaluate_formula('=__import__("os")', lambda c, r: '1')

    def test_gui_generic_pdf_is_unchanged_without_opt_in(self):
        window = MainWindow()
        self.addCleanup(window.deleteLater)
        window._set_extraction(source([ROWS[0]]))
        window._write_pdf(self.path)
        with pymupdf.open(self.path) as pdf:
            self.assertIn('Summit Data Report', pdf[0].get_text())
            self.assertNotIn('PACKING LIST', pdf[0].get_text())
