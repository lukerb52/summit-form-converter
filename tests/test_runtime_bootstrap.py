"""No installer/network or GUI is started by these runtime regression tests."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock

import runtime_bootstrap as runtime
import dependency_manager as manager


class RuntimeBootstrapTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Path(self.tmp.name) / 'Summit' / 'runtime.json'
        self.selection = patch.object(runtime, 'settings_path', return_value=self.store)
        self.selection.start()
        self.addCleanup(self.selection.stop)

    def test_atomic_boolean_store_and_backend_contract(self):
        self.assertIsNone(runtime.read_selection())
        manager.activate_venv(True)
        self.assertTrue(runtime.read_selection())
        self.assertEqual(manager.selected_python(), str(manager.venv_python()))
        manager.activate_venv(False)
        self.assertFalse(runtime.read_selection())
        self.assertEqual(manager.selected_python(), manager.system_python())
        self.assertEqual(list(self.store.parent.iterdir()), [self.store])

    def test_corrupt_or_non_boolean_store_is_unconfigured(self):
        self.store.parent.mkdir(parents=True)
        for content in ('{', '{}', '[]', '{"use_managed_venv": "false"}'):
            self.store.write_text(content)
            self.assertIsNone(runtime.read_selection())

    def test_legacy_migration_is_persist_only_and_json_wins(self):
        settings = Mock()
        settings.contains.return_value = True
        settings.value.return_value = True
        with patch.object(runtime.os, 'execve') as execute:
            runtime.migrate_qsettings(settings)
            execute.assert_not_called()
        self.assertTrue(runtime.read_selection())
        runtime.save_selection(False)
        runtime.migrate_qsettings(settings)
        self.assertFalse(runtime.read_selection())

    def test_missing_runtime_diagnostic(self):
        runtime.save_selection(True)
        with patch.object(runtime, 'venv_python', return_value=Path(self.tmp.name) / 'absent'):
            self.assertIn('missing', runtime.bootstrap('main.py'))

    def test_venv_symlink_alias_uses_prefix_not_executable(self):
        runtime.save_selection(True)
        with patch.object(runtime.sys, 'prefix', str(runtime.venv_directory())), \
                patch.object(runtime, 'venv_python', return_value=Path(sys.executable)), \
                patch.object(runtime.os, 'execve') as execute:
            self.assertIsNone(runtime.bootstrap('main.py'))
            execute.assert_not_called()

    def test_system_selection_exits_current_venv_even_with_same_executable(self):
        runtime.save_selection(False)
        with patch.object(runtime.sys, 'prefix', '/test/venv'), \
                patch.object(runtime.sys, 'base_prefix', '/test/base'), \
                patch.dict(os.environ, {}, clear=True), \
                patch.object(runtime.os, 'execve') as execute:
            runtime.bootstrap('main.py')
            execute.assert_called_once()
            self.assertEqual(execute.call_args.args[2][runtime._REDIRECT_MARKER], 'system')

    def test_redirect_marker_stops_failed_activation_loop(self):
        runtime.save_selection(False)
        with patch.object(runtime.sys, 'prefix', '/test/venv'), \
                patch.object(runtime.sys, 'base_prefix', '/test/base'), \
                patch.dict(os.environ, {runtime._REDIRECT_MARKER: 'system'}), \
                patch.object(runtime.os, 'execve') as execute:
            self.assertIn('did not activate', runtime.bootstrap('main.py'))
            execute.assert_not_called()

    def test_main_import_does_not_import_qt_or_launch(self):
        script = "import sys, main; assert not any(n.startswith('PyQt6') for n in sys.modules)"
        subprocess.run([sys.executable, '-c', script], cwd=Path(__file__).resolve().parents[1] / 'src',
                       check=True, timeout=15)

    def test_native_tool_health_and_english_language(self):
        good = subprocess.CompletedProcess([], 0, 'tesseract 5.4', '')
        languages = subprocess.CompletedProcess([], 0, 'List of languages:\neng\nosd\n', '')
        with patch.object(manager, 'tool_path', return_value='/tool'), \
                patch.object(manager.subprocess, 'run', side_effect=[good, languages]) as run:
            self.assertEqual(manager.native_tool_status('tesseract'), '/tool')
            self.assertTrue(all(call.kwargs['timeout'] == 8 for call in run.call_args_list))
        languages.stdout = 'osd\n'
        with patch.object(manager, 'tool_path', return_value='/tool'), \
                patch.object(manager.subprocess, 'run', side_effect=[good, languages]):
            self.assertIn('Read error:', manager.native_tool_status('tesseract'))

    def test_native_missing_broken_and_timeout_distinct(self):
        with patch.object(manager, 'tool_path', return_value=None):
            self.assertEqual(manager.native_tool_status('gs'), 'Missing')
        for failure in (OSError('broken'), subprocess.TimeoutExpired('gs', 8)):
            with patch.object(manager, 'tool_path', return_value='/tool'), \
                    patch.object(manager.subprocess, 'run', side_effect=failure):
                self.assertTrue(manager.native_tool_status('gs').startswith('Read error:'))

    def test_fitz_alias_and_health_import(self):
        self.assertIn(('PyMuPDF', 'PyMuPDF>=1.23'), manager.PYTHON_PACKAGES)
        self.assertIn("'PyMuPDF': 'fitz'", manager._PROBE)
        self.assertIn("'PyMuPDF': 'fitz'", manager._HEALTH_PROBE)
        self.assertIn('importlib.import_module', manager._HEALTH_PROBE)

    def test_fitz_health_import_failure_overrides_installed_metadata(self):
        import contextlib
        import importlib
        import importlib.metadata
        import io
        distribution = Mock(version='1.24')
        distribution.read_text.return_value = 'pip'
        output = io.StringIO()
        with patch.object(sys, 'argv', ['probe', json.dumps(['PyMuPDF'])]), \
                patch.object(importlib.metadata, 'distribution', return_value=distribution), \
                patch.object(importlib, 'import_module', side_effect=ImportError('fitz library is broken')) as load, \
                contextlib.redirect_stdout(output):
            exec(manager._HEALTH_PROBE, {})
        load.assert_called_once_with('fitz')
        self.assertTrue(json.loads(output.getvalue())['PyMuPDF'].startswith('Missing: import failed:'))


if __name__ == '__main__':
    unittest.main()
