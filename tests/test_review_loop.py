"""Review loop: progress, completion, contextual tools, keyboard loop and undoable decisions."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PyQt6.QtCore import QSettings
from PyQt6.QtGui import QKeySequence
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QMessageBox

from gui import MainWindow


def finding(i, message='Non-numeric row label', page=1):
    return dict(id=f'Sheet:{i}:{message}', kind='ambiguous', message=message, sheet='Sheet', row=i, column=0, page=page)


class ReviewLoopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        settings = QSettings(str(Path(self.temp.name) / 'settings.ini'), QSettings.Format.IniFormat)
        pdf = Path(self.temp.name) / 'source.pdf'
        pdf.write_bytes(b'%PDF-1.4 synthetic')
        with patch('gui.QSettings', return_value=settings):
            self.w = MainWindow()
        self.addCleanup(self.dispose)
        self.w.source_pdf_path = str(pdf)
        self.w.active_sheet = 'Sheet'
        self.w.set_rows([['A', 'B'], ['1', '2'], ['3', '4'], ['5', '6']], remember=False)
        self.panel = self.w.guided_review
        self.w.resize(940, 650)
        self.w.show()
        self.w.navigation.setCurrentRow(self.w.EDIT_STEP)
        self.w.source_checks_toggle.click()
        self.app.processEvents()

    def dispose(self):
        self.w.unsaved_changes = False
        self.w.close()
        self.w.deleteLater()
        self.app.processEvents()

    def load(self, items):
        self.items = items
        self.findings = patch('guidedocr.findings', return_value=items)
        self.findings.start()
        self.addCleanup(self.findings.stop)
        self.w.extraction_bundle = {'sheets': {}, 'sources': {}}
        self.panel.state = {'identity': None, 'decisions': {}, 'regions': []}
        self.panel.bind()
        self.panel.refresh()
        self.panel.list.setCurrentRow(0)
        self.app.processEvents()

    def key(self, sequence):
        combo = QKeySequence(sequence)[0]
        QTest.keyClick(QApplication.focusWidget() or self.w, combo.key(), combo.keyboardModifiers())
        self.app.processEvents()

    def test_progress_counts_decisions_and_header_follows(self):
        self.load([finding(1), finding(2), finding(3, page=2)])
        self.assertEqual(self.panel.progress.format(), '0 of 3 decided')
        self.assertIn('3 source checks to review', self.w.document_header.document_state.text())
        self.panel.resolve()
        self.assertEqual(self.panel.progress.value(), 1)
        self.assertEqual(self.panel.progress.format(), '1 of 3 decided')
        self.assertIn('2 to check', self.panel.summary.text())
        self.assertIn('2 source checks to review', self.w.document_header.document_state.text())

    def test_status_title_uses_plain_words(self):
        self.load([finding(1), finding(2)])
        self.assertTrue(self.panel.detail_title.text().endswith('To check'))
        self.panel.resolve()
        self.panel.list.setCurrentRow(0)
        self.panel.step_member(-1)
        self.assertIn('Confirmed by you', self.panel.detail_title.text())
        self.assertNotIn('reviewed manually', self.panel.detail_title.text())

    def test_completion_banner_hides_checks_without_claiming_validation(self):
        self.load([finding(1)])
        self.assertTrue(self.panel.done_banner.isHidden())
        self.panel.resolve()
        self.assertTrue(self.panel.done_banner.isVisible())
        self.assertIn('cannot prove', self.panel.done_text.text())
        self.panel.done_button.click()
        self.assertEqual(self.w.navigation.currentRow(), self.w.EDIT_STEP)
        self.assertTrue(self.panel.isHidden())
        self.assertTrue(self.w.table.isVisible())

    def test_no_findings_still_warns(self):
        self.load([])
        self.assertTrue(self.panel.done_banner.isVisible())
        self.assertIn('flagged nothing', self.panel.done_text.text())
        self.assertIn('cannot prove', self.panel.done_text.text())

    def test_confirm_can_be_undone_without_touching_cells(self):
        self.load([finding(1), finding(2)])
        rows = [r[:] for r in self.w.rows]
        self.panel.resolve()
        self.assertTrue(self.panel.undo_button.isVisible())
        self.assertIn('confirm value', self.panel.undo_button.text())
        self.panel.undo()
        self.assertEqual(self.panel.state['decisions'], {})
        self.assertEqual(self.w.rows, rows)
        self.assertFalse(self.panel.undo_button.isVisible())

    def test_group_confirm_is_undone_as_one_step(self):
        self.load([finding(1), finding(2), finding(3)])
        with patch('guidedreview.QMessageBox.question', return_value=QMessageBox.StandardButton.Yes):
            self.panel.resolve_group()
        self.assertEqual(len(self.panel.state['decisions']), 3)
        self.assertIn('confirm 3 values', self.panel.undo_button.text())
        self.panel.undo()
        self.assertEqual(self.panel.state['decisions'], {})

    def test_undo_is_dropped_when_project_state_is_restored(self):
        self.load([finding(1)])
        self.panel.resolve()
        self.panel.restore({'decisions': {}})
        self.assertIsNone(self.panel.last_decision)
        self.assertFalse(self.panel.undo_button.isVisible())

    def test_decisions_survive_save_and_reopen(self):
        self.load([finding(1), finding(2)])
        self.panel.resolve()
        saved = self.panel.export_state()
        self.panel.restore(saved)
        self.assertEqual(self.panel.status(self.items[0]), 'reviewed manually')
        self.assertTrue(self.panel.is_open(self.items[1]))

    def test_drawing_tools_are_contextual(self):
        self.load([finding(1)])
        self.assertTrue(self.panel.tools_box.isHidden())
        self.assertTrue(self.panel.tools_toggle.isVisible())
        self.panel.start_drawing()
        self.assertTrue(self.panel.tools_box.isVisible())
        self.assertTrue(self.panel.tools_toggle.isHidden())
        self.panel.mode.setCurrentIndex(0)
        self.assertTrue(self.panel.tools_box.isHidden())
        self.panel.tools_toggle.setChecked(True)
        self.assertTrue(self.panel.tools_box.isVisible())

    def test_keyboard_loop(self):
        self.load([finding(1), finding(2), finding(3, page=2)])
        self.panel.list.setFocus()
        self.assertEqual(self.panel.selected()['row'], 1)
        self.key('F8')
        self.assertEqual(self.panel.selected()['row'], 2)
        self.key('Shift+F8')
        self.assertEqual(self.panel.selected()['row'], 1)
        self.key('Ctrl+Alt+Return')
        self.assertEqual(self.panel.status(self.items[0]), 'reviewed manually')
        self.key('Alt+Backspace')
        self.assertTrue(self.panel.is_open(self.items[0]))

    def test_confirm_after_reread_fix_keeps_fix_undoable(self):
        self.load([finding(1), finding(2)])
        self.panel.acceptance = {'identity': self.panel.state['identity'], 'sheet': 'Sheet'}
        self.panel.resolve()
        self.assertIn('confirm value', self.panel.undo_button.text())
        self.panel.undo()
        self.assertIsNotNone(self.panel.acceptance)
        self.assertEqual(self.panel.undo_button.text(), 'Undo re-read fix')

    def test_decision_undo_refuses_after_outside_changes(self):
        self.load([finding(1), finding(2)])
        self.panel.resolve()
        self.panel.state['decisions']['elsewhere'] = 'rejected'  # e.g. rollback or region change
        with patch('guidedreview.QMessageBox.warning') as warning:
            self.panel.undo()
        warning.assert_called_once()
        self.assertEqual(self.panel.state['decisions']['elsewhere'], 'rejected')
        self.assertEqual(self.panel.status(self.items[0]), 'reviewed manually')
        self.assertFalse(self.panel.undo_button.isVisible())

    def test_ctrl_enter_in_text_field_does_not_confirm(self):
        self.load([finding(1)])
        self.panel.advanced_toggle.setChecked(True)
        self.app.processEvents()
        self.panel.separators.setFocus()
        self.app.processEvents()
        self.assertIs(QApplication.focusWidget(), self.panel.separators)
        self.panel.confirm_shortcut()
        self.assertEqual(self.panel.state['decisions'], {})

    def test_review_shortcuts_do_not_fire_when_checks_are_hidden(self):
        self.load([finding(1)])
        self.w.source_checks_toggle.setChecked(False)
        self.w.table.setFocus()
        self.w.table.setCurrentCell(0, 0)
        rows_before = len(self.w.rows)
        self.key('Ctrl+Alt+Return')
        self.assertEqual(self.panel.state['decisions'], {})
        self.assertEqual(len(self.w.rows), rows_before)
        self.key('Ctrl+Return')
        self.assertEqual(len(self.w.rows), rows_before + 1)

    def test_review_fits_minimum_window(self):
        self.load([finding(1), finding(2)])
        self.app.processEvents()
        self.assertEqual((self.w.width(), self.w.height()), (940, 650))
        self.assertFalse(self.panel.body.horizontalScrollBar().isVisible())
        for widget in (self.panel.progress, self.panel.list, self.panel.actions):
            self.assertTrue(widget.isVisible())
            self.assertGreater(widget.width(), 0)


if __name__ == '__main__':
    unittest.main()
