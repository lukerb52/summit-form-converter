"""Guided conversion's window-free parts: the steps, the task, and view_example."""
import csv
import os
from pathlib import Path
import tempfile
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PyQt6.QtWidgets import QApplication

from automation_session import HeadlessSession
import automation_tools
import guided
from test_automation_tools import ROWS, dialog_guard


def make_pdf(path, pages=2, title='Packing list'):
    try:
        import pymupdf
    except ModuleNotFoundError:
        import fitz as pymupdf
    document = pymupdf.open()
    for number in range(pages):
        page = document.new_page(width=612, height=792)
        page.insert_text((72, 60), f'{title} page {number + 1}', fontsize=14)
        for r, row in enumerate(ROWS):
            page.insert_text((72, 100 + r * 24), '   '.join(row), fontsize=11)
    document.save(path)
    document.close()
    return path


class StepTests(unittest.TestCase):
    def test_each_tool_works_in_one_of_the_five_steps_or_leaves_the_window_alone(self):
        self.assertEqual([guided.stage_of(name) for name in ('open_document', 'arrange_pages', 'extract',
                                                             'edit_cells', 'export')],
                         [guided.IMPORT, guided.ORGANIZE, guided.SCAN, guided.EDIT, guided.EXPORT])
        for name in ('view_pages', 'view_example', 'update_plan', 'undo', 'summit_status'):
            self.assertIsNone(guided.stage_of(name), name)
        self.assertEqual(set(guided.STAGE_OF_TOOL) - set(automation_tools.TOOLS), set(), 'every name is a tool')

    def test_the_task_names_both_files_the_format_and_the_rules(self):
        task = guided.task('/docs/Turman.pdf', '/docs/Summit list.xlsx', '  one row\nper bundle ')
        self.assertIn('Convert /docs/Turman.pdf', task)
        self.assertIn('Summit list.xlsx', task)
        self.assertIn('view_example', task)
        self.assertIn('packing_list_xlsx', task, 'a workbook example asks for a workbook')
        self.assertIn('never the values', task)
        self.assertIn('The person adds: one row per bundle', task)
        self.assertIn('packing_list_pdf', guided.task('a.pdf', 'b.pdf'))
        self.assertNotIn('The person adds', guided.task('a.pdf', 'b.csv'))
        self.assertEqual(guided.shown('/x/a.pdf', '/y/b.pdf'), 'Make a.pdf look like b.pdf.')


class ProblemTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.pdf = self.root / 'scan.pdf'
        self.pdf.write_bytes(b'%PDF-1.4\n')
        self.example = self.root / 'goal.xlsx'
        self.example.write_bytes(b'PK')

    def test_two_good_files_start(self):
        self.assertEqual(guided.example_problem(self.pdf, self.example), '')

    def test_what_is_wrong_is_said(self):
        self.assertEqual(guided.example_problem('', self.example), 'Choose the PDF to convert.')
        self.assertIn('not a PDF', guided.example_problem(self.example, self.pdf))
        self.assertIn('does not exist', guided.example_problem(self.root / 'gone.pdf', self.example))
        self.assertEqual(guided.example_problem(self.pdf, ''), 'Choose an example of the result you want.')
        self.assertIn('not a PDF, an Excel workbook or a CSV', guided.example_problem(self.pdf, self.root / 'a.docx'))
        self.assertIn('is the PDF to convert', guided.example_problem(self.pdf, self.pdf))


class ViewExampleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        for guard in dialog_guard():
            guard.start()
            self.addCleanup(guard.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / 'work'
        self.root.mkdir()
        self.session = HeadlessSession(roots=[self.root], user_settings=False)
        self.addCleanup(self.session.close)

    def call(self, **arguments):
        return automation_tools.call_with_images(self.session, 'view_example', arguments)

    def test_without_an_example_it_says_so(self):
        result, _pictures = self.call()
        self.assertFalse(result['ok'])
        self.assertIn('There is no example', result['error'])

    def test_a_pdf_example_comes_as_pages_with_their_text_and_is_never_written(self):
        self.session.example = make_pdf(self.root / 'goal.pdf', pages=5, title='Goal')
        result, pictures = self.call()
        self.assertTrue(result['ok'], result)
        self.assertEqual([page['page'] for page in result['pages']], [1, 2, 3, 4])
        self.assertEqual(len(pictures), 4)
        self.assertIn('Goal page 1', result['pages'][0]['text'])
        self.assertEqual(result['next_pages'], [5])
        self.assertIn('Example goal.pdf: pages 1, 2, 3, 4 of 5', result['summary'])
        self.assertIn(self.session.example.resolve(), self.session.protected())
        later, _pictures = self.call(pages=[5])
        self.assertEqual([page['page'] for page in later['pages']], [5])
        beyond, _pictures = self.call(pages=[6])
        self.assertIn('has no page 6', beyond['error'])

    def test_a_workbook_or_csv_example_comes_as_its_tables(self):
        from openpyxl import Workbook
        book = Workbook()
        book.active.title = 'Packing list'
        for row in ROWS:
            book.active.append(row)
        book.save(self.root / 'goal.xlsx')
        self.session.example = self.root / 'goal.xlsx'
        result, pictures = self.call()
        self.assertTrue(result['ok'], result)
        self.assertEqual(pictures, [])
        self.assertEqual(result['tables'][0]['table'], 'Packing list')
        self.assertIn('Bundle | Species | BF', result['tables'][0]['text'])
        with open(self.root / 'goal.csv', 'w', newline='', encoding='utf-8') as handle:
            csv.writer(handle).writerows(ROWS)
        result, _pictures = self.call(path=str(self.root / 'goal.csv'))
        self.assertIn('B-2 | Oak | 250', result['tables'][0]['text'])

    def test_an_example_outside_the_sessions_folders_is_refused(self):
        with tempfile.TemporaryDirectory() as elsewhere:
            outside = make_pdf(Path(elsewhere) / 'goal.pdf')
            result, _pictures = self.call(path=str(outside))
        self.assertFalse(result['ok'])
        self.assertIn('outside the folders', result['error'])


if __name__ == '__main__':
    unittest.main()
