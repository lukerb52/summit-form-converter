import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

import processcontrol as control


class ProcessControlTests(unittest.TestCase):
    def test_success_preserves_output_and_return_code(self):
        result = control.run_process([sys.executable, '-c',
                                      'import sys; print("ok"); sys.stderr.write("err"); sys.exit(3)'])
        self.assertEqual((result.returncode, result.stdout, result.stderr), (3, 'ok\n', 'err'))

    def test_pre_cancel_does_not_launch(self):
        with patch.object(control.subprocess, 'Popen') as popen:
            with self.assertRaisesRegex(control.ProcessCancelled, 'cancelled.*retry'):
                control.run_process(['unused'], cancel=lambda: True)
        popen.assert_not_called()

    def test_windows_uses_group_and_argument_list_taskkill(self):
        process = Mock(pid=123, returncode=0)
        process.communicate.side_effect = [subprocess.TimeoutExpired('test', .1), ('', '')]
        calls = iter([False, False, True])
        with (patch.object(control.os, 'name', 'nt'),
              patch.object(control.subprocess, 'CREATE_NEW_PROCESS_GROUP', 512, create=True),
              patch.object(control.subprocess, 'Popen', return_value=process) as popen,
              patch.object(control.subprocess, 'run') as run,
              patch.object(control.os, 'killpg', create=True) as killpg):
            with self.assertRaises(control.ProcessCancelled):
                control.run_process(['tool', 'file & unsafe.pdf'], cancel=lambda: next(calls))
            self.assertEqual(popen.call_args.kwargs['creationflags'], 512)
            self.assertNotIn('start_new_session', popen.call_args.kwargs)
            self.assertEqual(run.call_args.args[0], ['taskkill', '/PID', '123', '/T', '/F'])
            self.assertNotIn('shell', run.call_args.kwargs)
            killpg.assert_not_called()
        process.stdout.close.assert_called()

    def test_windows_exited_race_and_unclosed_child_pipe_are_bounded(self):
        process = Mock(pid=124)
        process.kill.side_effect = ProcessLookupError()
        process.communicate.side_effect = subprocess.TimeoutExpired('test', .1)
        process.wait.side_effect = subprocess.TimeoutExpired('test', .1)
        with (patch.object(control.os, 'name', 'nt'),
              patch.object(control.subprocess, 'run', side_effect=FileNotFoundError()),
              patch.object(control.os, 'killpg', create=True) as killpg):
            control.terminate_tree(process, grace=.01)
            killpg.assert_not_called()
        process.stdout.close.assert_called_once()
        process.stderr.close.assert_called_once()
        self.assertTrue(all('timeout' in call.kwargs for call in process.communicate.call_args_list))

    @unittest.skipUnless(os.name == 'posix', 'POSIX process groups')
    def test_real_tree_cancellation_and_timeout(self):
        # Child ignores TERM and holds the parent's output pipe open, including
        # after the parent dies. Cleanup must escalate and must never hang.
        child = ('import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); '
                 'print("ready", flush=True); time.sleep(60)')
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / 'pid'
            script = ('import subprocess,sys,time; '
                      f'p=subprocess.Popen([sys.executable,"-c",{child!r}]); '
                      f'open({str(marker)!r},"w").write(str(p.pid)); time.sleep(60)')
            token = threading.Event()
            def cancel_when_started():
                for _ in range(200):
                    if marker.exists():
                        time.sleep(.1)
                        token.set()
                        return
                    time.sleep(.01)
                token.set()
            watcher = threading.Thread(target=cancel_when_started)
            watcher.start()
            start = time.monotonic()
            try:
                with self.assertRaises(control.ProcessCancelled):
                    control.run_process([sys.executable, '-c', script], cancel=token.is_set)
            finally:
                watcher.join(3)
            self.assertLess(time.monotonic() - start, 4)
            pid = int(marker.read_text())
            # Linux may briefly retain the dead orphan as a zombie.
            stat = Path(f'/proc/{pid}/stat')
            if stat.exists():
                self.assertEqual(stat.read_text().rsplit(')', 1)[1].split()[0], 'Z')
            with self.assertRaisesRegex(RuntimeError, 'timeout'):
                control.run_process([sys.executable, '-c', 'import time; time.sleep(60)'], timeout=.1)

    def test_worker_cancel_before_start_reports_error_without_success(self):
        from ocrpdf import OCRThread
        from pdftotable import CamelotThread
        for worker in (OCRThread('/tmp/input.pdf'), CamelotThread('/tmp/input.pdf', 'csv')):
            errors, results = [], []
            worker.error.connect(errors.append)
            worker.result_ready.connect(results.append)
            worker.cancel()
            worker.run()
            self.assertEqual(results, [])
            self.assertEqual(len(errors), 1)
            self.assertIn('cancelled', errors[0])

    def test_camelot_running_cancel_reports_error(self):
        from pdftotable import CamelotThread
        worker = CamelotThread('/tmp/input.pdf', 'csv')
        errors, results = [], []
        worker.error.connect(errors.append)
        worker.result_ready.connect(results.append)
        def run(command, **kwargs):
            worker.cancel()
            self.assertTrue(kwargs['cancel']())
            raise control.ProcessCancelled('Table extraction cancelled. You can retry when ready.')
        with patch('pdftotable.run_process', side_effect=run):
            worker.run()
        self.assertIn('cancelled', errors[0])
        self.assertEqual(results, [])

    def test_tesseract_region_uses_tree_managed_timeout(self):
        import tableocr
        budget = tableocr.Budget(tableocr.Options(call_timeout=.1))
        image = Mock()
        with patch('tableocr.run_process', side_effect=RuntimeError('Table OCR region timeout exceeded')) as run:
            with self.assertRaisesRegex(RuntimeError, 'region timeout'):
                tableocr.tesseract(image, budget)
        self.assertEqual(run.call_args.kwargs['timeout'], .1)
        self.assertFalse(run.call_args.kwargs['cancel']())

    def test_ocr_thread_running_cancellation_is_not_raised(self):
        from ocrpdf import OCRThread
        worker = OCRThread('/tmp/input.pdf')
        errors = []
        worker.error.connect(errors.append)
        def run(command, **kwargs):
            worker.cancel()
            self.assertTrue(kwargs['cancel']())
            raise control.ProcessCancelled('OCR cancelled. You can retry when ready.')
        with patch('ocrpdf.run_process', side_effect=run):
            worker.run()
        self.assertIn('cancelled', errors[0])


if __name__ == '__main__':
    unittest.main()
