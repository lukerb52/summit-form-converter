"""Headless structured extraction UI regression tests."""
import copy
import csv
import json
import os
from pathlib import Path
import tempfile
import zipfile
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QFileDialog, QMessageBox
from gui import MainWindow
from savefile import ProjectFile


def bundle():
    source = {'page': 2, 'bbox': [10, 20, 30, 40], 'text': 'raw 12', 'issues': ['uncertain']}
    return {'version': 1, 'kind': 'goodfellow_tally', 'summary': 'Two tallies extracted',
            'sheets': {'Tallies': [['Count'], ['12']], 'Tally detail': [['Count'], ['detail']],
                       'Raw extraction': [['Text'], ['raw 12']]},
            'sources': {'Tallies': [[source]], 'Tally detail': [[None]], 'Raw extraction': [[source]]},
            'warnings': ['Review uncertain values']}


class ExtractionUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.window = MainWindow()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.dispose)

    def dispose(self):
        self.window.unsaved_changes = False
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def test_real_pdf_conversion_to_source_preview(self):
        from testsamples import goodfellow_pdf_bytes
        data = goodfellow_pdf_bytes()
        if data is None:
            self.skipTest('Local sample PDF unavailable')
        pdf = Path(self.temp.name) / 'source.pdf'
        pdf.write_bytes(data)
        from pdftotable import extract_in_subprocess
        output = extract_in_subprocess(str(pdf))
        w = self.window
        w.current_pdf_path = str(pdf)
        w.source_pdf_path = str(pdf)
        w._load_pdf_view(str(pdf))
        w._pdf_finished(output)
        w.crop_toggle.setChecked(True)  # the enlarged crop is opt-in
        self.assertEqual(w.active_sheet, 'Tallies')
        self.assertEqual(w.table.rowCount(), 17)
        self.assertEqual(w.table.item(0, 1).text(), '00827656')
        w._highlight_pdf_cell(0, 1)
        self.app.processEvents()
        self.assertIsNotNone(w.source_preview.pixmap())
        self.assertFalse(w.source_preview.pixmap().isNull())
        self.assertEqual(w._source_selection[0], 0)
        self.assertEqual(w.pdf_view.source_region[0], 0)
        self.assertFalse(w.pdf_view.source_rect().isEmpty())
        w._switch_sheet('Tally detail')
        self.assertEqual(w.table.rowCount(), 469)
        w._switch_sheet('Raw extraction')
        self.assertEqual(w.table.rowCount(), len(w.extraction_bundle['sheets']['Raw extraction']) - 1)
        self.assertGreater(w.table.rowCount(), 0)
        self.assertEqual(w.current_pdf_path, str(pdf))

    def test_scan_flags_are_the_double_check_marks(self):
        import re
        from openpyxl import load_workbook
        from PyQt6.QtGui import QColor
        flagged = {'page': 1, 'bbox': [10, 20, 30, 40], 'text': '12', 'issues': ['Ambiguous OCR']}
        unsure = {'page': 1, 'bbox': [10, 50, 30, 70], 'text': '7', 'confidence': 41}
        sure = {'page': 1, 'bbox': [10, 80, 30, 99], 'text': '5', 'confidence': 96}
        data = {'version': 1, 'kind': 'synthetic',
                'sheets': {'Tallies': [['Count'], ['12'], ['7'], ['5']], 'Other': [['X'], ['y']]},
                'sources': {'Tallies': [[flagged], [unsure], [sure]], 'Other': [[None]]}}
        w = self.window
        w._set_extraction(data)
        # What the scan flags (the Review panel's list) looks exactly like a ✓ mark.
        yellow = QColor('#FDE68A')
        self.assertEqual([w.table.item(r, 0).background().color() == yellow for r in range(3)],
                         [True, True, False])
        self.assertEqual(w.table.item(0, 0).foreground().color().name(), '#7c2d12')
        self.assertIn('Ambiguous OCR', w.table.item(0, 0).toolTip())
        self.assertIn('OCR confidence 41', w.table.item(1, 0).toolTip())
        w.table.setCurrentCell(1, 0)
        self.assertTrue(w.recheck_cell.isChecked())
        w.recheck_cell.setChecked(False)  # compared with the PDF: untick
        self.assertIsNone(w.table.item(1, 0).data(Qt.ItemDataRole.BackgroundRole))
        # An unticked cell stays clear when the sheet is redrawn or the project reopened.
        w._switch_sheet('Other')
        w._switch_sheet('Tallies')
        self.assertIsNone(w.table.item(1, 0).data(Qt.ItemDataRole.BackgroundRole))
        w._set_extraction(json.loads(json.dumps(w.extraction_bundle)))
        self.assertEqual(w.extraction_bundle['sheet_rechecks']['Tallies'], [[True], [False], [False]])
        self.assertIsNone(w.table.item(1, 0).data(Qt.ItemDataRole.BackgroundRole))
        # Exports shade exactly the ticked cells (the PDF used to shade the row below).
        path = str(Path(self.temp.name) / 'marks.xlsx')
        w._write_excel(path)
        sheet = load_workbook(path)['Tallies']
        self.assertEqual([sheet.cell(r, 1).fill.fgColor.rgb[-6:] == 'FDE68A' for r in (2, 3, 4)],
                         [True, False, False])
        with patch('exporters.print_html') as printer:
            w._write_pdf(str(Path(self.temp.name) / 'marks.pdf'))
        html = printer.call_args.args[0]
        cell = {value: re.search(rf'<td style="([^"]*)">{value}</td>', html).group(1)
                for value in ('12', '7', '5')}
        self.assertIn('#FDE68A', cell['12'])
        self.assertNotIn('#FDE68A', cell['7'])
        self.assertNotIn('#FDE68A', cell['5'])
        # Typing a value is checking it (Preferences → Clear double-check mark when cell is edited).
        w.table.item(0, 0).setText('13')
        self.assertFalse(w.extraction_bundle['sheet_rechecks']['Tallies'][0][0])
        self.assertIsNone(w.table.item(0, 0).data(Qt.ItemDataRole.BackgroundRole))
        self.assertIsNone(w.table.item(0, 0).data(Qt.ItemDataRole.ForegroundRole))

    def test_generic_results_explain_supplier_rules_are_disabled(self):
        w = self.window
        w.pack_selector.blockSignals(True)
        w.pack_selector.setCurrentIndex(w.pack_selector.findData('generic'))
        w.pack_selector.blockSignals(False)
        data = bundle()
        original_warnings = copy.deepcopy(data.get('warnings', []))
        w._set_extraction(data)
        self.assertIn('supplier-specific rules are disabled', w.extraction_summary.text())
        self.assertIn('reimport the PDF', w.extraction_summary.text())
        self.assertEqual(data.get('warnings', []), original_warnings)

    def test_review_notes_are_distinguished_from_ocr_values(self):
        data = bundle()
        data['sheets']['Tallies'] = [['Count', 'Review'], ['12', 'First check • Second check']]
        review_source = copy.deepcopy(data['sources']['Tallies'][0][0])
        review_source['issues'] = ['First check', 'Second check']
        data['sources']['Tallies'][0].append(review_source)
        w = self.window
        w._set_extraction(data)
        header = w.table.horizontalHeaderItem(1)
        item = w.table.item(0, 1)
        self.assertIn('not text extracted from the PDF', header.toolTip())
        self.assertIn('not OCR values', item.toolTip())
        self.assertIn('• First check\n• Second check', item.toolTip())
        self.assertNotIn(';', item.toolTip())
        self.assertEqual(item.text(), 'First check • Second check')
        self.assertEqual(w.extraction_bundle['sheets']['Raw extraction'][1], ['raw 12'])

    def test_sheet_edits_and_provenance(self):
        w = self.window
        w._set_extraction(bundle())
        item = w.table.item(0, 0)
        self.assertIn('uncertain', item.toolTip())
        self.assertTrue(item.data(Qt.ItemDataRole.UserRole))
        item.setText('13')
        self.assertIsNone(item.data(Qt.ItemDataRole.UserRole))
        w._switch_sheet('Raw extraction')
        self.assertEqual(w.rows[1], ['raw 12'])
        w._switch_sheet('Tallies')
        self.assertEqual(w.rows[1], ['13'])
        self.assertIsNone(w.table.item(0, 0).data(Qt.ItemDataRole.UserRole))
        self.assertIn('Review uncertain', w.extraction_summary.text())

    def test_structural_changes_do_not_reuse_sources(self):
        w = self.window
        w._set_extraction(bundle())
        w.set_rows([['Count'], ['new'], ['12']])
        w._switch_sheet('Raw extraction')
        w._switch_sheet('Tallies')
        self.assertIsNone(w.table.item(1, 0).data(Qt.ItemDataRole.UserRole))

    def test_pdf_result_keeps_pdf_and_loads_companion(self):
        w = self.window
        path = Path(self.temp.name) / 'data.csv'
        path.write_text('Count\n12\n', encoding='utf-8')
        Path(str(path) + '.extraction.json').write_text(json.dumps(bundle()), encoding='utf-8')
        w.current_pdf_path = w.source_pdf_path = '/source/original.pdf'
        w._pdf_finished(str(path))
        self.assertEqual(w.current_pdf_path, '/source/original.pdf')
        self.assertEqual(w.source_pdf_path, '/source/original.pdf')
        self.assertEqual(w.active_sheet, 'Tallies')
        self.assertEqual(len(w.extraction_bundle['sheets']), 3)
        w.load_csv(str(path))
        self.assertIsNone(w.extraction_bundle)
        self.assertIsNone(w.current_pdf_path)

    def test_save_load_project(self):
        w = self.window
        w._set_extraction(bundle())
        w.table.item(0, 0).setText('15')
        w._switch_sheet('Tally detail')
        project = str(Path(self.temp.name) / 'test.summitfc')
        w.current_savefile = project
        w.save_project()
        state = ProjectFile.load(project).state
        self.assertEqual(state['active_sheet'], 'Tally detail')
        self.assertEqual(state['extraction_bundle']['sheets']['Tallies'][1], ['15'])
        w._clear_extraction()
        w.load_project(project)
        self.assertEqual(w.active_sheet, 'Tally detail')
        w._switch_sheet('Tallies')
        self.assertEqual(w.rows[1], ['15'])
        self.assertIsNone(w.table.item(0, 0).data(Qt.ItemDataRole.UserRole))
        self.assertEqual(w.extraction_bundle['sheets']['Raw extraction'][1], ['raw 12'])

    def test_export_all_sheets_and_active_csv(self):
        w = self.window
        w._set_extraction(bundle())
        w._switch_sheet('Tally detail')
        for kind in ('json', 'csv', 'xlsx'):
            path = str(Path(self.temp.name) / ('export.' + kind))
            # The fixture has review issues, so Summit asks before exporting:
            # confirm the export (Yes), then decline opening the file (No).
            answers = iter([QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No])
            with patch.object(QFileDialog, 'getSaveFileName', return_value=(path, '')), \
                 patch('gui.open_file'), patch('gui.QMessageBox.question', side_effect=lambda *a, **k: next(answers)), \
                 patch('gui.QMessageBox.critical') as error:
                w.export_data(kind)
                error.assert_not_called()
            if kind == 'json':
                data = json.loads(Path(path).read_text())
                self.assertEqual(data['sheets'], bundle()['sheets'])
                self.assertEqual(data['sources']['Raw extraction'], bundle()['sources']['Raw extraction'])
            elif kind == 'csv':
                # CSV export is a ZIP holding one CSV per sheet plus a manifest.
                import io, zipfile
                with zipfile.ZipFile(path) as archive:
                    manifest = json.loads(archive.read('summit-export.json'))
                    files = {sheet['name']: sheet['file'] for sheet in manifest['sheets']}
                    self.assertEqual(set(files), set(bundle()['sheets']))
                    text = archive.read(files['Tally detail']).decode('utf-8-sig')
                    self.assertEqual(list(csv.reader(io.StringIO(text, newline=''))),
                                     bundle()['sheets']['Tally detail'])
            else:
                import pandas as pd
                self.assertEqual(pd.ExcelFile(path).sheet_names, list(bundle()['sheets']))

    def test_new_selection_cancels_pending_source_highlight(self):
        w = self.window
        w._set_extraction(bundle())
        w.current_pdf_path = 'source.pdf'
        w.pdf_view.set_source_region(0, [10, 20, 30, 40])
        with patch.object(w, '_jump_to_source') as jump:
            w._highlight_pdf_cell(0, 0)
            w._highlight_pdf_cell(-1, -1)
            self.app.processEvents()
            jump.assert_not_called()
        self.assertIsNone(w.pdf_view.source_region)
        self.assertIsNone(w._source_selection)

    def test_sourced_click_is_queued(self):
        w = self.window
        w._set_extraction(bundle())
        w.current_pdf_path = 'source.pdf'
        with patch.object(w, '_jump_to_source') as jump:
            w._highlight_pdf_cell(0, 0)
            jump.assert_not_called()
            self.app.processEvents()
            jump.assert_called_once_with(bundle()['sources']['Tallies'][0][0])


if __name__ == '__main__':
    unittest.main()
