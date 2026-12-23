"""Offline dependency manager tests; no installer is actually invoked."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import patch, MagicMock

import dependency_manager as manager
from PyQt6.QtWidgets import QApplication
from PyQt6.QtTest import QTest
from dependency_dialog import DependencyDialog


class DependencyTests(unittest.TestCase):
    def test_installer_requests_pdf_bindings_not_webengine(self):
        packages = dict(manager.PYTHON_PACKAGES)
        self.assertIn('PyQt6-Pdf', packages)
        self.assertNotIn('PyQt6-WebEngine', packages)
        with patch.object(manager, 'venv_python', return_value=Path('/managed/python')), patch.object(Path, 'is_file', return_value=True), patch.object(manager, 'run_command') as run:
            manager.install_python(lambda message: None)
        install = run.call_args_list[-2].args[0]
        self.assertIn(packages['PyQt6-Pdf'], install)
        self.assertFalse(any('WebEngine' in str(argument) for argument in install))

    def test_dependency_error_detection(self):
        errors = [
            ModuleNotFoundError("No module named 'openpyxl'"),
            ImportError("Missing optional dependency 'tabulate'"),
            FileNotFoundError(2, 'No such file or directory', 'ocrmypdf'),
            "Extraction failed: ModuleNotFoundError: No module named 'pdfplumber'",
            "Could not find program 'gs' on the PATH",
            "Tesseract is not installed or is not available on PATH.",
            "PDF table extraction is unavailable. Install python-pandas.",
        ]
        for error in errors:
            with self.subTest(error=str(error)):
                self.assertTrue(manager.is_dependency_error(error))
        for error in [ValueError('Invalid PDF'), PermissionError('Permission denied'),
                      FileNotFoundError(2, 'No such file or directory', '/docs/tesseract.pdf'),
                      'No tables could be extracted. Install python-camelot via AUR.',
                      'No space left on device']:
            with self.subTest(error=str(error)):
                self.assertFalse(manager.is_dependency_error(error))
        wrapped = RuntimeError('Extraction subprocess failed')
        wrapped.__cause__ = ModuleNotFoundError("No module named 'camelot'")
        self.assertTrue(manager.is_dependency_error(wrapped))

    def test_absent_environment(self):
        with patch.object(Path, 'is_file', return_value=False):
            result = manager.probe('/absent/python')
        self.assertTrue(all(status == 'Missing' for status in result.values()))

    def test_scan_timeout_is_bounded_without_output_pipes(self):
        import subprocess
        for validate, timeout in ((False, 10), (True, 15)):
            with self.subTest(validate=validate), patch.object(Path, 'is_file', return_value=True), patch.object(manager.subprocess, 'run', side_effect=subprocess.TimeoutExpired('python', timeout)) as run:
                with self.assertRaisesRegex(RuntimeError, f'timed out after {timeout} seconds'):
                    manager.probe('python', validate=validate)
                self.assertEqual(run.call_args.kwargs['timeout'], timeout)
                self.assertNotEqual(run.call_args.kwargs['stdout'], subprocess.PIPE)
                self.assertNotIn('capture_output', run.call_args.kwargs)

    def test_scan_continues_after_one_interpreter_fails(self):
        healthy = {name: '1.0' for name, _ in manager.PYTHON_PACKAGES}
        messages = []
        with patch.object(manager, 'probe', side_effect=[RuntimeError('timed out'), healthy]), patch.object(manager, 'tool_path', return_value=None):
            result = manager.scan(messages.append)
        self.assertTrue(all(value.startswith('Read error:') for value in result['system'].values()))
        self.assertEqual(result['venv'], healthy)
        self.assertTrue(any('system scan failed' in message for message in messages))
        self.assertTrue(any('venv scan finished' in message for message in messages))
        self.assertEqual(result['tools']['tesseract'], 'Missing')

    def test_refresh_script_does_not_import_heavy_packages(self):
        self.assertNotIn('importlib.import_module', manager._PROBE)
        self.assertNotIn('import PyQt6.QtCore', manager._PROBE)
        self.assertIn('importlib.import_module', manager._HEALTH_PROBE)

    def test_probe_reports_versions_and_locations(self):
        result = manager.probe(manager.system_python())
        self.assertIn('PyQt6', result)
        self.assertIn('pandas', result)

    def test_linux_managers(self):
        if os.name == 'nt':
            self.skipTest('Linux command test')
        for executable in ('apt-get', 'dnf', 'pacman', 'zypper'):
            with self.subTest(executable=executable), patch.object(manager.shutil, 'which', side_effect=lambda name: '/usr/bin/' + name if name in (executable, 'pkexec') else None), patch.object(manager.os, 'geteuid', return_value=1000):
                command = manager.native_install_command(['tesseract', 'gs'])
                self.assertEqual(command[:2], ['/usr/bin/pkexec', '/usr/bin/' + executable])
                self.assertIn('ghostscript', command)

    def test_missing_elevation(self):
        if os.name == 'nt':
            self.skipTest('Linux command test')
        with patch.object(manager.shutil, 'which', side_effect=lambda name: '/usr/bin/apt-get' if name == 'apt-get' else None), patch.object(manager.os, 'geteuid', return_value=1000):
            with self.assertRaisesRegex(RuntimeError, 'privilege'):
                manager.native_install_command(['gs'])

    def test_windows_winget(self):
        with patch.object(manager, 'os', types.SimpleNamespace(name='nt')), patch.object(manager.shutil, 'which', return_value='winget'):
            command = manager.native_install_command(['tesseract'])
            self.assertIn('UB-Mannheim.TesseractOCR', command)
            with self.assertRaisesRegex(RuntimeError, 'one native tool'):
                manager.native_install_command(['tesseract', 'gs'])

    def test_invalid_tools(self):
        with self.assertRaises(RuntimeError):
            manager.native_install_command(['untrusted-package'])

    def test_disk_space_warnings(self):
        with tempfile.TemporaryDirectory() as root:
            with patch.object(manager, 'venv_directory', return_value=Path(root) / 'new' / 'runtime'), patch.object(manager.tempfile, 'gettempdir', return_value=root), patch.object(manager.shutil, 'disk_usage', return_value=types.SimpleNamespace(free=100 * 1024 ** 2)):
                messages = []
                warnings = manager.install_space_warnings(messages.append)
                self.assertEqual(len(warnings), 2)
                self.assertIn('Managed environment', warnings[0])
                self.assertIn('Temporary downloads', warnings[1])
                self.assertEqual(len(messages), 2)
            with patch.object(manager.shutil, 'disk_usage', return_value=types.SimpleNamespace(free=10 * 1024 ** 3)):
                self.assertEqual(manager.install_space_warnings(lambda text: None), [])

    def test_python_install_is_isolated(self):
        target = Path(tempfile.gettempdir()) / 'summit-test-env' / 'bin' / 'python'
        with patch.object(manager, 'venv_python', return_value=target), patch.object(manager, 'venv_directory', return_value=target.parent.parent), patch.object(Path, 'is_file', return_value=False), patch.object(manager, 'run_command') as run:
            manager.install_python(lambda text: None)
        commands = [args.args[0] for args in run.call_args_list]
        self.assertIn('venv', commands[0])
        self.assertTrue(all(command[0] == target for command in commands[1:]))
        self.assertEqual(commands[-1][-1], 'check')
        self.assertIn('--no-cache-dir', commands[-2])
        self.assertEqual(commands[-2][commands[-2].index('--timeout') + 1], '60')
        self.assertEqual(commands[-2][commands[-2].index('--retries') + 1], '3')


class DialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_action_buttons_fit_full_labels(self):
        with patch('dependency_dialog.QTimer.singleShot'):
            dialog = DependencyDialog()
        for managed in (False, True):
            dialog.use_managed.setChecked(managed)
            for button in (dialog.python_button, dialog.native_button, dialog.apply_button):
                self.assertNotIn('…', button.text())
                self.assertNotIn('...', button.text())
                self.assertGreaterEqual(button.minimumWidth(), button.sizeHint().width() + 24)
        dialog.resize(dialog.minimumWidth(), 700)
        dialog.show()
        self.app.processEvents()
        for button in (dialog.python_button, dialog.native_button, dialog.apply_button):
            self.assertGreaterEqual(button.width(), button.sizeHint().width())
        dialog.close()

    def test_title_remains_large_under_parent_stylesheet(self):
        from PyQt6.QtWidgets import QWidget, QLabel
        parent = QWidget()
        parent.setStyleSheet('QWidget { font: 10pt sans-serif; }')
        with patch('dependency_dialog.QTimer.singleShot'):
            dialog = DependencyDialog(parent)
        dialog.ensurePolished()
        heading = dialog.findChild(QLabel, 'dependencyTitle')
        heading.ensurePolished()
        self.assertGreaterEqual(heading.font().pointSizeF(), 24)
        self.assertTrue(heading.font().bold())
        dialog.close()
        parent.close()

    def test_managed_qt_error_preserves_import_details(self):
        with patch('dependency_dialog.QTimer.singleShot'):
            dialog = DependencyDialog()
        dialog.use_managed.setChecked(True)
        snapshot = {'scan': {'system': {}, 'venv': {}},
                    'system_python': '/system/python', 'managed_python': '/managed/python'}
        statuses = {name: '1.0' for name, _ in manager.PYTHON_PACKAGES}
        statuses['PyQt6-Pdf'] = 'Missing: Qt PDF import failed: libQt6Pdf.so: cannot open shared object file'
        messages = []
        with patch('dependency_dialog._snapshot', return_value=snapshot), patch('dependency_dialog.shutil.which', return_value='/managed/python'), patch.object(manager, 'probe', return_value=statuses), patch.object(dialog, '_start', side_effect=lambda action, operation: operation(messages.append)):
            with self.assertRaisesRegex(RuntimeError, 'libQt6Pdf.so'):
                dialog._apply_runtime()
        self.assertTrue(any('PyQt6-Pdf: Missing: Qt PDF import failed: libQt6Pdf.so' in message for message in messages))
        dialog.close()

    def test_install_stages_venv_without_saving_and_apply_checks_it(self):
        with patch('dependency_dialog.QTimer.singleShot'):
            dialog = DependencyDialog()
        dialog.use_managed.setChecked(False)
        self.assertIn('system Python', dialog.apply_button.text())
        statuses = {name: '1.0' for name, _ in manager.PYTHON_PACKAGES}
        snapshot = {'scan': {'system': {}, 'venv': statuses, 'tools': {}},
                    'system_python': '/system/python', 'managed_python': '/managed/python'}
        dialog._worker = MagicMock()
        dialog._action = 'python-install'
        dialog._result = snapshot
        with patch.object(manager, 'activate_venv') as save:
            dialog._finished()
            self.assertTrue(dialog.use_managed.isChecked())
            self.assertEqual(dialog.apply_button.text(), 'Apply venv and restart')
            save.assert_not_called()
        with patch('dependency_dialog._snapshot', return_value=snapshot), patch('dependency_dialog.shutil.which', return_value='/managed/python'), patch.object(manager, 'probe', return_value=statuses) as probe, patch.object(dialog, '_start', side_effect=lambda action, operation: operation(lambda message: None)):
            dialog._apply_runtime()
            probe.assert_called_once_with('/managed/python', validate=True)
        dialog.close()

    def test_system_runtime_error_explains_venv_selection(self):
        with patch('dependency_dialog.QTimer.singleShot'):
            dialog = DependencyDialog()
        dialog.use_managed.setChecked(False)
        snapshot = {'scan': {'system': {}, 'venv': {}},
                    'system_python': '/system/python', 'managed_python': '/managed/python'}
        statuses = {name: '1.0' for name, _ in manager.PYTHON_PACKAGES}
        statuses['pdfplumber'] = 'Missing'
        with patch('dependency_dialog._snapshot', return_value=snapshot), patch('dependency_dialog.shutil.which', return_value='/system/python'), patch.object(manager, 'probe', return_value=statuses), patch.object(dialog, '_start', side_effect=lambda action, operation: operation(lambda message: None)):
            with self.assertRaisesRegex(RuntimeError, 'Selected system Python.*Use virtual environment'):
                dialog._apply_runtime()
        dialog.close()

    def test_copy_and_clear_log_while_busy(self):
        with patch('dependency_dialog.QTimer.singleShot'):
            dialog = DependencyDialog()
        self.assertFalse(dialog.copy_log_button.isEnabled())
        self.assertFalse(dialog.clear_log_button.isEnabled())
        dialog.log.appendPlainText('Scanning…\nExample error: dependency missing')
        expected = dialog.log.toPlainText()
        dialog._busy(True)
        self.assertTrue(dialog.copy_log_button.isEnabled())
        self.assertTrue(dialog.clear_log_button.isEnabled())
        clipboard = MagicMock()
        with patch('dependency_dialog.QApplication.clipboard', return_value=clipboard):
            dialog.copy_log_button.click()
        clipboard.setText.assert_called_once_with(expected)
        dialog.clear_log_button.click()
        self.assertEqual(dialog.log.toPlainText(), '')
        self.assertFalse(dialog.copy_log_button.isEnabled())
        self.assertFalse(dialog.clear_log_button.isEnabled())
        dialog._busy(False)
        dialog.close()

    def test_table_uses_short_statuses_and_full_tooltips(self):
        with patch('dependency_dialog.QTimer.singleShot'):
            dialog = DependencyDialog()
        full = '3.1.5 [pip] — /some/long/environment/site-packages'
        dialog._populate({'system': {'openpyxl': full}, 'tools': {'gs': '/usr/bin/gs'}})
        row = next(i for i in range(dialog.table.rowCount()) if dialog.table.item(i, 0).text() == 'openpyxl')
        item = dialog.table.item(row, 1)
        self.assertEqual(item.text(), '3.1.5 [pip]')
        self.assertEqual(item.toolTip(), full)
        self.assertFalse(item.icon().isNull())
        row = len(manager.PYTHON_PACKAGES) + manager.NATIVE_TOOLS.index('gs')
        self.assertEqual(dialog.table.item(row, 1).text(), 'Installed')
        self.assertEqual(dialog.table.item(row, 1).toolTip(), '/usr/bin/gs')
        self.assertEqual(dialog.table.item(row, 2).text(), 'System tool only')
        self.assertTrue(dialog.table.alternatingRowColors())
        self.assertEqual(dialog.splitter.count(), 2)
        dialog.close()

    def test_choose_florence_folder_saves_valid_override(self):
        from PyQt6.QtCore import QSettings

        with tempfile.TemporaryDirectory() as temp:
            settings = QSettings(str(Path(temp) / 'settings.ini'), QSettings.Format.IniFormat)
            with patch('dependency_dialog.QSettings', return_value=settings), \
                    patch('dependency_dialog.QTimer.singleShot'):
                dialog = DependencyDialog()
            folder = Path(temp) / 'checkpoint'
            folder.mkdir()
            (folder / 'config.json').write_text('{}', encoding='utf-8')
            (folder / 'model.safetensors').touch()
            with patch('dependency_dialog.QFileDialog.getExistingDirectory', return_value=str(folder)), \
                    patch.object(dialog, 'refresh') as refresh:
                dialog.florence_folder_button.click()
            self.assertEqual(settings.value('florence_model_dir'), str(folder.resolve()))
            refresh.assert_called_once_with()
            dialog.close()

    def test_florence_dependencies_are_listed_with_inline_install_controls(self):
        with patch('dependency_dialog.QTimer.singleShot'):
            dialog = DependencyDialog()
        dialog._populate({'venv': {'torch': '2.5.1 [pip] — /venv/site-packages',
                                   'transformers': '4.57.6 [pip] — /venv/site-packages'}},
                         '/models/Florence-2-base')
        labels = [dialog.table.item(row, 0).text() for row in range(dialog.table.rowCount())]
        self.assertIn('torch (optional local AI)', labels)
        self.assertIn('transformers (optional local AI)', labels)
        model_row = labels.index('Florence-2 model (optional local AI)')
        self.assertEqual(dialog.table.item(model_row, 1).text(), 'Installed')
        torch_row = labels.index('torch (optional local AI)')
        transformers_row = labels.index('transformers (optional local AI)')
        self.assertEqual(dialog.table.cellWidget(torch_row, 3).text(), 'Installed')
        self.assertEqual(dialog.table.cellWidget(transformers_row, 3).text(), 'Installed')
        self.assertFalse(hasattr(dialog, 'florence_runtime_button'))
        self.assertTrue(dialog.florence_model_button.isVisibleTo(dialog) or not dialog.isVisible())
        dialog.close()

        with patch.object(manager, 'venv_python', return_value=Path('/managed/python')), \
                patch.object(Path, 'is_file', return_value=True), \
                patch.object(manager, 'venv_directory', return_value=Path('/tmp')), \
                patch.object(manager.shutil, 'disk_usage', return_value=types.SimpleNamespace(free=4 * 1024 ** 3)), \
                patch.object(manager, 'run_command') as run:
            manager.install_florence_package('torch', lambda message: None)
        torch_command = run.call_args_list[0].args[0]
        self.assertEqual(torch_command[0], Path('/managed/python'))
        self.assertIn('torch>=2.2', torch_command)
        self.assertIn('--index-url', torch_command)
        with patch.object(manager, 'venv_python', return_value=Path('/managed/python')), \
                patch.object(Path, 'is_file', return_value=True), \
                patch.object(manager, 'venv_directory', return_value=Path('/tmp')), \
                patch.object(manager.shutil, 'disk_usage', return_value=types.SimpleNamespace(free=4 * 1024 ** 3)), \
                patch.object(manager, 'run_command') as run:
            manager.install_florence_package('transformers', lambda message: None)
        self.assertIn('transformers>=4.57', run.call_args_list[0].args[0])

    def test_ocr_error_offers_chocolatey_help(self):
        from gui import MainWindow

        parent = types.SimpleNamespace()
        error = RuntimeError("OCR failed: Could not find program 'tesseract' on the PATH\n"
                             "    choco install tesseract\n")
        with patch('dependency_dialog.show_chocolatey_help') as help_dialog, \
                patch('gui.QMessageBox.question') as question:
            MainWindow._show_operation_error(parent, 'OCR failed', error)
        help_dialog.assert_called_once_with(parent, 'OCR failed', 'tesseract', 'choco install tesseract')
        question.assert_not_called()

    def test_chocolatey_help_copies_command_and_opens_official_page(self):
        from dependency_dialog import show_chocolatey_help
        from PyQt6.QtCore import QUrl
        from PyQt6.QtWidgets import QDialog, QLineEdit, QPushButton

        clipboard = self.app.clipboard()
        previous = clipboard.text()
        self.addCleanup(clipboard.setText, previous)
        with patch('dependency_dialog.QDesktopServices.openUrl', return_value=True) as open_url:
            def inspect_dialog(dialog):
                field = dialog.findChild(QLineEdit)
                self.assertTrue(field.isReadOnly())
                self.assertEqual(field.text(), 'choco install tesseract')
                buttons = {button.text(): button for button in dialog.findChildren(QPushButton)}
                buttons['Copy'].click()
                self.assertEqual(clipboard.text(), field.text())
                self.assertEqual(buttons['Copy'].text(), 'Copied')
                buttons['Open Chocolatey download page'].click()
                self.assertEqual(dialog.result(), QDialog.DialogCode.Rejected)
                buttons['OK'].click()
                self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
                return dialog.result()

            with patch.object(QDialog, 'exec', inspect_dialog):
                show_chocolatey_help(None, 'OCR failed', 'tesseract', 'choco install tesseract')
            open_url.assert_called_once_with(QUrl('https://chocolatey.org/install'))

    def test_operation_error_offers_downloader(self):
        from gui import MainWindow
        from PyQt6.QtWidgets import QMessageBox
        parent = types.SimpleNamespace(manage_dependencies=MagicMock())
        for answer in (QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No):
            with self.subTest(answer=answer), patch('gui.QMessageBox.question', return_value=answer) as question, patch('gui.QMessageBox.critical') as critical:
                parent.manage_dependencies.reset_mock()
                MainWindow._show_operation_error(parent, 'Export failed', ModuleNotFoundError("No module named 'openpyxl'"))
                question.assert_called_once()
                critical.assert_not_called()
                self.assertEqual(parent.manage_dependencies.called, answer == QMessageBox.StandardButton.Yes)
        with patch('gui.QMessageBox.question') as question, patch('gui.QMessageBox.critical') as critical:
            MainWindow._show_operation_error(parent, 'Export failed', PermissionError('Permission denied'))
            question.assert_not_called()
            critical.assert_called_once()

    def test_worker_error_reenables_window_before_prompt(self):
        from gui import MainWindow
        calls = []
        parent = types.SimpleNamespace(
            _unlock_extraction_controls=lambda: calls.append(('unlock', ())),
            setEnabled=lambda value: calls.append(('enabled', value)),
            _rollback_import=lambda: False,
            _set_busy=lambda *args: calls.append(('busy', args)),
            _show_operation_error=lambda *args: calls.append(('error', args)),
            extraction_finished=types.SimpleNamespace(emit=lambda *args: calls.append(('finished', args))))
        MainWindow._worker_error(parent, "No module named 'camelot'")
        self.assertEqual([call[0] for call in calls], ['unlock', 'enabled', 'busy', 'error', 'finished'])
        self.assertTrue(calls[1][1])
        self.assertEqual(calls[-1][1], (False, "No module named 'camelot'"))

    def test_low_space_requires_explicit_confirmation(self):
        from PyQt6.QtWidgets import QMessageBox
        for answer in (QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes):
            with self.subTest(answer=answer), patch('dependency_dialog.QTimer.singleShot'):
                dialog = DependencyDialog()
                dialog._worker = MagicMock()
                dialog._action = 'disk-check'
                dialog._result = ['Managed environment: 0.10 GiB free']
                with patch('dependency_dialog.QMessageBox.warning', return_value=answer) as warning, patch.object(dialog, '_begin_python_install') as install:
                    dialog._finished()
                    warning.assert_called_once()
                    self.assertEqual(install.called, answer == QMessageBox.StandardButton.Yes)
                    self.assertEqual(warning.call_args.args[-1], QMessageBox.StandardButton.No)
                dialog.close()

    def test_worker_failure_restores_controls(self):
        dialog = DependencyDialog()
        with patch.object(manager, 'scan', side_effect=RuntimeError('probe failed')):
            for _ in range(200):
                QTest.qWait(10)
                if dialog._worker is None and 'probe failed' in dialog.log.toPlainText():
                    break
            self.assertIsNone(dialog._worker)
            self.assertTrue(dialog.refresh_button.isEnabled())
            self.assertIn('probe failed', dialog.log.toPlainText())
            dialog.close()

    def test_busy_dialog_cannot_be_rejected(self):
        dialog = DependencyDialog()
        marker = object()
        dialog._worker = marker
        dialog.show()
        dialog.reject()
        self.assertTrue(dialog.isVisible())
        dialog._worker = None
        dialog.close()
        # Destroy the dialog before its initial scan timer is delivered.
        dialog.deleteLater()
        QTest.qWait(10)

    def test_background_refresh_and_close(self):
        snapshot = {'system': {n: 'Missing' for n, _ in manager.PYTHON_PACKAGES},
                    'venv': {n: 'Missing' for n, _ in manager.PYTHON_PACKAGES},
                    'tools': {n: 'Missing' for n in manager.NATIVE_TOOLS}}
        with patch.object(manager, 'scan', return_value=snapshot):
            dialog = DependencyDialog()
            dialog.show()
            for _ in range(200):
                QTest.qWait(10)
                if dialog._worker is None and dialog.table.rowCount():
                    break
            self.assertIsNone(dialog._worker)
            self.assertGreater(dialog.table.rowCount(), 0)
            dialog.close()


if __name__ == '__main__':
    unittest.main()
