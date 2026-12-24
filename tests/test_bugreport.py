"""Report a problem or request a feature (`bugreport`).

Nothing may leave the computer on its own: these tests check that the dialog writes a
report the person can read in full first, that the two destinations are a browser and
the person's own mail client, and that a key, a token or a cell value never reaches
any of it. `prompter.automated` stands in for the person, so no window is shown and
no browser is opened.
"""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PyQt6.QtWidgets import QApplication, QWidget

import appinfo
import bugreport
import prompter

# The real functions, kept before any test patches the module attributes.
REAL_OPEN_URL = bugreport.open_url
REAL_SHOW_FOLDER = bugreport.show_folder


class ReportTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.opened = []
        self.enterContext(patch.object(bugreport, 'open_url', lambda url: self.opened.append(url) or True))
        self.enterContext(patch.object(bugreport, 'show_folder', lambda folder: True))

    def window(self, **extra):
        """A stand-in for the main window with the few attributes a report reads."""
        widget = QWidget()
        widget.resize(320, 200)
        self.addCleanup(widget.deleteLater)
        widget.bundle = {'sheets': {'Data': [['A', 'B'], ['1', '2'], ['3', '4']],
                                    'Tallies': [['A'], ['1']]},
                         'pack': {'id': 'turman-mercer', 'name': 'Turman Mercer'}}
        widget.current_pdf_path = str(Path(self.temp.name) / 'april-invoices.pdf')
        widget._open_review_count = lambda: 3
        for name, value in extra.items():
            setattr(widget, name, value)
        return widget

    def dialog(self, **extra):
        dialog = bugreport.ReportDialog(None, self.window(**extra))
        self.addCleanup(dialog.deleteLater)
        return dialog


class CollectTests(ReportTestCase):
    def test_a_report_carries_the_facts_a_developer_needs(self):
        details = bugreport.collect(self.window())
        self.assertEqual(details['Summit'], appinfo.__version__)
        self.assertEqual(details['install'], appinfo.install_kind())
        self.assertEqual(details['tables'], 2)
        self.assertEqual(details['rows'], 3, 'body rows of every table, not the headings')
        self.assertEqual(details['open checks'], 3)
        self.assertEqual(details['pack'], 'Turman Mercer')
        self.assertEqual(details['document'], 'april-invoices.pdf')
        for expected in ('system', 'machine', 'Python', 'Qt'):
            self.assertTrue(details[expected], expected)

    def test_the_document_name_is_left_out_when_it_is_not_agreed(self):
        details = bugreport.collect(self.window(), include_document=False)
        self.assertEqual(details['document'], '(not included)')
        self.assertNotIn('april-invoices', json.dumps(details))
        self.assertEqual(details['tables'], 2, 'the shape of the document still helps')

    def test_no_document_no_trouble(self):
        details = bugreport.collect(None)
        self.assertEqual(details['Summit'], appinfo.__version__)
        self.assertNotIn('tables', details)

    def test_what_a_report_never_holds(self):
        # Keys and sign-ins live in llm_providers; nothing here may reach them.
        text = bugreport.report_text('C2 is wrong', bugreport.collect(self.window()))
        for secret in ('sk-ant-', 'api_key', 'access_token', 'password', 'Authorization'):
            self.assertNotIn(secret, text)
        self.assertNotIn('1', text.split('## Summit')[0].replace('C2 is wrong', ''),
                         'no cell value from the document')


class TextTests(ReportTestCase):
    def test_what_the_person_wrote_comes_first(self):
        text = bugreport.report_text('The total on page 2 is 10 too high.',
                                     {'Summit': '1.0.1', 'install': 'frozen'})
        self.assertTrue(text.startswith('## What happened'))
        self.assertIn('The total on page 2 is 10 too high.', text)
        self.assertIn('- Summit: 1.0.1', text)
        self.assertLess(text.index('page 2'), text.index('## Summit'), 'their words first')

    def test_a_feature_request_asks_differently(self):
        text = bugreport.report_text('Let me export to Numbers.', {}, kind='feature')
        self.assertTrue(text.startswith('## What I would like'))

    def test_the_screenshot_is_named_so_it_can_be_attached(self):
        text = bugreport.report_text('x', {}, screenshot='summit-window.png')
        self.assertIn('summit-window.png', text)
        self.assertNotIn('summit-window.png', bugreport.report_text('x', {}))

    def test_the_subject_is_the_first_sentence(self):
        self.assertEqual(bugreport.summary_line('C2 reads 101. It should read 100.'), 'C2 reads 101')
        self.assertEqual(bugreport.summary_line('  '), 'Summit: a problem')
        self.assertEqual(bugreport.summary_line('', 'feature'), 'Summit: a feature request')
        long = bugreport.summary_line('word ' * 40)
        self.assertLessEqual(len(long), 74)
        self.assertTrue(long.endswith('…'))


class DestinationTests(ReportTestCase):
    def test_a_github_issue_arrives_written(self):
        url = bugreport.issue_url('C2 reads 101', '## What happened\n\nC2 reads 101.\n')
        self.assertTrue(url.startswith(bugreport.ISSUES_URL + '?'))
        query = parse_qs(urlsplit(url).query)
        self.assertEqual(query['title'], ['C2 reads 101'])
        self.assertIn('C2 reads 101.', query['body'][0])
        self.assertEqual(query['labels'], ['bug'])
        self.assertEqual(parse_qs(urlsplit(bugreport.issue_url('t', 'b', 'feature')).query)['labels'],
                         ['enhancement'])

    def test_an_issue_body_is_capped(self):
        url = bugreport.issue_url('t', 'x' * (bugreport.ISSUE_LIMIT + 500))
        self.assertEqual(len(parse_qs(urlsplit(url).query)['body'][0]), bugreport.ISSUE_LIMIT)

    def test_the_mail_opens_the_persons_own_client(self):
        url = bugreport.mail_url('C2 reads 101', 'the report')
        self.assertTrue(url.startswith(f'mailto:{bugreport.SUPPORT_EMAIL}?'))
        query = parse_qs(urlsplit(url).query)
        self.assertEqual(query['subject'], ['C2 reads 101'])
        self.assertEqual(query['body'], ['the report'])

    def test_a_long_mail_body_is_cut_where_a_mail_client_can_take_it(self):
        url = bugreport.mail_url('t', 'x' * (bugreport.MAILTO_LIMIT + 2000))
        body = parse_qs(urlsplit(url).query)['body'][0]
        self.assertLessEqual(len(body), bugreport.MAILTO_LIMIT + 60)
        self.assertIn('saved report file', body)

    def test_nothing_opens_under_automation(self):
        # A headless run (the CLI, MCP, a test) has no browser and no mail client, and
        # must never try: both openers answer False instead.
        with prompter.automated({}):
            self.assertIs(REAL_OPEN_URL(bugreport.ISSUES_URL), False)
            self.assertIs(REAL_SHOW_FOLDER(tempfile.gettempdir()), False)


class DialogTests(ReportTestCase):
    def test_the_dialog_shows_everything_before_anything_is_sent(self):
        dialog = self.dialog()
        dialog.description.setPlainText('The Bundle # column is empty on page 3.')
        shown = dialog.preview.toPlainText()
        self.assertIn('The Bundle # column is empty on page 3.', shown)
        self.assertIn(f'- Summit: {appinfo.__version__}', shown)
        self.assertEqual(shown, dialog.text(), 'what is shown is what is sent')
        self.assertEqual(self.opened, [], 'nothing left the computer')

    def test_a_report_with_nothing_written_cannot_be_sent(self):
        dialog = self.dialog()
        self.assertFalse(dialog.github_button.isEnabled())
        self.assertFalse(dialog.email_button.isEnabled())
        self.assertIn('Write a line or two', dialog.note.text())
        dialog.description.setPlainText('It crashed.')
        self.assertTrue(dialog.github_button.isEnabled())
        self.assertTrue(dialog.email_button.isEnabled())

    def test_github_opens_an_issue_and_saves_the_picture(self):
        dialog = self.dialog()
        dialog.description.setPlainText('C2 reads 101 but the page says 100.')
        with prompter.automated({'report_problem': 'ok'}):
            self.assertEqual(dialog.to_github(), 'github')
        self.assertEqual(len(self.opened), 1)
        self.assertTrue(self.opened[0].startswith(bugreport.ISSUES_URL))
        folder = Path(dialog.folder)
        self.assertTrue((folder / 'summit-report.md').is_file())
        self.assertTrue((folder / 'summit-window.png').is_file(), 'a picture to attach')
        self.assertIn('C2 reads 101', (folder / 'summit-report.md').read_text(encoding='utf-8'))

    def test_the_picture_is_left_out_when_it_is_not_wanted(self):
        dialog = self.dialog()
        dialog.description.setPlainText('A feature, please.')
        dialog.screenshot_box.setChecked(False)
        with prompter.automated({'report_problem': 'ok'}):
            dialog.to_email()
        self.assertTrue(self.opened[0].startswith('mailto:'))
        self.assertFalse((Path(dialog.folder) / 'summit-window.png').exists())

    def test_copy_puts_the_report_on_the_clipboard(self):
        dialog = self.dialog()
        dialog.description.setPlainText('Please add a dark mode for the PDF pane.')
        dialog.kind_box.setCurrentIndex(1)
        self.assertEqual(dialog.to_clipboard(), 'clipboard')
        self.assertEqual(QApplication.clipboard().text(), dialog.text())
        self.assertIn('## What I would like', QApplication.clipboard().text())
        self.assertEqual(self.opened, [], 'copying sends nothing')

    def test_the_dialog_is_never_shown_under_automation(self):
        with prompter.automated({}) as automation:
            dialog = bugreport.report(self.window())
        self.assertIsNone(dialog.sent_to)
        self.assertIn('report_problem', [question['key'] for question in automation.questions])


class ReportButtonTests(unittest.TestCase):
    """The same reporter as a blue button in the top row of the window."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        from PyQt6.QtCore import QSettings
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        from gui import MainWindow
        settings = QSettings(str(Path(cls.temp.name) / 'settings.ini'), QSettings.Format.IniFormat)
        cls.window = MainWindow(settings=settings)
        cls.addClassCleanup(cls.window.deleteLater)

    def test_the_button_sits_at_the_right_end_of_the_menu_bar(self):
        from PyQt6.QtCore import Qt
        bar = self.window.menuBar()
        self.assertIs(bar.cornerWidget(Qt.Corner.TopRightCorner), self.window.report_button)
        self.assertIn('Report a problem', self.window.report_button.text())

    def test_the_button_is_blue_in_both_themes(self):
        for dark in (True, False):
            with self.subTest(dark=dark):
                self.window.set_theme(dark)
                rule = [line for line in self.window.styleSheet().splitlines()
                        if line.startswith('QPushButton#reportButton {')]
                self.assertTrue(rule, 'the report button is styled')
                self.assertIn('#0284c7', rule[0], 'Summit blue')

    def test_the_button_opens_the_same_reporter_as_the_help_menu(self):
        with prompter.automated({}) as automation:
            self.window.report_button.click()
        self.assertIn('report_problem', [question['key'] for question in automation.questions])


if __name__ == '__main__':
    unittest.main()
