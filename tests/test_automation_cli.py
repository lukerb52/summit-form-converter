"""The command line: convert, tool, tools and agent (phases 0 and 2 of AI_AUTOMATION_PLAN.md).

ReferenceParityTests (opt-in: SUMMIT_REFERENCE_TESTS=1, or a comma-separated list
of file names) extracts the reference PDFs twice, once with `convert` and once by
driving the window as a person does (Scan options → Extract data → Export), and
checks the files are the same.
"""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import zipfile

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PyQt6.QtCore import QCoreApplication, QSettings
from PyQt6.QtWidgets import QApplication, QFileDialog, QMessageBox

import automation_cli
import llm_providers as llm
import llmfakes
from test_automation_tools import ROWS, dialog_guard
from testsamples import ROOT, reference_pdf


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = automation_cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


class CliTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        for guard in dialog_guard():
            guard.start()
            self.addCleanup(guard.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.csv = self.root / 'in' / 'bundles.csv'
        self.csv.parent.mkdir()
        self.csv.write_text('\n'.join(','.join(row) for row in ROWS) + '\n', encoding='utf-8')

    def test_tools_lists_every_schema(self):
        code, out, _ = run_cli('tools')
        self.assertEqual(code, 0)
        self.assertIn('edit_cells', [tool['name'] for tool in json.loads(out)])
        code, out, _ = run_cli('tools', '--core')
        self.assertEqual(len(json.loads(out)), 9)

    def test_convert_writes_outputs_and_a_report(self):
        out = self.root / 'out'
        code, printed, _ = run_cli('convert', str(self.csv), '--out', str(out), '--export', 'xlsx,json,csv',
                                   '--project', '--default-settings')
        self.assertEqual(code, 0, printed)
        self.assertTrue(printed.startswith('clean: bundles.csv -> bundles.xlsx'))
        self.assertEqual(sorted(path.name for path in out.iterdir()),
                         ['bundles.json', 'bundles.report.json', 'bundles.summitfc', 'bundles.xlsx', 'bundles.zip'])
        report = json.loads((out / 'bundles.report.json').read_text('utf-8'))
        self.assertEqual((report['status'], report['errors'], report['marked_cells']), ('clean', [], 0))
        self.assertEqual(json.loads((out / 'bundles.json').read_text('utf-8'))[0],
                         {'Bundle': 'B-1', 'Species': 'Ash', 'BF': '100'})
        # A second run never replaces the outputs unless asked to.
        code, _, errors = run_cli('convert', str(self.csv), '--out', str(out), '--default-settings')
        self.assertEqual(code, 1)
        self.assertIn('already exists', errors)
        code, _, _ = run_cli('convert', str(self.csv), '--out', str(out), '--default-settings', '--overwrite')
        self.assertEqual(code, 0)
        code, printed, _ = run_cli('convert', str(self.root / 'missing.pdf'), '--out', str(out),
                                   '--default-settings')
        self.assertEqual(code, 1)
        self.assertTrue(printed.startswith('failed: missing.pdf'))

    def test_tool_runs_once_and_saves_only_when_asked(self):
        arguments = json.dumps({'cells': [{'cell': 'C2', 'value': '101'}], 'reason': 'printed total'})
        with patch('pathlib.Path.cwd', return_value=self.root):
            code, out, _ = run_cli('tool', 'edit_cells', '--open', str(self.csv), '--args', arguments,
                                   '--save', str(self.root / 'edited.summitfc'), '--default-settings')
        result = json.loads(out)
        self.assertEqual(code, 0, out)
        self.assertEqual(result['written'][0], {'cell': 'C2', 'value': '101', 'previous': '100'})
        self.assertTrue((self.root / 'edited.summitfc').is_file())
        self.assertEqual(self.csv.read_text('utf-8').splitlines()[1], 'B-1,Ash,100')
        code, out, _ = run_cli('tool', 'read_sheet', '--open', str(self.root / 'edited.summitfc'),
                               '--root', str(self.root), '--default-settings')
        self.assertEqual(json.loads(out)['marked'], ['C2'])
        code, out, _ = run_cli('tool', 'export', '--args', '{"format": "docx"}', '--root', str(self.root),
                               '--default-settings')
        self.assertEqual(code, 1)
        self.assertIn('format must be one of', json.loads(out)['error'])

    def test_main_dispatches_commands_without_a_window(self):
        import main
        with patch('runtime_bootstrap.bootstrap', return_value=None), \
                patch('dependency_manager.configure_tool_path'), patch.object(sys, 'argv', ['summit', 'tools']), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main.main(), 0)
        self.assertIn('summit_status', out.getvalue())
        done = subprocess.run([sys.executable, str(ROOT / 'src' / 'automation_cli.py'), 'tools', '--core'],
                              capture_output=True, text=True, timeout=120,
                              env=dict(os.environ, QT_QPA_PLATFORM='offscreen'))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(len(json.loads(done.stdout)), 9)


class AgentCliTests(unittest.TestCase):
    """`agent` over a scripted model: nothing reaches a network, and a key is never needed."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        for guard in dialog_guard():
            guard.start()
            self.addCleanup(guard.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.out = self.root / 'out'
        self.csv = self.root / 'in' / 'bundles.csv'
        self.csv.parent.mkdir()
        self.csv.write_text('\n'.join(','.join(row) for row in ROWS) + '\n', encoding='utf-8')
        models = patch.dict(os.environ, {'SUMMIT_AI_MODELS_FILE': str(self.root / 'ai-models.json')})
        models.start()
        self.addCleanup(models.stop)

    def agent(self, script, *extra, task='Check C2 against the printed total.'):
        """Run `agent` on the CSV with a scripted model: (provider, code, printed, errors)."""
        provider = llmfakes.ScriptedProvider(script)
        with patch.object(llm, 'make_provider', return_value=provider):
            code, printed, errors = run_cli('agent', str(self.csv), '--out', str(self.out), '--task', task,
                                            '--model', 'scripted-model', '--default-settings', *extra)
        return provider, code, printed, errors

    def test_a_run_writes_the_exports_a_project_and_a_report(self):
        provider, code, printed, errors = self.agent(
            [llmfakes.call('summit_status'),
             llmfakes.call('edit_cells', cells=[{'cell': 'C2', 'value': '101'}], reason='the printed total says 101'),
             'C2 read 100; the printed total says 101.'],
            '--export', 'xlsx,json')
        self.assertEqual(code, 2, printed + errors)  # a marked cell means a person should look
        self.assertTrue(printed.startswith('needs review: bundles.csv -> bundles.xlsx'), printed)
        self.assertEqual(sorted(path.name for path in self.out.iterdir()),
                         ['bundles.json', 'bundles.report.json', 'bundles.summitfc', 'bundles.xlsx'])
        report = json.loads((self.out / 'bundles.report.json').read_text('utf-8'))
        self.assertEqual((report['status'], report['errors'], report['mode']), ('needs review', [], 'autopilot'))
        self.assertEqual(report['provider']['model'], 'scripted-model')
        self.assertEqual(report['run']['status'], 'done')
        self.assertEqual(report['run']['answer'], 'C2 read 100; the printed total says 101.')
        self.assertEqual([change['tool'] for change in report['run']['changes']], ['edit_cells'])
        self.assertEqual(report['run']['changes'][0]['arguments']['cells'], [{'cell': 'C2', 'value': '101'}])
        self.assertEqual(report['needs_person']['marked_cells'], 1)
        self.assertTrue(report['transcript'])
        # The model saw the task and Summit's tools, and its edit reached the export.
        self.assertIn('Check C2 against the printed total.', json.dumps(provider.requests[0]['messages']))
        self.assertIn('edit_cells', provider.requests[0]['tools'])
        exported = json.loads((self.out / 'bundles.json').read_text('utf-8'))  # the edit made it a bundle
        self.assertEqual(exported['sheets']['Data'][1], ['B-1', 'Ash', '101'])
        self.assertEqual(self.csv.read_text('utf-8').splitlines()[1], 'B-1,Ash,100')  # the input is untouched
        code, out, _ = run_cli('tool', 'read_sheet', '--open', str(self.out / 'bundles.summitfc'),
                               '--root', str(self.out), '--default-settings')
        self.assertEqual(json.loads(out)['marked'], ['C2'])  # the ✓ mark is saved with the project

    def test_propose_stores_the_change_instead_of_making_it(self):
        _, code, printed, errors = self.agent(
            [llmfakes.call('edit_cells', cells=[{'cell': 'C2', 'value': '101'}], reason='the printed total says 101'),
             'C2 needs checking.'],
            '--mode', 'propose', '--export', 'json')
        self.assertEqual(code, 2, printed + errors)
        report = json.loads((self.out / 'bundles.report.json').read_text('utf-8'))
        self.assertEqual(report['needs_person']['pending_proposals'], 1)
        self.assertEqual(report['needs_person']['marked_cells'], 0)
        self.assertEqual(json.loads((self.out / 'bundles.json').read_text('utf-8'))[0]['BF'], '100')

    def test_a_run_that_changes_nothing_is_clean(self):
        _, code, printed, errors = self.agent([llmfakes.call('summit_status'), 'Every total reconciles.'],
                                              '--export', 'none')
        self.assertEqual(code, 0, printed + errors)
        self.assertTrue(printed.startswith('clean: bundles.csv -> bundles.summitfc'), printed)

    def test_the_agent_says_what_it_needs(self):
        with patch.object(llm, 'make_provider', return_value=llmfakes.ScriptedProvider([], model='')):
            code, _, errors = run_cli('agent')
        self.assertEqual(code, 1)
        for message in ('--task', 'at least one document', '--out', '--model'):
            self.assertIn(message, errors)

    def test_a_cloud_provider_needs_consent_and_says_what_it_sends(self):
        with patch.dict(os.environ, {'SUMMIT_TEST_KEY': 'sk-not-a-real-key'}):
            code, _, errors = run_cli('agent', str(self.csv), '--out', str(self.out), '--task', 'Check C2.',
                                      '--provider', 'openai', '--model', 'gpt-5',
                                      '--api-key-env', 'SUMMIT_TEST_KEY', '--default-settings')
        self.assertEqual(code, 1)
        self.assertIn('--send-to-cloud', errors)
        for item in llm.CLOUD_SENDS:
            self.assertIn(item, errors)
        self.assertNotIn('sk-not-a-real-key', errors)
        self.assertFalse(self.out.exists())  # it stops before it opens anything

    def test_a_missing_key_is_explained_before_any_document_is_opened(self):
        code, _, errors = run_cli('agent', str(self.csv), '--out', str(self.out), '--task', 'Check C2.',
                                  '--provider', 'anthropic', '--model', 'claude', '--api-key-env', 'SUMMIT_NO_KEY')
        self.assertEqual(code, 1)
        self.assertIn('$SUMMIT_NO_KEY is not set', errors)
        self.assertFalse(self.out.exists())


REFERENCE_PDFS = (('packing_list', 'Goodfellow.pdf'), ('packing_list', 'dimension.pdf'),
                  ('packing_list', 'olympic.pdf'), ('packing_list', 'oakcrest.pdf'), ('packing_list', 't&s.pdf'),
                  ('packing_list', 'scan11-18-2026-123926.pdf'), ('invoice', 'Invoice_INV73765_1771535498650.pdf'))
WANTED = os.environ.get('SUMMIT_REFERENCE_TESTS', '')


def _xlsx_cells(path):
    from openpyxl import load_workbook
    workbook = load_workbook(path)
    return {sheet.title: [[(cell.value, cell.fill.fgColor.rgb) for cell in row] for row in sheet.iter_rows()]
            for sheet in workbook.worksheets}


def _zip_members(path):
    with zipfile.ZipFile(path) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


@unittest.skipUnless(WANTED, 'set SUMMIT_REFERENCE_TESTS=1 (slow: OCR of every reference scan)')
class ReferenceParityTests(unittest.TestCase):
    """convert writes the same files as the window's Export step."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def gui_exports(self, pdf, out, recognition, dpi):
        from gui import MainWindow
        from tableocr import AUTO_RECOGNITION
        settings = QSettings(str(out / 'settings.ini'), QSettings.Format.IniFormat)
        window = MainWindow(settings=settings)
        self.addCleanup(window.deleteLater)
        done = []
        window.extraction_finished.connect(lambda ok, message: done.append((ok, message)))
        window.open_path(str(pdf))
        window.pack_selector.setCurrentIndex(window.pack_selector.findData('auto'))
        window.profile_selector.setCurrentIndex(window.profile_selector.findData(None))
        window.ocr_mode.setCurrentIndex(window.ocr_mode.findData({'auto': AUTO_RECOGNITION, 'table': True}[recognition]))
        window.ocr_dpi.setCurrentIndex(window.ocr_dpi.findData(dpi))
        window.scan_extract_button.click()
        deadline = time.monotonic() + 3600
        while not done and time.monotonic() < deadline:
            QCoreApplication.processEvents()
            time.sleep(0.02)
        self.assertEqual(done[:1], [(True, done[0][1] if done else '')], done)

        def answer(_parent, title, *_rest):
            return (QMessageBox.StandardButton.Yes if title.startswith('Export unverified')
                    else QMessageBox.StandardButton.No)
        for kind, suffix in (('xlsx', '.xlsx'), ('csv', '.zip'), ('json', '.json')):
            target = out / f'gui{suffix}'
            with patch.object(QFileDialog, 'getSaveFileName', return_value=(str(target), '')), \
                    patch.object(QMessageBox, 'question', side_effect=answer):
                window.export_data(kind)
            self.assertTrue(target.is_file(), kind)
        window.unsaved_changes = False
        window.organizer._saved = window.organizer._plan
        return out / 'gui.xlsx', out / 'gui.zip', out / 'gui.json'

    def test_convert_matches_the_export_step(self):
        wanted = None if WANTED in ('1', 'all') else set(WANTED.split(','))
        for kind, name in REFERENCE_PDFS:
            pdf = reference_pdf(kind, name)
            if pdf is None or (wanted and name not in wanted):
                continue
            with self.subTest(name), tempfile.TemporaryDirectory() as temp:
                out = Path(temp)
                started = time.monotonic()
                code, printed, errors = run_cli('convert', str(pdf), '--out', str(out / 'cli'), '--export',
                                                'xlsx,csv,json', '--recognition', 'table', '--resolution', '300',
                                                '--default-settings')
                cli_seconds = time.monotonic() - started
                self.assertIn(code, (0, 2), printed + errors)
                stem = pdf.stem
                excel, archive, data = self.gui_exports(pdf, out, 'table', 300)
                self.assertEqual(_xlsx_cells(out / 'cli' / f'{stem}.xlsx'), _xlsx_cells(excel))
                self.assertEqual(_zip_members(out / 'cli' / f'{stem}.zip'), _zip_members(archive))
                self.assertEqual(json.loads((out / 'cli' / f'{stem}.json').read_text('utf-8')),
                                 json.loads(data.read_text('utf-8')))
                report = json.loads((out / 'cli' / f'{stem}.report.json').read_text('utf-8'))
                print(f'\n{name}: {report["status"]}, {len(report.get("tables", []))} table(s), '
                      f'{report.get("marked_cells", 0)} marked, pack '
                      f'{(report.get("pack") or {}).get("name", "none")}, CLI {cli_seconds:.0f} s',
                      file=sys.stderr)


if __name__ == '__main__':
    unittest.main()
