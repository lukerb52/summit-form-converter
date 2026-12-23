"""Installer modes and frozen-worker transport (no console on Windows)."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import appinfo
import pdftotable


class InstallModeTests(unittest.TestCase):
    def test_frozen_build_owns_its_python(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(sys, 'frozen', True, create=True):
            self.assertEqual(appinfo.install_kind(), 'frozen')
            self.assertFalse(appinfo.manages_python())
            self.assertIn('bundled', appinfo.update_hint())

    def test_system_install_does_not_switch_to_private_venv(self):
        import runtime_bootstrap
        with patch.dict(os.environ, {'SUMMIT_INSTALL_KIND': 'system-package'}), patch('runtime_bootstrap.selected_python', side_effect=AssertionError('must not select Python')):
            self.assertIsNone(runtime_bootstrap.bootstrap('main.py'))
            self.assertFalse(appinfo.manages_python())

    def test_worker_command_is_not_python_dash_c_in_a_bundle(self):
        with patch.object(sys, 'frozen', True, create=True):
            cmd = pdftotable.worker_command('document.pdf', 'csv')
        self.assertEqual(cmd, [sys.executable, '--summit-extract-worker', 'document.pdf', 'csv'])


class WorkerTransportTests(unittest.TestCase):
    def test_windowed_worker_returns_result_with_stdout_disabled(self):
        with tempfile.TemporaryDirectory() as root:
            reply = Path(root) / 'result.json'
            output = str(Path(root) / 'file with spaces.csv')
            with patch.object(pdftotable, 'PDFToTable') as converter, patch.object(sys, 'stdout', None), patch.object(sys, 'stderr', None):
                converter.return_value.to_table.return_value = output
                code = pdftotable.worker_main(['input.pdf', 'csv', '--summit-worker-result', str(reply)])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(reply.read_text()), {'output': output})
            process = subprocess.CompletedProcess(['Summit.exe'], 0, '', '')
            self.assertEqual(pdftotable._extraction_result(pdftotable._worker_reply(process, reply)), output)

    def test_windowed_worker_preserves_exception_in_reply(self):
        with tempfile.TemporaryDirectory() as root:
            reply = Path(root) / 'result.json'
            with patch.object(pdftotable, 'PDFToTable', side_effect=RuntimeError('Document cannot be read')), patch.object(sys, 'stdout', None), patch.object(sys, 'stderr', None):
                code = pdftotable.worker_main(['bad.pdf', '--summit-worker-result', str(reply)])
            self.assertEqual(code, 1)
            process = subprocess.CompletedProcess(['Summit.exe'], 1, '', '')
            with self.assertRaisesRegex(RuntimeError, 'Document cannot be read'):
                pdftotable._extraction_result(pdftotable._worker_reply(process, reply))

    def test_invalid_reply_fails_with_diagnostic_not_a_fake_success(self):
        with tempfile.TemporaryDirectory() as root:
            process = subprocess.CompletedProcess(['Summit.exe'], 0, '', '')
            result = pdftotable._worker_reply(process, Path(root) / 'missing.json')
            with self.assertRaisesRegex(RuntimeError, 'valid result'):
                pdftotable._extraction_result(result)

    def test_frozen_parent_uses_reply_file_and_cleans_it(self):
        replies = []
        def run(command, **kwargs):
            index = command.index('--summit-worker-result')
            reply = Path(command[index + 1])
            replies.append(reply)
            reply.write_text(json.dumps({'output': '/tmp/result.csv'}))
            return subprocess.CompletedProcess(command, 0, '', '')
        with patch.object(sys, 'frozen', True, create=True), patch.object(pdftotable, 'run_process', side_effect=run):
            self.assertEqual(pdftotable.extract_in_subprocess('input.pdf'), '/tmp/result.csv')
        self.assertTrue(replies)
        self.assertTrue(all(not path.exists() for path in replies))


if __name__ == '__main__':
    unittest.main()
