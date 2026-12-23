"""Automation tools on a headless Summit window (phase 0 of AI_AUTOMATION_PLAN.md).

Every test runs with Qt's dialogs replaced by a function that fails the test, so
any QMessageBox, QFileDialog, QInputDialog or exec() reached under automation is
caught (the non-interactive guard).
"""
import csv
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
import zipfile

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PyQt6.QtWidgets import QApplication, QDialog, QFileDialog, QInputDialog, QMessageBox

import automation_tools
from automation_session import HeadlessSession
import prompter
from testsamples import pack_root


def _dialog_opened(*_args, **_kwargs):
    raise AssertionError('A dialog was opened under automation.')


def dialog_guard():
    """Patches that fail the test if any dialog opens."""
    targets = [(QMessageBox, name) for name in ('question', 'information', 'warning', 'critical', 'exec')]
    targets += [(QFileDialog, name) for name in ('getOpenFileName', 'getOpenFileNames', 'getSaveFileName',
                                                 'getExistingDirectory')]
    targets += [(QInputDialog, name) for name in ('getText', 'getInt', 'getItem', 'getDouble')]
    targets += [(QDialog, 'exec')]
    return [patch.object(owner, name, _dialog_opened) for owner, name in targets]


ROWS = [['Bundle', 'Species', 'BF'], ['B-1', 'Ash', '100'], ['B-2', 'Oak', '250'], ['B-3', 'Ash', '50']]


class RegistryTests(unittest.TestCase):
    def test_every_tool_has_a_portable_schema(self):
        self.assertGreaterEqual(len(automation_tools.TOOLS), 20)
        for tool in automation_tools.TOOLS.values():
            with self.subTest(tool.name):
                self.assertRegex(tool.name, r'^[a-z_]{1,64}$')
                self.assertTrue(tool.description.strip())
                self.assertIn(tool.access, automation_tools.ACCESS)
                schema = tool.parameters
                # OpenAI, Anthropic and MCP all take a plain object schema at the top.
                self.assertEqual(schema['type'], 'object')
                self.assertFalse({'anyOf', 'oneOf', 'allOf', '$ref', 'not'} & set(schema))
                self.assertIs(schema['additionalProperties'], False)
                self.assertTrue(set(schema['required']) <= set(schema['properties']))
                for name, prop in schema['properties'].items():
                    self.assertTrue(prop.get('description'), f'{tool.name}.{name} has no description')
                json.dumps(tool.definition())

    def test_core_set_for_small_models(self):
        core = {definition['name'] for definition in automation_tools.definitions(core_only=True)}
        self.assertEqual(core, {'summit_status', 'read_sheet', 'list_checks', 'cell_evidence', 'open_document',
                                'extract', 'edit_cells', 'export', 'view_region'})

    def test_validation_says_how_to_fix_the_call(self):
        schema = automation_tools.TOOLS['edit_cells'].parameters
        problems = automation_tools.validate({'cells': [{'cell': 'B2'}], 'colour': 1}, schema)
        text = '; '.join(problems)
        self.assertIn('missing "reason"', text)
        self.assertIn('cells[0] is missing "value"', text)
        self.assertIn('has no "colour"', text)
        self.assertIn('"reason"', text)
        problems = automation_tools.validate({'format': 'docx'}, automation_tools.TOOLS['export'].parameters)
        self.assertIn('format must be one of "xlsx"', problems[0])
        problems = automation_tools.validate({'steps': True}, automation_tools.TOOLS['undo'].parameters)
        self.assertIn('steps must be an integer', problems[0])


class PrompterTests(unittest.TestCase):
    def test_a_person_gets_the_dialog_with_the_same_arguments(self):
        buttons = QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes) as asked:
            answer = prompter.question(None, 'Title', 'Text?', buttons, QMessageBox.StandardButton.No, key='k')
        self.assertEqual(answer, QMessageBox.StandardButton.Yes)
        asked.assert_called_once_with(None, 'Title', 'Text?', buttons, QMessageBox.StandardButton.No)

    def test_automation_answers_or_takes_the_cautious_choice(self):
        button = QMessageBox.StandardButton
        with patch.object(QMessageBox, 'question', _dialog_opened), \
                patch.object(QMessageBox, 'warning', _dialog_opened), \
                prompter.automated({'replace': 'discard', 'export': True}) as automation:
            choices = button.Save | button.Discard | button.Cancel
            self.assertEqual(prompter.question(None, 'Unsaved', 'Save?', choices, button.Cancel, key='replace'),
                             button.Discard)
            self.assertEqual(prompter.question(None, 'Export?', 'Go?', key='export'), button.Yes)
            self.assertEqual(prompter.question(None, 'Other', 'Sure?', choices, button.Save, key='other'),
                             button.Cancel)
            self.assertEqual(prompter.question(None, 'Open', 'Open it?', key='open'), button.No)
            prompter.warning(None, 'Careful', 'Something happened')
            self.assertEqual(prompter.save_file_name(None, 'Save', '', '*.pdf', key='path'), ('', ''))
        self.assertEqual([q['by'] for q in automation.questions], ['answer', 'answer', 'escape', 'escape', 'escape'])
        self.assertEqual(automation.messages, [{'level': 'warning', 'title': 'Careful', 'text': 'Something happened'}])
        self.assertIsNone(prompter.active())


class SessionTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        for guard in dialog_guard():
            guard.start()
            self.addCleanup(guard.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'work'
        self.root.mkdir()
        self.session = self.make_session()

    def make_session(self, **options):
        session = HeadlessSession(roots=[self.root], user_settings=False, **options)
        self.addCleanup(session.close)
        return session

    def write_csv(self, name='bundles.csv', rows=ROWS):
        path = self.root / name
        with open(path, 'w', newline='', encoding='utf-8') as handle:
            csv.writer(handle).writerows(rows)
        return path

    def call(self, tool_name, /, via=None, **arguments):
        result = (via or self.session).call(tool_name, arguments)
        json.dumps(result)  # every result is JSON
        return result

    def ok(self, tool_name, /, via=None, **arguments):
        result = self.call(tool_name, via, **arguments)
        self.assertTrue(result['ok'], result)
        return result


class SessionToolTests(SessionTestCase):
    def test_edit_marks_cells_with_provenance_and_undo_restores(self):
        source = self.write_csv()
        opened = self.ok('open_document', path=str(source))
        self.assertEqual(opened['tables'][0]['rows'], 3)
        sheet = self.ok('read_sheet')
        self.assertEqual(sheet['heading_row'], 1)
        self.assertEqual(sheet['columns'], ['A: Bundle', 'B: Species', 'C: BF'])
        self.assertEqual(sheet['rows'][1], {'row': 3, 'cells': ['B-2', 'Oak', '250']})

        result = self.ok('edit_cells', cells=[{'cell': 'B2', 'value': 'White Ash'}],
                         reason='page 1 reads White Ash', evidence='page_image')
        self.assertEqual(result['written'], [{'cell': 'B2', 'value': 'White Ash', 'previous': 'Ash'}])
        window = self.session.window
        bundle = window.extraction_bundle
        self.assertEqual(bundle['sheets']['Data'][1][1], 'White Ash')
        self.assertTrue(bundle['sheet_rechecks']['Data'][0][1])
        written = bundle['sheet_provenance']['Data'][0][1]
        self.assertEqual((written['by'], written['tool'], written['previous'], written['evidence']),
                         ('automation', 'edit_cells', 'Ash', 'page_image'))
        checks = self.ok('list_checks')
        self.assertEqual(checks['marked'][0]['cell'], 'B2')
        self.assertIn('page 1 reads White Ash', checks['marked'][0]['why'][0])
        evidence = self.ok('cell_evidence', cell='B2')
        self.assertTrue(evidence['marked'])
        self.assertEqual(evidence['written_by']['reason'], 'page 1 reads White Ash')
        self.assertEqual(window.ai_log[-1]['tool'], 'edit_cells')
        self.assertTrue(window.unsaved_changes)

        self.ok('undo')
        self.assertIsNone(window.extraction_bundle)  # back to the plain table it was
        self.assertEqual(window.rows, ROWS)
        self.assertEqual(self.call('undo')['ok'], False)

    def test_formulas_exports_and_project_round_trip(self):
        source = self.write_csv()
        self.ok('open_document', path=str(source))
        self.ok('edit_rows', action='insert', at=5, count=1)
        self.ok('edit_cells', cells=[{'cell': 'A5', 'value': 'Total'}, {'cell': 'C5', 'value': '=SUM(C2:C4)'}],
                reason='sum of the bundles')
        sheet = self.ok('read_sheet')
        self.assertEqual(sheet['rows'][-1]['cells'], ['Total', '', '400'])
        self.assertEqual(sheet['formulas'], {'C5': '=SUM(C2:C4)'})
        self.assertEqual(sheet['marked'], ['A5', 'C5'])

        excel = self.ok('export', format='xlsx')
        self.assertEqual(Path(excel['path']), self.root / 'summit_export.xlsx')
        self.assertEqual(excel['marked_cells'], 2)
        from openpyxl import load_workbook
        workbook = load_workbook(excel['path'])
        self.assertEqual(workbook['Data']['C5'].value, '=SUM(C2:C4)')
        self.assertEqual(workbook['Data']['C5'].fill.fgColor.rgb[-6:], 'FDE68A')
        again = self.ok('export', format='xlsx')
        self.assertEqual(Path(again['path']).name, 'summit_export (2).xlsx')
        plain = self.ok('export', format='xlsx', path='plain.xlsx', highlight_checks=False)
        self.assertNotEqual(load_workbook(plain['path'])['Data']['C5'].fill.fgColor.rgb[-6:], 'FDE68A')
        report = self.ok('export', format='pdf', path='report.pdf')
        self.assertGreater(Path(report['path']).stat().st_size, 500)
        bundle_zip = self.ok('export', format='csv', path=str(self.root / 'tables'))
        with zipfile.ZipFile(bundle_zip['path']) as archive:
            self.assertIn('01_Data.csv', archive.namelist())
        data = json.loads(Path(self.ok('export', format='json', path='data.json')['path']).read_text('utf-8'))
        self.assertEqual(data['sheets']['Data'][4], ['Total', '', '400'])

        saved = self.ok('save_project', path='work.summitfc')
        other = self.make_session()
        self.ok('open_document', via=other, path=saved['path'])
        bundle = other.window.extraction_bundle
        self.assertEqual(bundle['sheet_formulas']['Data'], {'3,2': '=SUM(C2:C4)'})
        self.assertTrue(bundle['sheet_rechecks']['Data'][3][2])
        self.assertEqual([entry['tool'] for entry in other.window.ai_log][:3],
                         ['open_document', 'edit_rows', 'edit_cells'])

    def test_files_stay_inside_the_roots_and_inputs_are_never_written(self):
        source = self.write_csv()
        self.ok('open_document', path=str(source))
        result = self.call('export', format='csv', path=str(source.with_suffix('.zip')))
        self.assertTrue(result['ok'])
        refused = self.call('export', format='json', path=str(self.root.parent / 'outside.json'))
        self.assertFalse(refused['ok'])
        self.assertIn('outside the folders', refused['error'])
        self.assertFalse((self.root.parent / 'outside.json').exists())
        refused = self.call('open_document', path=str(self.root.parent / 'elsewhere.csv'))
        self.assertIn('outside the folders', refused['error'])
        self.assertEqual(source.read_text('utf-8').splitlines()[1], 'B-1,Ash,100')
        existing = self.root / 'taken.json'
        existing.write_text('keep', 'utf-8')
        refused = self.call('export', format='json', path=str(existing), overwrite=True)
        self.assertIn('does not overwrite', refused['error'])
        self.assertEqual(existing.read_text('utf-8'), 'keep')
        allowed = self.make_session(allow_overwrite=True)
        self.ok('open_document', via=allowed, path=str(source))
        self.ok('export', via=allowed, format='json', path=str(existing), overwrite=True)
        self.assertNotEqual(existing.read_text('utf-8'), 'keep')
        # Overwriting is allowed for outputs, never for an input: here the project it opened.
        project = self.ok('save_project', via=allowed, path='input.summitfc')['path']
        self.ok('open_document', via=allowed, path=project, discard_unsaved=True)
        before = Path(project).read_bytes()
        refused = self.call('save_project', via=allowed, path=project, overwrite=True)
        self.assertIn('input', refused['error'])
        refused = self.call('export', via=allowed, format='csv', path=str(source), overwrite=True)
        self.assertIn('.zip file', refused['error'])
        self.assertEqual(Path(project).read_bytes(), before)
        rootless = HeadlessSession(user_settings=False)
        self.addCleanup(rootless.close)
        self.assertIn('--root', rootless.call('open_document', {'path': str(source)})['error'])

    def test_unsaved_changes_are_kept_unless_discarded(self):
        self.ok('open_document', path=str(self.write_csv()))
        self.ok('edit_cells', cells=[{'cell': 'C2', 'value': '101'}], reason='re-read')
        other = self.write_csv('other.csv', [['X'], ['1']])
        refused = self.call('open_document', path=str(other))
        self.assertFalse(refused['ok'])
        self.assertIn('discard_unsaved', refused['error'])
        self.assertEqual(self.session.window.rows[1][2], '101')
        self.ok('open_document', path=str(other), discard_unsaved=True)
        self.assertEqual(self.session.window.rows, [['X'], ['1']])

    def test_rows_columns_types_and_subtotals(self):
        self.ok('open_document', path=str(self.write_csv()))
        self.ok('edit_rows', action='move', rows=[4], at=2)
        self.assertEqual([row[0] for row in self.session.window.rows[1:]], ['B-3', 'B-1', 'B-2'])
        self.ok('edit_rows', action='duplicate', rows=[2])
        self.ok('edit_rows', action='delete', rows=[3])
        self.assertEqual([row[0] for row in self.session.window.rows[1:]], ['B-3', 'B-1', 'B-2'])
        columns = self.ok('edit_columns', action='insert', at='B', name='Grade')['columns']
        self.assertEqual(columns, ['A: Bundle', 'B: Grade', 'C: Species', 'D: BF'])
        self.ok('edit_columns', action='rename', columns=['B'], name='Grd')
        self.ok('edit_columns', action='move', columns=['D'], at='A')
        self.assertEqual(self.session.window.rows[0], ['BF', 'Bundle', 'Grd', 'Species'])
        self.ok('edit_columns', action='delete', columns=['C'])
        self.ok('subtotals', action='apply', group_by='C', columns=['A'])
        kinds = self.session.window._row_kinds()
        self.assertIn('subtotal', kinds)
        self.assertIn('grandtotal', kinds)
        self.ok('subtotals', action='remove')
        self.assertNotIn('subtotal', self.session.window._row_kinds())
        self.ok('edit_rows', action='set_type', rows=[2], type='group')
        self.assertEqual(self.session.window._row_kinds()[0], 'group')
        self.assertFalse(self.call('edit_rows', action='delete', rows=[99])['ok'])
        steps = len(self.session.undo_kinds)
        self.ok('undo', steps=steps)
        self.assertEqual(self.session.window.rows, ROWS)

    def test_status_find_choose_and_plan(self):
        self.ok('open_document', path=str(self.write_csv()))
        status = self.ok('summit_status')
        self.assertEqual(status['document'], 'bundles.csv')
        self.assertEqual(status['tables'][0]['name'], 'Data')
        self.assertEqual(status['scan_options']['pack'], self.session.window.pack_selector.currentData())
        found = self.ok('find_cells', query='ash')
        self.assertEqual([match['cell'] for match in found['matches']], ['B2', 'B4'])
        self.assertEqual(self.ok('find_cells', query=r'^B-\d$', regex=True)['total'], 3)
        plan = self.ok('update_plan', steps=[{'step': 'Check BF', 'status': 'in_progress'}])
        self.assertEqual(plan['plan'][0]['status'], 'in_progress')
        self.assertFalse(self.call('read_sheet', sheet='Nope')['ok'])
        self.assertIn('B7', self.call('cell_evidence', cell='B7')['error'])
        self.assertIn('make_packing_list', self.call('export', format='packing_list_pdf')['error'])
        self.assertIn('Nope', self.call('choose_export_tables', tables=['Nope'])['error'])

    def test_export_table_choice_and_override(self):
        self.ok('open_document', path=str(self.write_csv()))
        self.ok('edit_cells', cells=[{'cell': 'A2', 'value': 'B-1a'}], reason='re-read')  # now a bundle
        bundle = self.session.window.extraction_bundle
        bundle['sheets']['Extra'] = [['Note'], ['hello']]
        self.session.window._set_extraction(bundle, active='Data')
        chosen = self.ok('choose_export_tables', tables=['Extra'])
        self.assertEqual(chosen['tables'], ['Extra'])
        data = json.loads(Path(self.ok('export', format='json', path='one.json')['path']).read_text('utf-8'))
        self.assertEqual(list(data['sheets']), ['Extra'])
        data = json.loads(Path(self.ok('export', format='json', path='both.json',
                                       tables=['Extra', 'Data'])['path']).read_text('utf-8'))
        self.assertEqual(list(data['sheets']), ['Extra', 'Data'])
        self.assertEqual(self.ok('choose_export_tables', reset=True)['tables'], ['Data', 'Extra'])
        self.assertIn('.xlsx file', self.call('export', format='xlsx', path='wrong.pdf')['error'])

    def test_read_only_sessions_refuse_changes(self):
        reader = self.make_session(read_only=True)
        self.ok('open_document', via=reader, path=str(self.write_csv()))
        refused = self.call('edit_cells', via=reader, cells=[{'cell': 'A2', 'value': 'x'}], reason='r')
        self.assertIn('read-only', refused['error'])
        self.assertIn('read-only', self.call('export', via=reader, format='json')['error'])


@unittest.skipUnless(pack_root() and (pack_root() / 'summit-packing-list').is_dir(),
                     'needs the summit-packing-list pack checkout')
class PackingListToolTests(SessionTestCase):
    def make_session(self, **options):
        from contentpacks import load_pack
        packs = [load_pack(pack_root() / 'summit-packing-list')]
        with patch('contentpacks.list_packs', return_value=packs):
            return super().make_session(**options)

    def test_make_packing_list_and_export_only_it(self):
        rows = [['Bundle', 'Thickness', 'Species', 'Grade', 'Status', 'BF'],
                ['B-1', '5/4', 'Ash', 'Select', 'KD', '1,000'], ['B-2', '4/4', 'Oak', 'Select', 'KD', '500']]
        self.ok('open_document', path=str(self.write_csv('list.csv', rows)))
        made = self.ok('make_packing_list')
        self.assertEqual(made['columns']['bundle_id'], 'A')
        self.assertIn(made['sheet'], self.session.window.extraction_bundle['sheets'])
        again = self.call('make_packing_list')
        self.assertIn('replace: true', again['error'])
        self.ok('make_packing_list', replace=True)
        exported = self.ok('export', format='packing_list_pdf', path='list.pdf')
        self.assertEqual(exported['tables'], [made['sheet']])
        self.ok('undo')
        self.assertNotIn(made['sheet'], (self.session.window.extraction_bundle or {}).get('sheets', {}))


class PdfToolTests(SessionTestCase):
    def make_pdf(self, pages=2):
        try:
            import pymupdf
        except ModuleNotFoundError:
            import fitz as pymupdf
        path = self.root / 'scan.pdf'
        document = pymupdf.open()
        for number in range(pages):
            page = document.new_page(width=612, height=792)
            page.insert_text((72, 60), f'Page {number + 1} bundle list', fontsize=14)
            for r, row in enumerate(ROWS):
                for c, value in enumerate(row):
                    rect = pymupdf.Rect(72 + c * 120, 100 + r * 24, 192 + c * 120, 124 + r * 24)
                    page.draw_rect(rect, color=(0, 0, 0), width=0.8)
                    page.insert_text((rect.x0 + 6, rect.y1 - 8), value, fontsize=11)
        document.save(path)
        document.close()
        return path

    def test_stage_arrange_and_extract_a_pdf(self):
        pdf = self.make_pdf()
        opened = self.ok('open_document', path=str(pdf))
        self.assertEqual([page['page'] for page in opened['pages']], [1, 2])
        arranged = self.ok('arrange_pages', pages=[{'position': 2, 'turn': 0}])
        self.assertEqual([page['page'] for page in arranged['pages']], [2])
        self.ok('undo')
        self.assertEqual(len(self.session.window.organizer.page_plan()), 2)
        self.assertFalse(self.call('extract', recognition='nonsense')['ok'])
        result = self.ok('extract', pack='generic', recognition='whole', timeout_seconds=600)
        self.assertGreaterEqual(len(result['tables']), 1)
        self.assertTrue(any(table['rows'] for table in result['tables']))
        found = self.ok('find_cells', query='B-2')
        self.assertGreaterEqual(found['total'], 1)
        self.assertEqual(pdf.read_bytes()[:4], b'%PDF')
        self.assertIn(pdf.resolve(), self.session.protected())

    def pictures(self, tool_name, /, **arguments):
        result, pictures = automation_tools.call_with_images(self.session, tool_name, arguments)
        self.assertTrue(result['ok'], result)
        json.dumps(result)
        return result, pictures

    def test_pages_and_regions_show_what_extraction_reads(self):
        pdf = self.make_pdf()
        self.assertIn('Open a PDF', self.call('view_pages')['error'])
        self.ok('open_document', path=str(pdf))
        staged, pictures = self.pictures('view_pages')
        self.assertEqual(staged['pages_of'], 'the staged pages the next extraction reads')
        self.assertEqual([page['page'] for page in staged['pages']], [1, 2])
        self.assertIn('Page 2 bundle list', staged['pages'][1]['text'])
        self.assertEqual([picture.mime for picture in pictures], ['image/jpeg'] * 2)
        self.assertEqual(staged['pages'][0]['image'], {'width': pictures[0].width, 'height': pictures[0].height})
        self.assertNotIn('_pictures', self.ok('view_pages'))
        self.ok('arrange_pages', pages=[{'position': 2, 'turn': 90}])
        turned = self.ok('view_pages')
        self.assertEqual((turned['page_count'], turned['pages'][0]['turn']), (1, 90))
        self.assertGreater(turned['pages'][0]['image']['width'], turned['pages'][0]['image']['height'])
        self.assertIn('no page 2', self.call('view_pages', pages=[2])['error'])
        self.ok('undo')
        self.ok('extract', pack='generic', recognition='whole', timeout_seconds=600)
        extracted = self.ok('view_pages', pages=[2], text=False)
        self.assertTrue(extracted['pages_of'].startswith('the PDF the tables were read from'))
        self.assertNotIn('text', extracted['pages'][0])
        self.assertNotIn('next_pages', extracted)
        self.assertEqual(self.ok('view_pages', staged=True)['page_count'], 2)
        # B-2 is in the third row of boxes: x 72-192, y 148-172 points on a 612 × 792 page.
        box = {'left': 60 / 612, 'top': 145 / 792, 'right': 200 / 612, 'bottom': 175 / 792}
        region, pictures = self.pictures('view_region', page=1, box=box)
        self.assertIn('B-2', region['text_layer'])
        self.assertEqual((pictures[0].mime, region['dpi']), ('image/png', 400))
        self.assertIn('left < right', self.call('view_region', page=1, box=dict(box, right=0))['error'])
        # A text PDF has no OCR boxes; give the cell one, as a scan would have.
        window = self.session.window
        cell = self.ok('find_cells', query='B-2', whole_cell=True)['matches'][0]
        self.assertIn('no recorded spot', self.call('view_region', cell=cell['cell'], sheet=cell['sheet'])['error'])
        row, column = automation_tools._cell(cell['cell'], 1, window.extraction_bundle['sheets'][cell['sheet']])
        grid = window.extraction_bundle.setdefault('sources', {}).setdefault(
            cell['sheet'], [[None] * len(line) for line in window.extraction_bundle['sheets'][cell['sheet']][1:]])
        grid[row][column] = {'page': 1, 'bbox': [78, 150, 110, 166], 'text': 'B-2', 'confidence': 55}
        window._reload_active_sheet()
        zoomed, pictures = self.pictures('view_region', cell=cell['cell'], sheet=cell['sheet'])
        self.assertEqual((zoomed['page'], zoomed['ocr_text'], zoomed['value']), (1, 'B-2', 'B-2'))
        self.assertIn('B-2', zoomed['text_layer'])
        self.assertIn('outlined in red', pictures[0].label)
        self.assertIn('not both', self.call('view_region', cell=cell['cell'], page=1, box=box)['error'])

    def test_long_extractions_become_jobs(self):
        pdf = self.make_pdf()
        self.ok('open_document', path=str(pdf))
        self.session.call_seconds = 0  # as an MCP client's call limit, only shorter
        started = self.ok('extract', pack='generic', recognition='whole')
        job = started['job']['id']
        self.assertEqual(started['job']['state'], 'running')
        self.assertIn('wait_for_job', started['summary'])
        refused = self.call('edit_cells', cells=[{'cell': 'A2', 'value': 'x'}], reason='r')
        self.assertIn('has to wait', refused['error'])
        self.assertIn(job, self.ok('summit_status')['busy'])
        self.session.call_seconds = None
        finished = self.ok('wait_for_job', job=job, wait_seconds=600)
        self.assertEqual(finished['job']['state'], 'done')
        self.assertGreaterEqual(len(finished['tables']), 1)
        self.assertEqual(self.ok('wait_for_job', job=job)['tables'], finished['tables'])
        self.assertIn("no job 'job-9'", self.call('wait_for_job', job='job-9')['error'])
        self.assertTrue(any(entry.get('job') == job and entry['ok'] for entry in self.session.window.ai_log))

    def test_cancelled_and_overdue_jobs_stop_and_keep_the_tables(self):
        self.ok('open_document', path=str(self.make_pdf()))
        self.ok('extract', pack='generic', recognition='whole', timeout_seconds=600)
        tables = self.ok('summit_status')['tables']

        def endless(*_args, cancel=None, **_kwargs):
            deadline = time.monotonic() + 60
            while not cancel() and time.monotonic() < deadline:
                time.sleep(0.02)
            raise RuntimeError('Extraction cancelled.')

        self.session.call_seconds = 0
        with patch('pdftotable.extract_in_subprocess', endless):
            job = self.ok('extract', discard_unsaved=True)['job']['id']
            self.assertEqual(self.ok('wait_for_job', job=job, wait_seconds=0)['job']['state'], 'running')
            stopped = self.ok('cancel_job', job=job)
            self.assertEqual(stopped['job']['state'], 'cancelled')
            self.assertIn('stopped by cancel_job', self.call('wait_for_job', job=job)['error'])
            status = self.ok('summit_status')
            self.assertEqual((status['tables'], status['busy']), (tables, False))
            overdue = self.ok('extract', discard_unsaved=True)['job']['id']
            self.session.jobs[overdue].timeout = 0
            self.session.call_seconds = None
            self.assertIn('did not finish within 0 seconds', self.call('wait_for_job', job=overdue)['error'])
        self.assertEqual(self.ok('summit_status')['tables'], tables)


if __name__ == '__main__':
    unittest.main()
