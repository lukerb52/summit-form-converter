"""First-start runtime choice: no network, no real venv, no real settings."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import first_run
import main
import runtime_bootstrap as runtime


class FirstRunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Path(self.tmp.name) / 'Summit' / 'runtime.json'
        for target, value in ((runtime, 'settings_path'),):
            p = patch.object(target, value, return_value=self.store)
            p.start()
            self.addCleanup(p.stop)
        p = patch.dict(os.environ, {'SUMMIT_INSTALL_KIND': 'source'})
        p.start()
        self.addCleanup(p.stop)

    def test_needed_only_without_choice_or_when_forced(self):
        self.assertTrue(first_run.needed())
        runtime.save_selection(False)
        self.assertFalse(first_run.needed())
        self.assertTrue(first_run.needed(force=True))

    def test_bundled_installs_never_ask(self):
        with patch.dict(os.environ, {'SUMMIT_INSTALL_KIND': 'frozen'}):
            self.assertFalse(first_run.needed())
            self.assertFalse(first_run.needed(force=True))

    def test_launcher_options_are_removed_from_argv(self):
        with patch.object(sys, 'argv', ['main.py', '--debug', 'a.pdf', '--first-run', '-h']):
            self.assertEqual(main._startup_options(), {'--debug', '--first-run', '--help'})
            self.assertEqual(sys.argv, ['main.py', 'a.pdf'])

    def test_terminal_choice_system(self):
        with patch('builtins.input', return_value='2'), patch.object(sys, 'stdin') as stdin, \
                patch('builtins.print'):
            stdin.isatty.return_value = True
            self.assertEqual(first_run.choose_in_terminal(), first_run.SYSTEM)
        self.assertIs(runtime.read_selection(), False)

    def test_terminal_without_tty_saves_nothing(self):
        with patch.object(sys, 'stdin') as stdin, patch('builtins.print'):
            stdin.isatty.return_value = False
            self.assertIsNone(first_run.choose_in_terminal())
        self.assertIsNone(runtime.read_selection())

    def test_terminal_venv_install_failure_saves_nothing(self):
        import dependency_manager as manager
        with patch('builtins.input', return_value='1'), patch.object(sys, 'stdin') as stdin, \
                patch('builtins.print'), patch.object(manager, 'install_space_warnings', return_value=[]), \
                patch.object(manager, 'install_python', side_effect=RuntimeError('offline')):
            stdin.isatty.return_value = True
            self.assertIsNone(first_run.choose_in_terminal())
        self.assertIsNone(runtime.read_selection())


class FirstRunDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = patch.object(runtime, 'settings_path', return_value=Path(self.tmp.name) / 'runtime.json')
        p.start()
        self.addCleanup(p.stop)

    def make(self):
        from first_run_dialog import FirstRunDialog
        dialog = FirstRunDialog()
        self.addCleanup(dialog.deleteLater)
        return dialog

    def test_buttons_explain_both_choices(self):
        dialog = self.make()
        self.assertIn('local virtual environment', dialog.venv_button.text.text())
        self.assertIn('install the required libraries yourself', dialog.system_button.text.text())
        self.assertIn('PyQt6-Pdf', dialog.system_button.note.text())
        self.assertGreaterEqual(dialog.venv_button.minimumHeight(), 150)

    def test_system_button_saves_and_closes(self):
        dialog = self.make()
        dialog.system_button.click()
        self.assertEqual(dialog.choice, first_run.SYSTEM)
        self.assertIs(runtime.read_selection(), False)

    def test_venv_button_installs_then_saves(self):
        import dependency_manager as manager
        dialog = self.make()
        with patch.object(manager, 'install_space_warnings', return_value=[]), \
                patch.object(manager, 'install_python', side_effect=lambda log: log('done')):
            dialog.venv_button.click()
            self.assertEqual(dialog.pages.currentIndex(), 1)
            dialog._installer.wait(5000)
            self.app.processEvents()
        self.assertEqual(dialog.choice, first_run.VENV)
        self.assertIs(runtime.read_selection(), True)

    def test_failed_install_offers_retry_and_saves_nothing(self):
        import dependency_manager as manager
        dialog = self.make()
        with patch.object(manager, 'install_space_warnings', return_value=[]), \
                patch.object(manager, 'install_python', side_effect=RuntimeError('offline')):
            dialog.venv_button.click()
            dialog._installer.wait(5000)
            self.app.processEvents()
        self.assertIsNone(dialog.choice)
        self.assertIsNone(runtime.read_selection())
        self.assertFalse(dialog.retry_button.isHidden())
        self.assertIn('offline', dialog.log.toPlainText())


if __name__ == '__main__':
    unittest.main()
