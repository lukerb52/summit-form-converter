"""Release data-safety gates: cancelled/failed replacement and restart preserve work."""
import copy
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PyQt6.QtCore import QSettings, Qt
from PyQt6.QtWidgets import QApplication, QMessageBox, QStyleOptionViewItem, QTableWidget, QTableWidgetItem
from gui import MainWindow
from savefile import ProjectFile
from review_widgets import UncertaintyDelegate, UNCERTAINTY_ROLE


class SessionSafetyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        settings = QSettings(str(Path(self.temp.name) / 'settings.ini'), QSettings.Format.IniFormat)
        with patch('gui.QSettings', return_value=settings):
            self.window = MainWindow()
        self.window.set_rows([['Item', 'Qty'], ['Boards', '12']], remember=False)
        self.window.set_rows([['Item', 'Qty'], ['Boards', '13']])
        self.window.current_savefile = str(Path(self.temp.name) / 'old.summitfc')
        self.window.unsaved_changes = True
        self.original = copy.deepcopy(self.window.rows)
        # Any unexpected modal must fail the test instead of blocking/crashing it.
        for name in ('critical', 'warning', 'information'):
            patcher = patch(f'gui.QMessageBox.{name}', side_effect=AssertionError(f'unexpected {name} dialog'))
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(self.dispose)

    def dispose(self):
        self.window._workers.clear()
        self.window.guided_review.worker = None
        self.window.unsaved_changes = False
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def test_cancel_open_preserves_data_and_does_not_inspect_target(self):
        with patch('gui.QMessageBox.question', return_value=QMessageBox.StandardButton.Cancel), patch('gui.PDFChecker') as checker:
            self.assertFalse(self.window.load_pdf('/missing/new.pdf'))
        checker.assert_not_called()
        self.assertEqual(self.window.rows, self.original)
        self.assertTrue(self.window.unsaved_changes)

    def test_cancel_save_as_during_replacement_cancels_the_import(self):
        self.window.current_savefile = None
        with patch('gui.QMessageBox.question', return_value=QMessageBox.StandardButton.Save), patch('gui.QFileDialog.getSaveFileName', return_value=('', '')):
            self.assertFalse(self.window.load_csv('/missing/new.csv'))
        self.assertEqual(self.window.rows, self.original)
        self.assertTrue(self.window.unsaved_changes)

    def test_successful_csv_import_discards_only_after_explicit_choice(self):
        target = Path(self.temp.name) / 'new.csv'
        target.write_text('Name,Count\nNails,5\n')
        with patch('gui.QMessageBox.question', return_value=QMessageBox.StandardButton.Discard):
            self.assertTrue(self.window.load_csv(str(target)))
        self.assertEqual(self.window.rows, [['Name', 'Count'], ['Nails', '5']])
        self.assertIsNone(self.window.current_savefile)
        self.assertFalse(self.window.undo_stack)

    def test_new_document_asks_first_and_cancel_keeps_everything(self):
        action = next(a for a in self.window.menuBar().actions()[0].menu().actions() if a.text() == 'New')
        self.assertEqual(action.shortcut().toString(), 'Ctrl+N')
        with patch('gui.QMessageBox.question', return_value=QMessageBox.StandardButton.Cancel) as asked:
            action.trigger()
        asked.assert_called_once()
        self.assertEqual(self.window.rows, self.original)
        self.assertTrue(self.window.unsaved_changes)
        self.window.current_savefile = None
        with patch('gui.QMessageBox.question', return_value=QMessageBox.StandardButton.Save), \
                patch('gui.QFileDialog.getSaveFileName', return_value=('', '')):
            self.assertFalse(self.window.new_document())
        self.assertEqual(self.window.rows, self.original)

    def test_new_document_after_discard_starts_empty(self):
        self.window.source_pdf_path = self.window.current_pdf_path = '/somewhere/old.pdf'
        with patch('gui.QMessageBox.question', return_value=QMessageBox.StandardButton.Discard):
            self.assertTrue(self.window.new_document())
        self.assertEqual(self.window.rows, [])
        self.assertFalse(self.window.undo_stack)
        self.assertIsNone(self.window.current_savefile)
        self.assertIsNone(self.window.current_pdf_path)
        self.assertEqual(self.window.organizer.staged_path(), '')
        self.assertFalse(self.window.unsaved_changes)
        self.assertEqual(self.window.navigation.currentRow(), self.window.IMPORT_STEP)
        with patch('gui.QMessageBox.question') as asked:
            self.assertTrue(self.window.new_document())
        asked.assert_not_called()

    def test_update_sits_in_the_menu_bar(self):
        action = next(a for a in self.window.menuBar().actions() if a.text() == '&Update')
        self.assertIsNone(action.menu())
        with patch('updates.show') as shown:
            action.trigger()
        shown.assert_called_once_with(self.window)

    def test_failed_project_restores_old_session(self):
        target = Path(self.temp.name) / 'broken.summitfc'
        target.write_bytes(b'not a zip')
        with patch('gui.QMessageBox.question', return_value=QMessageBox.StandardButton.Discard), patch('gui.QMessageBox.critical') as critical:
            self.assertFalse(self.window.load_project(str(target)))
        critical.assert_called_once()
        self.assertEqual(self.window.rows, self.original)
        self.assertTrue(self.window.current_savefile.endswith('old.summitfc'))
        self.assertTrue(self.window.unsaved_changes)

    def test_asynchronous_extraction_failure_restores_original_data(self):
        with patch('gui.QMessageBox.question', return_value=QMessageBox.StandardButton.Discard):
            self.assertTrue(self.window._begin_import())
        self.window._clear_extraction()
        self.window._reset_document_data()
        self.window.current_pdf_path = '/new/broken.pdf'
        with patch('gui.QMessageBox.critical'), patch('gui.QMessageBox.question'):
            self.window._worker_error('Extraction crashed')
        self.assertEqual(self.window.rows, self.original)
        self.assertIsNone(self.window.current_pdf_path)
        self.assertTrue(self.window.unsaved_changes)
        self.assertTrue(self.window.undo_stack)

    def test_restart_cancel_never_changes_preference_or_launches(self):
        with patch('gui.QMessageBox.question', return_value=QMessageBox.StandardButton.Cancel), patch('dependency_manager.activate_venv') as activate, patch('dependency_manager.restart_app') as restart:
            self.assertFalse(self.window.restart_with_runtime(True))
        activate.assert_not_called()
        restart.assert_not_called()
        self.assertEqual(self.window.rows, self.original)

    def test_restart_requests_cancel_but_never_launches_with_live_worker(self):
        worker = MagicMock()
        worker.isRunning.return_value = True
        self.window._workers.add(worker)
        with patch('gui.QMessageBox.question', return_value=QMessageBox.StandardButton.Yes), patch('dependency_manager.activate_venv') as activate, patch('dependency_manager.restart_app') as restart:
            self.assertFalse(self.window.restart_with_runtime(True))
        worker.cancel.assert_called_once()
        activate.assert_not_called()
        restart.assert_not_called()

    def test_restart_failure_restores_previous_preference(self):
        with patch('gui.QMessageBox.question', return_value=QMessageBox.StandardButton.Discard), patch('gui.QMessageBox.critical'), patch('dependency_manager.activate_venv'), patch('dependency_manager.restart_app', side_effect=OSError('spawn failed')), patch('runtime_bootstrap.read_selection', return_value=False), patch('runtime_bootstrap.save_selection') as restore:
            self.assertFalse(self.window.restart_with_runtime(True))
        restore.assert_called_once_with(False)
        self.assertEqual(self.window.rows, self.original)

    def test_cancelled_unverified_export_does_not_open_file_picker(self):
        with patch.object(self.window, '_open_review_count', return_value=3), patch('gui.QMessageBox.question', return_value=QMessageBox.StandardButton.No), patch('gui.QFileDialog.getSaveFileName') as picker:
            self.window.export_data('csv')
        picker.assert_not_called()
        self.assertEqual(self.window.rows, self.original)


class ArchiveSafetyTests(unittest.TestCase):
    def test_failed_save_preserves_last_good_archive(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'project.summitfc'
            old = b'last good archive stays intact'
            path.write_bytes(old)
            project = ProjectFile()
            with patch.object(project, '_add', side_effect=OSError('No space left on device')):
                with self.assertRaises(OSError):
                    project.save(str(path))
            self.assertEqual(path.read_bytes(), old)
            self.assertEqual(sorted(p.name for p in Path(root).iterdir()), ['project.summitfc'])


class UncertaintyDisplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_placeholder_is_display_only_and_export_data_stays_empty(self):
        table = QTableWidget(1, 1)
        item = QTableWidgetItem('')
        item.setData(UNCERTAINTY_ROLE, 'unreadable')
        table.setItem(0, 0, item)
        delegate = UncertaintyDelegate(table)
        option = QStyleOptionViewItem()
        delegate.initStyleOption(option, table.model().index(0, 0))
        self.assertEqual(option.text, 'Unreadable')
        self.assertEqual(item.text(), '')
        self.assertEqual(table.model().index(0, 0).data(Qt.ItemDataRole.DisplayRole), '')
        table.close()

    def test_provisional_marker_is_not_written_to_value(self):
        table = QTableWidget(1, 1)
        item = QTableWidgetItem('15')
        item.setData(UNCERTAINTY_ROLE, 'provisional')
        table.setItem(0, 0, item)
        delegate = UncertaintyDelegate(table)
        option = QStyleOptionViewItem()
        delegate.initStyleOption(option, table.model().index(0, 0))
        self.assertEqual(option.text, '15 (?)')
        self.assertEqual(item.text(), '15')
        table.close()


if __name__ == '__main__':
    unittest.main()
