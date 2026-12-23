"""Regression coverage for the simplified document workspace."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PyQt6.QtCore import QSettings, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtGui import QAction, QColor
from PyQt6.QtWidgets import QApplication, QLabel, QToolBar

from gui import MainWindow


class WorkspaceUXTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.settings = QSettings(str(Path(self.temp.name) / 'settings.ini'), QSettings.Format.IniFormat)
        self.window = self.make_window()
        self.window.show()
        self.app.processEvents()

    def make_window(self):
        with patch('gui.QSettings', return_value=self.settings):
            window = MainWindow()
        self.addCleanup(self.dispose, window)
        return window

    def dispose(self, window):
        window.sidebar_animation.stop()
        window.unsaved_changes = False
        # Unsaved page edits in step 2 prompt on close just as table edits do;
        # answer here so teardown can never block on a modal dialog.
        from PyQt6.QtWidgets import QMessageBox
        with patch.object(QMessageBox, 'question',
                          return_value=QMessageBox.StandardButton.Discard):
            window.close()
        window.deleteLater()
        self.app.processEvents()

    def test_pack_tally_layout_option_appears_only_for_packs_that_declare_it(self):
        from types import SimpleNamespace
        w = self.window
        option = {'label': 'Bundle tallies', 'default': 'per_bundle',
                  'choices': [{'value': 'per_bundle', 'label': 'One sheet per bundle'},
                              {'value': 'single', 'label': 'All bundles on one sheet'}]}
        tally = SimpleNamespace(id='org.test.tally', version='1.0.0', name='Tally pack',
                                manifest={'type': 'extraction'}, extraction={'options': {'tally_layout': option}})
        plain = SimpleNamespace(id='org.test.plain', version='1.0.0', name='Plain',
                                manifest={'type': 'extraction'}, extraction={})
        with patch('contentpacks.list_packs', return_value=[tally, plain]):
            w._refresh_pack_choices('auto', None)
        w.navigation.setCurrentRow(w.SCAN_STEP)
        self.assertTrue(w.pack_option_selector.isHidden())
        self.assertEqual(w._pack_options(), {})
        w.pack_selector.setCurrentIndex(w.pack_selector.findData('org.test.tally@1.0.0'))
        self.assertTrue(w.pack_option_selector.isVisible())
        self.assertEqual(w._pack_options(), {'tally_layout': 'per_bundle'})
        w.pack_option_selector.setCurrentIndex(w.pack_option_selector.findData('single'))
        self.assertEqual(self.settings.value('pack_option/org.test.tally/tally_layout'), 'single')
        with patch('gui.CamelotThread') as worker, patch.object(w, '_start_worker'):
            w._extract_pdf('x.pdf')
        self.assertEqual(worker.call_args.kwargs['pack_options'], {'tally_layout': 'single'})
        w._unlock_extraction_controls()
        w.pack_selector.setCurrentIndex(w.pack_selector.findData('org.test.plain@1.0.0'))
        self.assertTrue(w.pack_option_selector.isHidden())

    def test_scan_options_are_their_own_step(self):
        w = self.window
        self.assertFalse(any(bar.isVisible() for bar in w.findChildren(QToolBar)))
        # Import no longer carries the settings, only a one-line summary.
        self.assertFalse(w.import_options.isVisible())
        self.assertTrue(w.import_options_summary.isVisible())
        self.assertFalse(hasattr(w, 'import_options_toggle'))
        scan = w.pages.widget(w.SCAN_STEP)
        for control in (w.pack_selector, w.profile_selector, w.ocr_mode, w.ocr_dpi, w.rescan_notice):
            self.assertTrue(scan.isAncestorOf(control))
        w.navigation.setCurrentRow(w.SCAN_STEP)
        self.assertTrue(w.import_options.isVisible())
        w.navigation.setCurrentRow(w.EDIT_STEP)
        self.assertFalse(w.import_options.isVisible())
        # Nothing to extract yet: the step's Extract button waits for a PDF.
        self.assertFalse(w.scan_extract_button.isEnabled())

    def test_edit_toolbar_uses_shared_icon_actions(self):
        w = self.window
        w.set_rows([['Name'], ['Boards']], remember=False)
        w.navigation.setCurrentRow(w.EDIT_STEP)
        bar = w.edit_toolbar
        self.assertTrue(bar.isVisible())
        self.assertEqual(bar.toolButtonStyle(), Qt.ToolButtonStyle.ToolButtonIconOnly)
        groups = [['undo', 'redo'], ['cut', 'copy', 'paste'],
                  ['row_below', 'delete_rows'], ['find', 'replace']]
        expected = []
        for group in groups:
            if expected:
                expected.append(None)
            expected.extend(w.sheet.actions[key] for key in group)
        self.assertEqual([None if a.isSeparator() else a for a in bar.actions()], expected)
        for action in filter(None, expected):
            self.assertFalse(action.icon().isNull())
            self.assertTrue(bar.widgetForAction(action).accessibleName())
            self.assertTrue(action.toolTip())
        icon_key = w.sheet.actions['undo'].icon().cacheKey()
        w.set_theme(not w.dark_mode)
        self.assertNotEqual(w.sheet.actions['undo'].icon().cacheKey(), icon_key)
        w.table.item(0, 0).setText('Oak')
        bar.widgetForAction(w.sheet.actions['undo']).click()
        self.assertEqual(w.rows[1], ['Boards'])
        bar.widgetForAction(w.sheet.actions['redo']).click()
        self.assertEqual(w.rows[1], ['Oak'])

    def test_show_pdf_toggles_the_source_pane(self):
        from PyQt6.QtGui import QPainter, QPdfWriter

        w = self.window
        path = Path(self.temp.name) / 'source.pdf'
        writer = QPdfWriter(str(path))
        painter = QPainter(writer)
        painter.drawText(100, 100, 'Boards')
        painter.end()
        del writer

        w.current_pdf_path = str(path)
        w.set_rows([['Name'], ['Boards'], ['Oak']], remember=False)
        w.navigation.setCurrentRow(w.EDIT_STEP)
        self.assertTrue(w._load_pdf_view(path))
        self.app.processEvents()
        button = w.pdf_visibility_button
        self.assertEqual(button.text(), 'Hide PDF')
        button.click()
        self.assertTrue(w.pdf_dock.isHidden())
        self.assertEqual(button.text(), 'Show PDF')
        w.table.setCurrentCell(1, 0)
        self.app.processEvents()
        self.assertTrue(w.pdf_dock.isHidden())
        button.click()
        self.app.processEvents()
        self.assertTrue(w.pdf_dock.isVisible())
        self.assertGreaterEqual(w.main_splitter.sizes()[2], w.pdf_dock.minimumWidth())
        self.assertEqual(button.text(), 'Hide PDF')

    def test_file_menu_opens_scan_options(self):
        w = self.window
        w.navigation.setCurrentRow(w.EXPORT_STEP)
        file_menu = w.menuBar().actions()[0].menu()
        action = next(a for a in file_menu.actions() if a.text() == 'Scan options…')
        action.trigger()
        self.app.processEvents()
        self.assertEqual(w.navigation.currentRow(), w.SCAN_STEP)
        self.assertTrue(w.import_options.isVisible())
        action.trigger()  # a second time keeps them open
        self.assertTrue(w.import_options.isVisible())

    def test_file_menu_import_items_open_file_picker(self):
        w = self.window
        file_menu = w.menuBar().actions()[0].menu()
        texts = [a.text() for a in file_menu.actions()]
        self.assertEqual(texts[texts.index('Import PDF…'):texts.index('Scan options…') + 1],
                         ['Import PDF…', 'Add PDF to Document…', 'Import CSV…', 'Scan options…'])
        for text, title, pattern in (('Import PDF…', 'Import PDF', '*.pdf'),
                                     ('Import CSV…', 'Import CSV', '*.csv')):
            action = next(a for a in file_menu.actions() if a.text() == text)
            with patch('gui.QFileDialog.getOpenFileName', return_value=('', '')) as picker, \
                    patch.object(w, 'open_path') as open_path:
                action.trigger()
            self.assertEqual(picker.call_args.args[1], title)
            self.assertIn(pattern, picker.call_args.args[3])
            open_path.assert_not_called()  # cancelling the picker changes nothing

    def test_import_summary_and_persistence_follow_settings(self):
        w = self.window
        w.ocr_dpi.setCurrentIndex(w.ocr_dpi.findData(400))
        self.assertIn('400 DPI', w.import_options_summary.text())
        self.assertIn(w.pack_selector.currentText(), w.import_options_summary.text())
        self.assertEqual(self.settings.value('table_ocr_dpi', type=int), 400)
        other = self.make_window()
        self.assertEqual(other.ocr_dpi.currentData(), 400)
        self.assertIn('400 DPI', other.import_options_summary.text())

    def test_raw_ocr_columns_are_optional_and_keep_the_evidence(self):
        w = self.window
        data = {
            'sheets': {'Bundle details': [['Width (in)', 'Width OCR'], ['6', '6"']],
                       'Raw extraction': [['Page', 'Text'], ['1', '6"']]},
            'schemas': {'Bundle details': [{'id': 'row_label', 'label': 'Width (in)'},
                                           {'id': 'row_label_raw', 'label': 'Width OCR'}]},
        }
        w._set_extraction(data, active='Bundle details')
        self.assertFalse(w.raw_ocr_columns_action.isChecked())
        self.assertFalse(w.table.isColumnHidden(0))
        self.assertTrue(w.table.isColumnHidden(1))
        self.assertEqual(w.rows[1], ['6', '6"'])
        w.unsaved_changes = False
        w.raw_ocr_columns_action.trigger()
        self.assertFalse(w.table.isColumnHidden(1))
        self.assertFalse(w.unsaved_changes)
        other = self.make_window()
        self.assertTrue(other.raw_ocr_columns_action.isChecked())
        w.raw_ocr_columns_action.trigger()
        w._switch_sheet('Raw extraction')
        self.assertFalse(w.table.isColumnHidden(1))
        w._switch_sheet('Bundle details')
        self.assertTrue(w.table.isColumnHidden(1))

    def test_programmatic_pack_refresh_updates_import_summary(self):
        w = self.window
        w._refresh_pack_choices('generic', None)
        self.assertIn('Generic table', w.import_options_summary.text())
        self.assertIn(w.profile_selector.currentText(), w.import_options_summary.text())
        w._refresh_pack_choices('auto', None)
        self.assertIn('Next PDF: Auto', w.import_options_summary.text())

    def test_chat_assistant_is_gone_and_reocr_button_replaces_it(self):
        w = self.window
        for name in ('assistant_card', 'assistant_toggle', 'ai_chat', 'ai_input', 'ask_ai'):
            self.assertFalse(hasattr(w, name), name)
        w.set_rows([['Name'], ['Boards']], remember=False)
        w.navigation.setCurrentRow(w.EDIT_STEP)
        self.assertTrue(w.reocr_button.isVisible())
        self.assertEqual(w.reocr_button.text(), 'Run Tesseract on Selected')

    def reocr_window(self):
        w = self.window
        w.source_pdf_path = self.make_pdf('source.pdf')
        w.set_rows([['ID', 'BF'], ['2008008', '1235'], ['2016649', '320']], remember=False)
        w.navigation.setCurrentRow(w.EDIT_STEP)
        for row, top in ((0, 100), (1, 120)):
            for column, left in ((0, 50), (1, 150)):
                w.table.item(row, column).setData(
                    Qt.ItemDataRole.UserRole, {'page': 1, 'bbox': [left, top, left + 60, top + 12]})
        return w

    def run_reocr(self, w, readings, answer):
        from PyQt6.QtWidgets import QMessageBox
        w.table.clearSelection()
        w.table.setCurrentCell(0, 0)
        w.table.item(0, 0).setSelected(True)
        w.table.item(0, 1).setSelected(True)
        sent = {}

        def reread(path, sources, cancel=None, florence_model_dir=None):
            sent.update(sources)
            sent['reader'] = florence_model_dir
            return readings

        with patch('guidedocr.reread_cells', side_effect=reread), \
                patch.object(QMessageBox, 'question', return_value=answer) as question:
            w.run_tesseract_on_selected()
            w._reocr_worker and w._reocr_worker.wait(5000)
            for _ in range(20):
                self.app.processEvents()
                if getattr(w, '_reocr_worker', None) is None:
                    break
        return sent, question

    def test_reocr_keeps_warnings_and_pdf_links_on_an_extraction(self):
        from PyQt6.QtWidgets import QMessageBox
        w = self.window
        w.source_pdf_path = w.current_pdf_path = self.make_pdf('source.pdf')
        box = lambda x, y, issues=(): {'page': 1, 'bbox': [x, y, x + 60, y + 12],
                                       'text': '', 'issues': list(issues)}
        bundle = {
            'version': 1, 'kind': 'synthetic', 'primary_sheet': 'Bundles',
            'schemas': {'Bundles': [{'id': 'bundle_id'}, {'id': 'board_feet'}]},
            'sheets': {'Bundles': [['Bundle ID', 'Board Feet'],
                                   ['2008008', '1235'], ['2016649', '320']]},
            'sources': {'Bundles': [[box(50, 100, ['OCR confidence 59']), box(150, 100)],
                                    [box(50, 120), box(150, 120, ['Board Feet total check unavailable'])]]}}
        w._set_extraction(bundle)
        w.navigation.setCurrentRow(w.EDIT_STEP)
        marked = QColor('#FDE68A')  # the scan's warnings are ✓ double-check marks
        self.assertEqual(w.table.item(1, 1).background().color(), marked)
        self.run_reocr(w, {(0, 0): '2009008', (0, 1): '1235'}, QMessageBox.StandardButton.Yes)
        self.assertEqual(w.rows[1], ['2009008', '1235'])
        # Every cell still knows its PDF location, so the highlighter keeps working.
        for row in range(2):
            for column in range(2):
                self.assertIsInstance(w.table.item(row, column).data(Qt.ItemDataRole.UserRole), dict)
        # Untouched warnings stay marked; the accepted cell is a user decision.
        self.assertEqual(w.table.item(1, 1).background().color(), marked)
        self.assertNotEqual(w.table.item(0, 0).background().color(), marked)
        self.assertFalse(w.extraction_bundle['sheet_rechecks']['Bundles'][0][0])
        self.assertEqual(w.table.item(0, 0).data(Qt.ItemDataRole.UserRole)['reocr_previous'], '2008008')
        with patch.object(w, '_jump_to_source') as jump:
            w.table.setCurrentCell(1, 1)
            for _ in range(5):
                self.app.processEvents()
        jump.assert_called()
        self.assertTrue(w.recheck_cell.isChecked())
        # Undo restores the text and the original warning.
        w.undo()
        self.assertEqual(w.rows[1], ['2008008', '1235'])
        self.assertEqual(w.table.item(0, 0).background().color(), marked)
        w.unsaved_changes = False

    def test_reocr_proposes_and_applies_only_after_confirmation(self):
        from PyQt6.QtWidgets import QMessageBox
        w = self.reocr_window()
        readings = {(0, 0): '2009008', (0, 1): '1235'}
        sent, question = self.run_reocr(w, readings, QMessageBox.StandardButton.No)
        self.assertEqual(set(sent) - {'reader'}, {(0, 0), (0, 1)})
        self.assertIsNone(sent['reader'])
        question.assert_called_once()
        self.assertIn('2008008 → 2009008', question.call_args.args[2])
        self.assertNotIn('1235 →', question.call_args.args[2])  # agreement is not a change
        self.assertEqual(w.rows[1], ['2008008', '1235'])  # declined: unchanged
        self.run_reocr(w, readings, QMessageBox.StandardButton.Yes)
        self.assertEqual(w.rows[1], ['2009008', '1235'])
        self.assertTrue(w.unsaved_changes)
        w.undo()
        self.assertEqual(w.rows[1], ['2008008', '1235'])
        w.unsaved_changes = False

    def enable_florence(self, w=None):
        (w or self.window).experimental_florence_action.setChecked(True)
        self.app.processEvents()

    def test_florence_is_hidden_until_enabled_in_preferences(self):
        from tableocr import FLORENCE_RECOGNITION, AUTO_RECOGNITION
        w = self.window
        w.navigation.setCurrentRow(w.SCAN_STEP)
        index = w.ocr_mode.findData(FLORENCE_RECOGNITION)
        self.assertFalse(self.settings.value('experimental_florence', False, type=bool))
        self.assertTrue(w.ocr_mode.view().isRowHidden(index))
        self.assertTrue(w.scan_florence_fallback.isHidden())
        self.assertTrue(w.florence_cells_button.isHidden())
        self.assertTrue(w.guided_review.florence_fallback.isHidden())
        self.assertTrue(w.scan_tesseract_reread.isVisible())
        with patch('gui.CamelotThread') as worker, patch.object(w, '_start_worker'):
            w._extract_pdf('x.pdf')
        self.assertNotIn('florence_fallback', worker.call_args.kwargs)
        w._unlock_extraction_controls()

        self.enable_florence()
        self.assertTrue(self.settings.value('experimental_florence', type=bool))
        self.assertFalse(w.ocr_mode.view().isRowHidden(index))
        self.assertTrue(w.scan_florence_fallback.isVisible())
        self.assertFalse(w.florence_cells_button.isHidden())
        self.assertFalse(w.guided_review.florence_fallback.isHidden())

        w.ocr_mode.setCurrentIndex(index)
        w.scan_florence_fallback.setChecked(True)
        w.experimental_florence_action.setChecked(False)
        self.assertNotEqual(w.ocr_mode.currentData(), FLORENCE_RECOGNITION)
        self.assertNotEqual(w.ocr_mode.currentData(), AUTO_RECOGNITION)
        self.assertFalse(w.scan_florence_fallback.isChecked())
        self.assertTrue(w.florence_cells_button.isHidden())

    def test_florence_button_reads_selected_cells_with_florence(self):
        from PyQt6.QtWidgets import QMessageBox
        w = self.reocr_window()
        self.enable_florence(w)
        w.table.clearSelection()
        w.table.setCurrentCell(0, 0)
        sent = {}

        def reread(path, sources, cancel=None, florence_model_dir=None):
            sent.update(sources=sources, model=florence_model_dir)
            return {(0, 0): '2009008'}

        with patch.object(w, '_florence_problem', return_value=None), \
                patch.object(w, '_florence_model_dir', return_value='/models/Florence'), \
                patch('guidedocr.reread_cells', side_effect=reread), \
                patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.No) as question:
            w.florence_cells_button.click()
            w._reocr_worker and w._reocr_worker.wait(5000)
            for _ in range(20):
                self.app.processEvents()
                if w._reocr_worker is None:
                    break
        self.assertEqual(sent['model'], '/models/Florence')
        self.assertIn('Florence-2', question.call_args.args[1])
        self.assertIn('drop or invent', question.call_args.args[2])
        with patch.object(w, '_florence_problem', return_value='Install Florence.'), \
                patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.No), \
                patch('guidedocr.reread_cells') as unused:
            w.run_florence_on_selected()
        unused.assert_not_called()

    def test_tesseract_reread_is_on_by_default_and_reaches_extraction(self):
        w = self.window
        self.assertTrue(w.scan_tesseract_reread.isChecked())
        with patch('gui.CamelotThread') as worker, patch.object(w, '_start_worker'):
            w._extract_pdf('x.pdf')
        self.assertTrue(worker.call_args.kwargs['tesseract_reread'])
        w._unlock_extraction_controls()
        w.scan_tesseract_reread.setChecked(False)
        self.assertFalse(self.settings.value('tesseract_reread', type=bool))
        with patch('gui.CamelotThread') as worker, patch.object(w, '_start_worker'):
            w._extract_pdf('x.pdf')
        self.assertFalse(worker.call_args.kwargs['tesseract_reread'])
        w._unlock_extraction_controls()

    def test_reocr_needs_cells_with_a_pdf_location(self):
        from PyQt6.QtWidgets import QMessageBox
        w = self.window
        w.source_pdf_path = self.make_pdf('source.pdf')
        w.set_rows([['ID'], ['typed by hand']], remember=False)
        w.table.setCurrentCell(0, 0)
        with patch.object(QMessageBox, 'information') as info, \
                patch('guidedocr.reread_cells') as reread:
            w.run_tesseract_on_selected()
        reread.assert_not_called()
        self.assertIn('recorded location', info.call_args.args[2])

    def test_empty_header_and_next_action(self):
        w = self.window
        self.assertEqual(w.document_header.document_name.text(), 'No document open')
        # Nothing is open, so the first step offers the import itself: Organize PDF
        # would only show an empty organizer.
        self.assertEqual(w.document_header.next_action.text(), 'Import PDF')
        self.assertEqual(w._document_next_step, w.import_pdf)
        with patch('prompter.open_file_name', return_value=('', '')) as choosing:
            QTest.mouseClick(w.document_header.next_action, Qt.MouseButton.LeftButton)
        choosing.assert_called_once()
        self.assertEqual(w.navigation.currentRow(), 0)
        w.navigation.setCurrentRow(w.EXPORT_STEP)
        self.assertEqual(w.document_header.next_action.text(), 'Import a document')
        QTest.mouseClick(w.document_header.next_action, Qt.MouseButton.LeftButton)
        self.assertEqual(w.navigation.currentRow(), 0)

    def test_header_tracks_csv_edit_save_and_reopen(self):
        w = self.window
        csv = Path(self.temp.name) / '<sample>.csv'
        csv.write_text('Name,Qty\nBoards,12\n', encoding='utf-8')
        self.assertTrue(w.load_csv(str(csv)))
        self.assertEqual(w.document_header.document_name.text(), csv.name)
        self.assertEqual(w.document_header.document_name.textFormat(), Qt.TextFormat.PlainText)
        self.assertIn('Not saved as a project', w.document_header.document_state.text())
        self.assertIn('no source PDF linked', w.document_header.document_state.text())
        w.table.item(0, 1).setText('13')
        self.assertIn('Unsaved changes', w.document_header.document_state.text())
        project = Path(self.temp.name) / 'saved.summitfc'
        with patch('gui.QFileDialog.getSaveFileName', return_value=(str(project), '')):
            self.assertTrue(w.save_project())
        self.assertEqual(w.document_header.document_name.text(), project.name)
        self.assertIn('Project saved', w.document_header.document_state.text())
        self.assertTrue(w.load_project(str(project)))
        self.assertEqual(w.document_header.document_name.text(), project.name)
        self.assertIn('Project saved', w.document_header.document_state.text())

    def test_review_status_never_implies_validation(self):
        w = self.window
        w.set_rows([['Name'], ['Boards']], remember=False)
        w.source_pdf_path = '/missing/source.pdf'
        w.active_sheet = 'Table 2'
        with patch.object(w, '_open_review_count', return_value=3):
            w.unsaved_changes = True
            self.assertIn('3 source checks to review', w.document_header.document_state.text())
            self.assertIn('Sheet: Table 2', w.document_header.document_state.text())
            self.assertEqual(w.document_header.next_action.text(), 'Edit data')
        with patch.object(w, '_open_review_count', return_value=0):
            w._refresh_document_header()
            self.assertIn('do not verify every value', w.document_header.document_state.text())

    def test_header_tracks_navigation_and_busy_state(self):
        w = self.window
        w.set_rows([['Name'], ['Boards']], remember=False)
        self.assertEqual(w.document_header.next_action.text(), 'Edit data')
        QTest.mouseClick(w.document_header.next_action, Qt.MouseButton.LeftButton)
        self.assertEqual(w.navigation.currentRow(), w.EDIT_STEP)
        self.assertEqual(w.document_header.next_action.text(), 'Prepare export')
        w._set_busy('Reading document…', True)
        self.assertIn('Reading document…', w.document_header.document_state.text())
        self.assertFalse(w.document_header.next_action.isEnabled())
        w._set_busy('Ready', False)
        self.assertTrue(w.document_header.next_action.isEnabled())
        self.assertNotIn('Reading document…', w.document_header.document_state.text())
        QTest.mouseClick(w.document_header.next_action, Qt.MouseButton.LeftButton)
        self.assertEqual(w.navigation.currentRow(), w.EXPORT_STEP)
        self.assertTrue(w.document_header.isVisible())

    def test_open_path_stages_pdf_before_extraction_but_csv_opens_in_edit(self):
        from PyQt6.QtGui import QPainter, QPdfWriter
        from pdforganizer import PageOrganizer

        w = self.window
        path = str(Path(self.temp.name) / 'input.pdf')
        writer = QPdfWriter(path)
        painter = QPainter(writer)
        painter.drawText(20, 40, 'Example')
        painter.end()
        del writer
        csv = Path(self.temp.name) / 'input.csv'
        csv.write_text('Item,Qty\nBoards,12\n', encoding='utf-8')

        with patch.object(PageOrganizer, 'start', autospec=True, side_effect=PageOrganizer.start) as start, \
                patch.object(w, '_extract_pdf') as extract:
            w.open_path(path)
            start.assert_called_once_with(w.findChild(PageOrganizer), path)
            # A PDF lands on Import, where its preview and title confirm it.
            self.assertEqual(w.pages.currentIndex(), 0)
            extract.assert_not_called()

            w.open_path(str(csv))
            self.assertEqual(w.pages.currentIndex(), w.EDIT_STEP)
            self.assertEqual(w.rows, [['Item', 'Qty'], ['Boards', '12']])
            self.assertEqual(start.call_count, 1)
            extract.assert_not_called()

    def test_header_reports_a_pdf_staged_in_step_two(self):
        from PyQt6.QtGui import QPainter, QPdfWriter
        from PyQt6.QtWidgets import QMessageBox

        w = self.window
        path = str(Path(self.temp.name) / 'scan.pdf')
        writer = QPdfWriter(path)
        painter = QPainter(writer)
        painter.drawText(20, 40, 'Example')
        painter.end()
        del writer

        # This test ends with unsaved page edits, which prompts on close.
        discard = patch.object(QMessageBox, 'question',
                               return_value=QMessageBox.StandardButton.Discard)
        discard.start()
        self.addCleanup(discard.stop)

        self.assertEqual(w.document_header.document_name.text(), 'No document open')
        w.open_path(path)
        # A PDF is open, even though extraction has not run; the header said
        # "No document open" here and offered to import the file again.
        self.assertEqual(w.document_header.document_name.text(), 'scan.pdf')
        self.assertIn('staged', w.document_header.document_state.text())
        # The header walks the steps: Organize, then Scan options, then extract.
        self.assertEqual(w.document_header.next_action.text(), 'Organize PDF')
        w.document_header.next_action.click()
        self.assertEqual(w.navigation.currentRow(), w.ORGANIZE_STEP)
        self.assertEqual(w.document_header.next_action.text(), 'Scan options')

        w.organizer.select(0)
        w.organizer._rotate(90)
        self.assertIn('unsaved page edits', w.document_header.document_state.text())

        # The organizer's own Next button goes to Scan options; nothing is extracted.
        with patch.object(type(w.organizer), 'continue_to_extraction') as go:
            w.organizer.actions_by_key['continue'].trigger()
        go.assert_not_called()
        self.assertEqual(w.navigation.currentRow(), w.SCAN_STEP)
        self.assertTrue(w.scan_extract_button.isEnabled())

        # On Scan options, both the header and the step's button publish the plan.
        self.assertEqual(w.document_header.next_action.text(), 'Extract data')
        with patch.object(type(w.organizer), 'continue_to_extraction') as go:
            w.document_header.next_action.click()
            w.scan_extract_button.click()
        self.assertEqual(go.call_count, 2)

        w.organizer._undo()
        self.assertNotIn('unsaved page edits', w.document_header.document_state.text())

    def test_scan_resolution_defaults_to_auto_and_follows_the_ocr_mode(self):
        from tableocr import AUTO_DPI, DPI_CHOICES
        w = self.window
        choices = [(w.ocr_dpi.itemText(i), w.ocr_dpi.itemData(i))
                   for i in range(w.ocr_dpi.count())]
        self.assertEqual([data for _, data in choices], [AUTO_DPI, *DPI_CHOICES])
        # Comparing resolutions is the default: no single DPI is reliably best.
        self.assertEqual(w.ocr_dpi.currentData(), AUTO_DPI)
        self.assertIn('Auto', w.ocr_dpi.currentText())
        self.assertIn(w.ocr_dpi.currentText(), w.import_options_summary.text())

        # Only table-aware OCR renders pages itself, so only it has a resolution.
        w.ocr_mode.setCurrentIndex(w.ocr_mode.findData(True))
        self.assertTrue(w.ocr_dpi.isEnabled())
        w.ocr_mode.setCurrentIndex(w.ocr_mode.findData(False))
        self.assertFalse(w.ocr_dpi.isEnabled())
        self.assertIn('table-aware', w.ocr_dpi.toolTip())

        # The choice persists, and Auto reaches the extractor as the sentinel.
        w.ocr_mode.setCurrentIndex(w.ocr_mode.findData(True))
        w.ocr_dpi.setCurrentIndex(w.ocr_dpi.findData(400))
        self.assertEqual(self.settings.value('table_ocr_dpi', type=int), 400)
        w.ocr_dpi.setCurrentIndex(w.ocr_dpi.findData(AUTO_DPI))
        self.assertEqual(self.settings.value('table_ocr_dpi', type=int), AUTO_DPI)

    def test_text_recognition_defaults_to_auto_and_migrates_the_old_setting(self):
        from tableocr import AUTO_RECOGNITION, FLORENCE_RECOGNITION
        w = self.window
        self.assertEqual([w.ocr_mode.itemData(i) for i in range(w.ocr_mode.count())],
                         [AUTO_RECOGNITION, False, True, FLORENCE_RECOGNITION])
        self.assertEqual(w.ocr_mode.currentData(), AUTO_RECOGNITION)
        # Auto still renders pages itself, so scan resolution stays live.
        self.assertTrue(w.ocr_dpi.isEnabled())
        self.assertIn(w.ocr_mode.currentText(), w.import_options_summary.text())

        # A mode that was chosen before this option existed must keep meaning
        # what it did; only an unset value picks up the new default.
        for stored, expected in ((None, AUTO_RECOGNITION), ('true', True), ('false', False),
                                 (True, True), (False, False), ('auto', AUTO_RECOGNITION),
                                 ('florence', FLORENCE_RECOGNITION)):
            if stored is None:
                self.settings.remove('table_ocr')
            else:
                self.settings.setValue('table_ocr', stored)
            self.assertEqual(w._stored_recognition_mode(), expected, f'stored={stored!r}')

    def test_auto_recognition_reaches_the_extractor_unchanged(self):
        from tableocr import AUTO_RECOGNITION
        w = self.window
        w.ocr_mode.setCurrentIndex(w.ocr_mode.findData(AUTO_RECOGNITION))
        with patch('gui.CamelotThread') as worker, patch.object(w, '_start_worker'):
            w._extract_pdf('x.pdf')
        # Coercing the mode to True here would silently drop the comparison.
        self.assertEqual(worker.call_args.kwargs['table_ocr'], AUTO_RECOGNITION)

        w.ocr_mode.setCurrentIndex(w.ocr_mode.findData(False))
        with patch('gui.CamelotThread') as worker, patch.object(w, '_start_worker'):
            w._extract_pdf('x.pdf')
        self.assertNotIn('table_ocr', worker.call_args.kwargs)

    def test_florence_fallback_is_visible_in_scan_options_and_synced(self):
        from tableocr import AUTO_RECOGNITION
        w = self.window
        self.enable_florence()
        w.navigation.setCurrentRow(w.SCAN_STEP)
        scan = w.scan_florence_fallback
        review = w.guided_review.florence_fallback
        self.assertTrue(scan.isVisible())
        self.assertFalse(scan.isChecked())
        self.assertFalse(review.isChecked())
        self.assertTrue(w.florence_row.isHidden())
        with patch('florenceocr.runtime_available', return_value=False):
            scan.click()
        self.assertTrue(review.isChecked())
        self.assertTrue(w.florence_setup_button.isVisible())
        with patch('dependency_dialog.DependencyDialog') as dialog, \
                patch('florenceocr.runtime_available', return_value=True), \
                patch.object(w, '_florence_model_dir', return_value='/models/Florence'):
            w.florence_setup_button.click()
        dialog.assert_called_once_with(w)
        dialog.return_value.exec.assert_called_once()
        self.assertTrue(w.florence_setup_button.isHidden())
        self.assertEqual(w.ocr_mode.currentData(), AUTO_RECOGNITION)
        w.source_pdf_path = self.make_pdf('fallback-source.pdf')
        w.navigation.setCurrentRow(w.EDIT_STEP)
        w._refresh_document_header()
        w.source_checks_toggle.click()
        self.assertTrue(review.isVisible())
        self.assertFalse(w.guided_review.selected().get('region'))
        review.click()
        self.assertFalse(scan.isChecked())
        w.navigation.setCurrentRow(w.SCAN_STEP)
        self.assertTrue(w.florence_row.isHidden())

    def test_florence_is_marked_experimental_and_shown_only_when_chosen(self):
        from tableocr import AUTO_RECOGNITION, FLORENCE_RECOGNITION
        w = self.window
        self.enable_florence()
        w.show()
        w.navigation.setCurrentRow(w.SCAN_STEP)
        index = w.ocr_mode.findData(FLORENCE_RECOGNITION)
        self.assertIn('experimental', w.ocr_mode.itemText(index).lower())
        self.assertFalse(w.florence_warning.isVisible())
        self.assertFalse(w._import_form.labelForField(w.florence_row).isVisible())

        with patch('florenceocr.runtime_available', return_value=True), \
                patch('florenceocr.discover_model_dir', return_value=None):
            self.settings.remove('florence_model_dir')
            w.ocr_mode.setCurrentIndex(index)
            self.assertTrue(w.florence_warning.isVisible())
            self.assertTrue(w.florence_row.isVisible())
            self.assertIn('Experimental', w.florence_warning.text())
            self.assertIn('download the model', w.florence_warning.text())
            # Florence renders pages itself, so scan resolution stays live, and
            # the summary names the one resolution it really uses.
            self.assertTrue(w.ocr_dpi.isEnabled())
            self.assertIn('Florence-2', w.import_options_summary.text())
            self.assertIn('300 DPI', w.import_options_summary.text())

        w.ocr_mode.setCurrentIndex(w.ocr_mode.findData(AUTO_RECOGNITION))
        self.assertFalse(w.florence_warning.isVisible())

    def test_florence_without_a_model_never_starts_or_falls_back(self):
        from tableocr import FLORENCE_RECOGNITION
        w = self.window
        self.enable_florence()
        w.ocr_mode.setCurrentIndex(w.ocr_mode.findData(FLORENCE_RECOGNITION))
        self.settings.remove('florence_model_dir')
        with patch('florenceocr.runtime_available', return_value=True), \
                patch('florenceocr.discover_model_dir', return_value=None), \
                patch('gui.CamelotThread') as worker, \
                patch.object(w, '_show_operation_error') as error:
            w._extract_pdf('x.pdf')
        worker.assert_not_called()
        self.assertIn('Florence-2', error.call_args.args[1])
        # The refusal leaves nothing locked.
        self.assertFalse(hasattr(w, '_extraction_controls'))
        self.assertTrue(w.import_options.isEnabled())

    def test_florence_reaches_the_extractor_with_its_model(self):
        import tempfile
        from tableocr import FLORENCE_RECOGNITION
        w = self.window
        self.enable_florence()
        with tempfile.TemporaryDirectory() as model:
            Path(model, 'config.json').write_text('{}')
            Path(model, 'model.safetensors').write_bytes(b'')
            self.settings.setValue('florence_model_dir', model)
            w.ocr_mode.setCurrentIndex(w.ocr_mode.findData(FLORENCE_RECOGNITION))
            with patch('florenceocr.runtime_available', return_value=True), \
                    patch('gui.CamelotThread') as worker, patch.object(w, '_start_worker'):
                w._extract_pdf('x.pdf')
            kwargs = worker.call_args.kwargs
            self.assertEqual(kwargs['table_ocr'], FLORENCE_RECOGNITION)
            self.assertEqual(kwargs['florence_model_dir'], str(Path(model).resolve()))
            w._unlock_extraction_controls()

    def make_pdf(self, name, pages=1):
        import pymupdf
        path = Path(self.temp.name) / name
        with pymupdf.open() as doc:
            for i in range(pages):
                doc.new_page().insert_text((40, 60), f'{name}{i}')
            doc.save(str(path))
        return str(path)

    def test_scan_step_extracts_newly_staged_pdf_instead_of_old_source(self):
        w = self.window
        w.source_pdf_path = self.make_pdf('previous.pdf')
        w.set_rows([['Name'], ['Boards']], remember=False)
        w.open_path(self.make_pdf('next.pdf'))
        w.navigation.setCurrentRow(w.SCAN_STEP)
        self.assertEqual(w.document_header.next_action.text(), 'Extract data')
        with patch.object(w, 'load_pdf') as extract:
            w.scan_extract_button.click()
        extract.assert_called_once_with(w.organizer.staged_path())
        self.assertEqual(Path(extract.call_args.args[0]).name, 'next.pdf')

    def test_imported_pdf_previews_on_step_one_with_its_title(self):
        w = self.window
        self.assertTrue(w.import_preview.isHidden())
        self.assertFalse(w.add_pdf_button.isEnabled())   # nothing to add to yet
        w.open_path(self.make_pdf('invoice.pdf', 2))
        self.assertEqual(w.navigation.currentRow(), w.IMPORT_STEP)
        self.assertFalse(w.import_preview.isHidden())
        self.assertEqual(w.import_preview_title.text(), 'invoice.pdf')
        self.assertIn('2 pages staged', w.import_preview_detail.text())
        self.assertIn('scan options', w.import_preview_detail.text())
        self.assertIs(w.import_preview_view.document(), w.organizer.document)
        self.assertTrue(w.add_pdf_button.isEnabled())
        self.assertEqual(w.document_header.next_action.text(), 'Organize PDF')

    def test_add_pdf_concatenates_new_pdf_starts_fresh(self):
        from PyQt6.QtWidgets import QMessageBox
        w = self.window
        first, second = self.make_pdf('a.pdf', 2), self.make_pdf('b.pdf', 1)
        w.open_path(first)
        with patch('gui.QFileDialog.getOpenFileNames', return_value=([second], '')):
            w.add_pdf()
        self.assertEqual(len(w.organizer._plan), 3)
        self.assertEqual(w.navigation.currentRow(), 1)   # arrange the spliced pages
        self.assertIn('from 2 PDFs', w.import_preview_detail.text())

        fresh = self.make_pdf('c.pdf', 1)
        with patch('gui.QFileDialog.getOpenFileName', return_value=(fresh, '')), \
                patch.object(QMessageBox, 'question',
                             return_value=QMessageBox.StandardButton.Discard) as asked:
            w.import_pdf()
        asked.assert_called_once()      # the unsaved splice is offered first
        self.assertEqual(len(w.organizer._plan), 1)
        self.assertEqual(w.import_preview_title.text(), 'c.pdf')

    def test_changing_ocr_settings_after_extraction_offers_a_rescan(self):
        from tableocr import AUTO_DPI
        w = self.window
        w.source_pdf_path = w.current_pdf_path = self.make_pdf('scan.pdf')
        w.set_rows([['A'], ['1']], remember=False)
        w._extraction_choice = w._current_choice()
        w._extraction_ocr = w._ocr_choice()
        w.unsaved_changes = False
        w._update_rescan_notice()
        self.assertTrue(w.rescan_notice.isHidden())
        w.ocr_mode.setCurrentIndex(w.ocr_mode.findData(True))
        w.ocr_dpi.setCurrentIndex(w.ocr_dpi.findData(400))
        self.assertFalse(w.rescan_notice.isHidden())
        self.assertIn('Text recognition settings changed', w.rescan_title.text())
        # Choosing the settings it was extracted with withdraws the offer.
        mode, dpi, fallback, reread, _ = w._extraction_ocr
        w.ocr_mode.setCurrentIndex(w.ocr_mode.findData(mode))
        w.ocr_dpi.setCurrentIndex(w.ocr_dpi.findData(dpi if dpi is not None else AUTO_DPI))
        self.assertTrue(w.rescan_notice.isHidden())
        # Toggling the automatic Tesseract re-read changes extraction, so it offers a rescan.
        w.scan_tesseract_reread.setChecked(not reread)
        self.assertFalse(w.rescan_notice.isHidden())
        w.scan_tesseract_reread.setChecked(reread)
        self.assertTrue(w.rescan_notice.isHidden())

    def test_extraction_leaves_preview_interactive(self):
        w = self.window
        w.open_path(self.make_pdf('scan.pdf', 2))
        with patch.object(w, '_start_worker'):
            w._extract_pdf(w.organizer.staged_path())
        self.assertTrue(w.isEnabled())
        self.assertTrue(w.import_preview_view.isEnabled())
        w.import_preview_arrange.click()
        self.assertEqual(w.navigation.currentRow(), 1)
        w.organizer.select(1)
        self.assertTrue(w.organizer.actions_by_key['zoom_in'].isEnabled())
        self.assertFalse(w.organizer.actions_by_key['remove'].isEnabled())
        self.assertFalse(w.document_header.next_action.isEnabled())
        w._worker_error('cancelled')
        self.assertTrue(w.organizer.actions_by_key['remove'].isEnabled())
        self.assertTrue(w.document_header.next_action.isEnabled())

    def test_fallback_checkbox_makes_extraction_reread_failed_cells(self):
        w = self.window
        self.enable_florence()
        w.scan_florence_fallback.setChecked(True)
        with patch('florenceocr.runtime_available', return_value=True), \
                patch.object(w, '_florence_model_dir', return_value='/models/Florence'), \
                patch('gui.CamelotThread') as worker, patch.object(w, '_start_worker'):
            w._extract_pdf('x.pdf')
        kwargs = worker.call_args.kwargs
        self.assertTrue(kwargs['florence_fallback'])
        self.assertEqual(kwargs['florence_model_dir'], '/models/Florence')
        # The primary reader stays the selected text recognition, not Florence.
        self.assertNotEqual(kwargs.get('table_ocr'), 'florence')
        w._unlock_extraction_controls()
        self.assertTrue(self.settings.value('florence_fallback', type=bool))

        with patch('florenceocr.runtime_available', return_value=False), \
                patch('gui.CamelotThread') as worker, \
                patch.object(w, '_show_operation_error') as error:
            w._extract_pdf('x.pdf')
        worker.assert_not_called()
        self.assertIn('fallback', error.call_args.args[1])
        w.scan_florence_fallback.setChecked(False)

    def test_five_task_steps_with_shortcuts(self):
        w = self.window
        labels = [w.navigation.item(i).text() for i in range(w.navigation.count())]
        self.assertEqual(labels, ['1   Import', '2   Organize PDF', '3   Scan options',
                                  '4   Edit', '5   Export'])
        self.assertEqual(w.pages.count(), 5)
        names = ['Go to Import', 'Go to Organize PDF', 'Go to Scan options', 'Go to Edit', 'Go to Export']
        actions = [a for a in w.findChildren(QAction) if a.text() in [*names, 'Go to Review']]
        self.assertEqual([a.text() for a in actions], names)
        for index, action in enumerate(actions):
            self.assertEqual(action.shortcut().toString(), f'Alt+{index + 1}')
            action.trigger()
            self.assertEqual(w.navigation.currentRow(), index)
            self.assertEqual(w.pages.currentIndex(), index)
        self.assertIn('Export', w.pages.currentWidget().findChildren(QLabel)[1].text())

    def test_field_mapping_is_optional_inside_edit(self):
        w = self.window
        w.set_rows([['Name', 'Qty'], ['Boards', '12']], remember=False)
        w.navigation.setCurrentRow(w.EDIT_STEP)
        self.assertTrue(w.field_mapping_panel.isHidden())
        self.assertTrue(w.pages.widget(w.EDIT_STEP).isAncestorOf(w.field_mapping_panel))
        QTest.mouseClick(w.field_mapping_toggle, Qt.MouseButton.LeftButton)
        self.assertTrue(w.field_mapping_panel.isVisible())
        self.assertEqual(w.mapping_table.rowCount(), 2)
        self.assertEqual(w.mapping_table.item(0, 0).text(), 'Name')
        w.field_mapping_toggle.setChecked(False)
        self.assertTrue(w.field_mapping_panel.isHidden())
        self.assertEqual(w.rows, [['Name', 'Qty'], ['Boards', '12']])

    def test_review_is_marked_not_applicable_without_source(self):
        w = self.window
        w.set_rows([['Name'], ['Boards']], remember=False)
        self.assertIn('Review not applicable', w.document_header.document_state.text())
        QTest.mouseClick(w.document_header.next_action, Qt.MouseButton.LeftButton)
        self.assertEqual(w.navigation.currentRow(), w.EDIT_STEP)
        self.assertTrue(w.table.isVisible())
        self.assertFalse(w.source_checks_toggle.isEnabled())
        self.assertTrue(w.guided_review.isHidden())
        self.assertEqual(w.document_header.next_action.text(), 'Prepare export')

    def test_legacy_project_review_state_has_safe_defaults(self):
        w = self.window
        w.guided_review.restore({})
        self.assertEqual(w.guided_review.status({'id': 'old-issue'}), 'open')
        self.assertEqual(w.guided_review.state['regions'], [])
        w.guided_review.restore({'decisions': {'old-issue': 'reviewed manually'}})
        self.assertEqual(w.guided_review.status({'id': 'old-issue'}), 'reviewed manually')

    def test_compact_import_options_fit_without_resizing_window(self):
        w = self.window
        w.resize(940, 650)
        w.navigation.setCurrentRow(w.SCAN_STEP)
        self.app.processEvents()
        self.assertEqual((w.width(), w.height()), (940, 650))
        self.assertTrue(w.import_options.isVisible())
        bottom_right = w.import_options.mapTo(w, w.import_options.rect().bottomRight())
        self.assertTrue(w.rect().contains(bottom_right))

        # The experimental Florence row stays inside the window too.
        from tableocr import FLORENCE_RECOGNITION
        w.ocr_mode.setCurrentIndex(w.ocr_mode.findData(FLORENCE_RECOGNITION))
        self.app.processEvents()
        self.assertEqual((w.width(), w.height()), (940, 650))
        bottom_right = w.import_options.mapTo(w, w.import_options.rect().bottomRight())
        self.assertTrue(w.rect().contains(bottom_right))

    def test_experimental_notice_is_legible_at_laptop_size(self):
        from tableocr import FLORENCE_RECOGNITION
        w = self.window
        self.enable_florence()
        w.resize(1300, 900)
        w.navigation.setCurrentRow(w.SCAN_STEP)
        w.ocr_mode.setCurrentIndex(w.ocr_mode.findData(FLORENCE_RECOGNITION))
        self.app.processEvents()
        notice, button = w.florence_warning, w.florence_setup_button
        self.assertTrue(w.rect().contains(notice.mapTo(w, notice.rect().bottomRight())))
        # Not clipped: the whole wrapped notice and the full button are shown.
        self.assertGreaterEqual(notice.height(), notice.heightForWidth(notice.width()))
        if button.isVisible():
            self.assertGreaterEqual(button.height(), button.sizeHint().height())

    def test_compact_workspace_keeps_header_and_table_inside_window(self):
        w = self.window
        w.resize(940, 650)
        w.navigation.setCurrentRow(w.EDIT_STEP)
        self.app.processEvents()
        self.assertLessEqual(w.width(), 940)
        self.assertTrue(w.rect().contains(w.document_header.geometry().translated(
            w.document_header.parentWidget().mapTo(w, w.document_header.parentWidget().rect().topLeft()))))
        self.assertGreater(w.table.viewport().width(), 250)


if __name__ == '__main__':
    unittest.main()
