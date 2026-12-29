"""The Assistant panel: a model working in the window a person is using (phase 3 of
AI_AUTOMATION_PLAN.md).

No model is ever called: ``llmfakes.ScriptedProvider`` answers from a script and is
handed to the panel as its ``provider_factory``, so the real thread, bridge, card and
undo code runs. Every test drives a real ``MainWindow`` offscreen with a settings file
of its own, and Qt's dialogs are replaced by a function that fails the test, so a panel
that opens a dialog nobody asked for is a failure.
"""
import csv
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PyQt6.QtCore import QCoreApplication, QEvent, QEventLoop, QSettings, Qt
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import QApplication, QLabel, QMessageBox, QPushButton

from automation_session import GuiSession, SessionError
import llm_agent
import llm_panel
import llm_providers as llm
import prompter
from gui import MainWindow
from llm_panel import (AiSettingsDialog, ProposalCard, consented, make_limits, save_setting,
                      setting)
from llmfakes import ScriptedProvider, call
from test_automation_tools import ROWS, dialog_guard


def tool_text(request):
    """The tool results of one request to the model, as text."""
    return [json.dumps(message['results'], ensure_ascii=False, default=str)
            for message in request['messages'] if message['role'] == 'tool']


def labels(widget):
    """Every line of text a card shows."""
    return [label.text() for label in widget.findChildren(QLabel)]


def button(widget, text):
    """The button of ``widget`` whose text is ``text``."""
    return next((item for item in widget.findChildren(QPushButton) if item.text() == text), None)


class StreamingProvider(ScriptedProvider):
    """Answers from the same script, but sends a reply's text in small pieces."""

    def _complete(self, system, messages, tools, max_tokens, on_text, cancel):
        reply = super()._complete(system, messages, tools, max_tokens, lambda _piece: None, cancel)
        for start in range(0, len(reply.text), 8):
            on_text(reply.text[start:start + 8])
        return reply


class PanelTestCase(unittest.TestCase):
    """One window and one panel for the class; each test loads the table afresh."""

    mode = 'autopilot'

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.root = Path(cls.temp.name)
        cls.settings = QSettings(str(cls.root / 's.ini'), QSettings.Format.IniFormat)
        cls.window = MainWindow(settings=cls.settings)
        cls.addClassCleanup(cls.close_window)

    @classmethod
    def close_window(cls):
        """Close the window, which stops a run still holding it."""
        panel = cls.window.assistant_panel
        if panel is not None and panel.running():
            panel.stop()
            panel.wait(30)
        cls.window.unsaved_changes = False
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Discard):
            cls.window.close()
        cls.window.deleteLater()
        cls.app.processEvents()

    def setUp(self):
        for guard in dialog_guard():
            guard.start()
            self.addCleanup(guard.stop)
        # What a model can do is never remembered in the person's own file.
        models = patch.dict(os.environ, {'SUMMIT_AI_MODELS_FILE': str(self.root / 'models.json')})
        models.start()
        self.addCleanup(models.stop)
        self.out = self.root / f'out-{self._testMethodName}'
        self.csv_path = self.write_csv()
        self.window.unsaved_changes = False  # opening never asks: the guard would fail the test
        self.assertTrue(self.window.load_csv(str(self.csv_path)))
        self.window.ai_proposals.clear()
        self.window.ai_log.clear()
        self.window.undo_stack.clear()
        self.window.redo_stack.clear()
        for name, value in (('provider', 'openai'), ('model', 'scripted'), ('mode', self.mode),
                            ('pdf_view', 'text'), ('output_folder', str(self.out)), ('consented', '')):
            save_setting(self.settings, name, value)
        self.panel = self.window.show_assistant()
        self.panel.clear()
        self.panel.session = None  # each test gets its own session, with its own output folder
        self.panel.mode_box.setCurrentIndex(self.panel.mode_box.findData(self.mode))
        self.panel.refresh_chip()
        self.addCleanup(self.stop_run)

    def stop_run(self):
        if self.panel.running():
            self.panel.stop()
            self.panel.wait(30)

    # -- the pieces of a test -----------------------------------------------------

    def write_csv(self, name='bundles.csv', rows=ROWS):
        path = self.root / name
        with open(path, 'w', newline='', encoding='utf-8') as handle:
            csv.writer(handle).writerows(rows)
        return path

    def scripted(self, script, kind=ScriptedProvider, **options):
        """A scripted provider the panel will use for its next run."""
        provider = kind(script, **options)
        self.panel.provider_factory = lambda settings, key=None: provider
        return provider

    def pump_until(self, done, seconds=10):
        """Run Qt's event loop until ``done()``, as the panel does while it waits."""
        deadline = time.monotonic() + seconds
        while not done() and time.monotonic() < deadline:
            QCoreApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 20)
            time.sleep(0.005)
        return bool(done())

    def cards(self):
        """(kind, title, body) of every card in the transcript."""
        return [(card.property('cardKind'), card.title.text() if card.title is not None else '',
                 card.text) for card in self.panel.cards]

    def kinds(self):
        return [kind for kind, _title, _body in self.cards()]

    def titles(self):
        return [title for _kind, title, _body in self.cards()]

    def card_of(self, kind):
        return next(card for card in self.panel.cards if card.property('cardKind') == kind)

    @property
    def bundle(self):
        return self.window.extraction_bundle

    def settle(self, seconds=10):
        """Let the run's queued events reach the GUI thread, as the real loop does.

        ``wait`` returns as soon as the thread has ended, but its ``event`` and ``done``
        signals are queued, so the cards are built a moment later."""
        self.assertTrue(self.pump_until(lambda: self.panel.thread is None, seconds),
                        'the run never reported that it finished')

    def ask(self, task, seconds=60):
        self.assertTrue(self.panel.ask(task))
        self.assertTrue(self.panel.wait(seconds), 'the run did not end')
        self.settle()


class AutopilotTests(PanelTestCase):
    """Autopilot: the model reads, edits and answers, and the run is one undo step."""

    mode = 'autopilot'

    def test_a_run_adds_cards_for_the_message_the_tools_the_answer_and_the_summary(self):
        provider = self.scripted([
            call('read_sheet'),
            call('edit_cells', cells=[{'cell': 'C2', 'value': '101'}], reason='page 1 reads 101',
                 evidence='page_image'),
            'Set C2 to 101; it is marked for you to check.',
        ])
        self.ask('Fix the board feet in C2.')

        self.assertEqual(self.kinds(), ['user', 'tool', 'tool', 'assistant', 'summary'])
        self.assertEqual(self.titles(), ['You', 'read_sheet', 'edit_cells', 'Assistant', 'Run summary'])
        self.assertEqual(self.cards()[0][2], 'Fix the board feet in C2.')
        self.assertEqual(self.cards()[3][2], 'Set C2 to 101; it is marked for you to check.')
        self.assertNotIn('Set C2 to 101', self.cards()[4][2], 'the answer is not shown twice')
        self.assertIn('1 cell(s) are marked ✓', self.cards()[4][2])
        self.assertIn('1 change(s)', self.cards()[4][2])
        # Each tool's result went back to the model before it was asked again.
        self.assertEqual(len(provider.requests), 3)
        self.assertIn('B-1', tool_text(provider.requests[1])[0])
        self.assertIn('Task: Fix the board feet in C2.', json.dumps(provider.requests[0]['messages'][0]))
        self.assertIn('Mode: Autopilot', json.dumps(provider.requests[0]['messages'][0]))
        self.assertIn('done: answered', self.panel.status.text())
        self.assertIn('3 step(s)', self.panel.status.text())
        self.assertFalse(self.panel.stop_button.isEnabled(), 'the run is over')

    def test_the_cell_changed_and_carries_a_mark_naming_the_model(self):
        self.scripted([call('edit_cells', cells=[{'cell': 'C2', 'value': '101'}], reason='page 1 reads 101',
                            evidence='page_image'), 'Done.'])
        self.ask('Fix C2.')

        self.assertEqual(self.bundle['sheets']['Data'][1], ['B-1', 'Ash', '101'])
        self.assertTrue(self.bundle['sheet_rechecks']['Data'][0][2])
        written = self.bundle['sheet_provenance']['Data'][0][2]
        self.assertEqual((written['by'], written['model'], written['provider']),
                         ('assistant', 'scripted-model', 'openai'))
        self.assertEqual((written['tool'], written['previous'], written['reason']),
                         ('edit_cells', '100', 'page 1 reads 101'))
        self.assertEqual(written['evidence'], 'page_image')

    def test_the_whole_run_is_one_undo_step_that_undo_run_puts_back(self):
        self.scripted([call('edit_cells', cells=[{'cell': 'C2', 'value': '101'}], reason='one'),
                       call('edit_cells', cells=[{'cell': 'B2', 'value': 'White Ash'}], reason='two'),
                       'Two changes.'])
        self.ask('Fix the first bundle.')

        self.assertEqual(len(self.window.undo_stack), 1, 'the whole run is one undo step')
        self.assertEqual(self.bundle['sheets']['Data'][1], ['B-1', 'White Ash', '101'])
        undo = button(self.card_of('summary'), 'Undo run')
        self.assertIsNotNone(undo, 'the summary offers Undo run')

        undo.click()
        self.assertEqual(self.window.rows, ROWS, 'the document is back')
        self.assertIsNone(self.window.extraction_bundle)
        self.assertEqual(undo.text(), 'Run undone')
        self.assertFalse(undo.isEnabled())

    def test_a_run_that_changed_nothing_offers_no_undo(self):
        self.scripted([call('read_sheet'), 'Nothing to change.'])
        self.ask('Look at the table.')
        self.assertEqual(self.window.undo_stack, [])
        self.assertIsNone(button(self.card_of('summary'), 'Undo run'))


class ProposeTests(PanelTestCase):
    """Ask before changes: an edit arrives as a card and changes nothing until Apply."""

    mode = 'propose'

    def propose_an_edit(self):
        """A run whose one edit becomes a proposal; returns its card."""
        provider = self.scripted([call('edit_cells', cells=[{'cell': 'C2', 'value': '101'}],
                                       reason='page 1 reads 101'), 'Proposed p1 for you to apply.'])
        self.ask('Fix C2.')
        card = self.card_of('proposal')
        self.assertIsInstance(card, ProposalCard)
        return card, provider

    def test_an_edit_becomes_a_proposal_card_and_changes_nothing(self):
        card, provider = self.propose_an_edit()
        self.assertEqual(self.kinds(), ['user', 'tool', 'proposal', 'assistant', 'summary'])
        self.assertEqual(self.titles()[1:3], ['edit_cells · proposed', 'Proposal p1 · edit_cells'])
        self.assertIn('C2: 100 → 101', labels(card))
        self.assertIn('Reason: page 1 reads 101', labels(card))
        self.assertIn('1 proposal(s) above, waiting for you.', self.cards()[4][2])

        self.assertEqual(self.window.rows, ROWS, 'the document is unchanged')
        self.assertIsNone(self.window.extraction_bundle)
        self.assertEqual(self.window.undo_stack, [])
        self.assertIn('Proposed as p1, not applied', tool_text(provider.requests[1])[0])
        self.assertIn('Mode: Ask before changes', json.dumps(provider.requests[0]['messages'][0]))

    def test_apply_applies_the_change_as_its_own_undo_step(self):
        card, _ = self.propose_an_edit()
        card.apply_button.click()

        self.assertEqual(card.outcome.text(), 'Applied.')
        self.assertFalse(card.apply_button.isEnabled())
        self.assertFalse(card.reject_button.isEnabled())
        self.assertEqual(self.bundle['sheets']['Data'][1], ['B-1', 'Ash', '101'])
        self.assertTrue(self.bundle['sheet_rechecks']['Data'][0][2])
        self.assertEqual(self.bundle['sheet_provenance']['Data'][0][2]['model'], 'scripted-model')
        self.assertEqual(len(self.window.undo_stack), 1)
        self.assertEqual(llm_agent.pending_proposals(self.window), [])

    def test_reject_settles_the_card_and_leaves_the_document_alone(self):
        card, _ = self.propose_an_edit()
        card.reject_button.click()

        self.assertEqual(card.outcome.text(), 'Rejected.')
        self.assertFalse(card.apply_button.isEnabled())
        self.assertEqual(self.window.rows, ROWS)
        self.assertEqual(self.window.undo_stack, [])
        self.assertEqual(self.window.ai_proposals[0]['status'], 'rejected')
        self.assertEqual(llm_agent.pending_proposals(self.window), [])

    def test_a_proposal_saved_with_the_project_shows_as_a_card(self):
        self.window.ai_proposals.append({
            'id': 'p9', 'tool': 'edit_cells', 'status': 'pending', 'reason': 'read again yesterday',
            'arguments': {'cells': [{'cell': 'C2', 'value': '101'}], 'reason': 'read again yesterday'},
            'by': {'by': 'assistant', 'model': 'scripted-model', 'provider': 'openai'},
            'summary': 'Write 1 cell of Data.',
            'preview': {'written': [{'cell': 'C2', 'value': '101', 'previous': '100'}]}})
        self.panel.show_pending_proposals()

        card = self.card_of('proposal')
        self.assertEqual(card.title.text(), 'Proposal p9 · edit_cells')
        self.assertIn('C2: 100 → 101', labels(card))
        card.apply_button.click()
        self.assertEqual(card.outcome.text(), 'Applied.')
        self.assertEqual(self.bundle['sheets']['Data'][1][2], '101')


class StreamingTests(PanelTestCase):
    """Streaming into one card, steering a run that is going, and Stop."""

    mode = 'autopilot'

    def test_the_models_words_stream_into_one_assistant_card(self):
        answer = 'I read the table and nothing needs changing today.'
        self.scripted([call('read_sheet'), answer], kind=StreamingProvider)
        self.ask('Look at the table.')

        assistant = [body for kind, _title, body in self.cards() if kind == 'assistant']
        self.assertEqual(assistant, [answer], 'every piece went into one card')
        self.assertNotIn(answer, self.cards()[-1][2], 'the summary does not repeat the answer')

    def test_a_message_sent_while_the_run_is_going_reaches_the_model(self):
        started, go = threading.Event(), threading.Event()

        def wait_for_the_person(_request):
            started.set()
            go.wait(10)
            return call('read_sheet')

        provider = self.scripted([wait_for_the_person, 'I checked C4 too.'])
        self.assertTrue(self.panel.ask('Check the first bundle.'))
        self.assertTrue(self.pump_until(started.is_set), 'the run never reached the model')
        self.assertTrue(self.panel.running())

        self.panel.composer.setPlainText('Also check C4.')
        self.panel.send()
        self.assertEqual(self.panel.composer.toPlainText(), '')
        self.assertIn('You, while it works', self.titles())
        go.set()
        self.assertTrue(self.panel.wait(60))
        self.settle()

        self.assertEqual(len(provider.requests), 2)
        self.assertIn('Message from the person: Also check C4.',
                      json.dumps(provider.requests[1]['messages'], ensure_ascii=False))
        self.assertEqual(self.titles()[-1], 'Run summary')
        self.assertEqual(self.cards()[-2][2], 'I checked C4 too.')

    def test_stop_ends_a_long_run(self):
        def wait_until_stopped(_request):
            deadline = time.monotonic() + 10
            while not self.panel.agent._stop.is_set() and time.monotonic() < deadline:
                time.sleep(0.01)
            return call('read_sheet')

        provider = self.scripted([wait_until_stopped] * 3)
        self.assertTrue(self.panel.ask('Keep reading the table.'))
        self.assertTrue(self.pump_until(lambda: bool(provider.requests)))

        self.panel.stop()
        self.assertTrue(self.panel.wait(30), 'Stop did not end the run')
        self.settle()
        self.assertEqual(len(provider.requests), 1, 'the model was not asked again')
        self.assertIn('stopped', self.panel.status.text())
        self.assertIn('Stopped: stopped.', [body for _kind, _title, body in self.cards()])
        self.assertFalse(self.panel.stop_button.isEnabled())


class TerminalLookTests(PanelTestCase):
    """The transcript as a terminal agent shows it: a line per call that spins while it
    runs, a working line with the time and tokens, and motion that cleans up after itself."""

    def tearDown(self):
        self.panel._working(False)
        self.panel.clear()
        super().tearDown()

    def test_a_tool_line_spins_while_its_call_runs_then_says_what_it_did(self):
        panel = self.panel
        panel._working(True)
        self.assertFalse(panel.activity.isHidden(), 'the working line is up')
        panel._on_event({'type': 'assistant', 'step': 1, 'text': '', 'usage': {'input': 1200, 'output': 30},
                         'tool_calls': [{'name': 'read_sheet', 'arguments': {'sheet': 'Data'}}]})
        card = panel.cards[-1]
        self.assertIsInstance(card, llm_panel.ToolCard)
        self.assertEqual((card.running, card.glyph.shape), (True, 'spin'))
        self.assertEqual(card.detail.text(), 'sheet: Data')
        self.assertEqual(panel.activity.verb.text(), 'Running read_sheet…')
        self.assertIn('1.2k tokens', panel.activity.meta.text())
        self.assertIn('Esc to stop', panel.activity.meta.text())

        panel._on_event({'type': 'tool', 'step': 1, 'name': 'read_sheet', 'ok': True, 'summary': '3 rows.'})
        self.assertIs(panel.cards[-1], card, 'the same line, not a new one')
        self.assertEqual((card.running, card.glyph.shape, card.text), (False, 'check', '3 rows.'))
        self.assertEqual(panel.activity.verb.text(), 'Thinking…')

        panel._on_event({'type': 'assistant', 'step': 2, 'text': '', 'usage': {},
                         'tool_calls': [{'name': 'export', 'arguments': {}}, {'name': 'save_project'}]})
        panel._on_event({'type': 'tool', 'step': 2, 'name': 'export', 'ok': False, 'summary': 'No.'})
        failed, never = panel.cards[-2:]
        self.assertEqual((failed.kind, failed.title.text(), failed.glyph.shape), ('error', 'export · failed', 'cross'))
        panel._working(False)
        self.assertTrue(panel.activity.isHidden())
        self.assertEqual((never.title.text(), never.glyph.shape), ('save_project · not run', 'ring'))

    def test_the_models_plan_shows_as_a_checklist(self):
        # It crashed the app once: the panel's ``window`` attribute hid QWidget.window().
        from types import SimpleNamespace
        held = self.panel.session
        self.addCleanup(setattr, self.panel, 'session', held)
        self.panel.session = SimpleNamespace(plan=[{'step': 'Read the <table>', 'status': 'done'},
                                                   {'step': 'Fix B9', 'status': 'doing'},
                                                   {'step': 'Export', 'status': 'todo'}])
        self.panel._on_event({'type': 'mode', 'mode': 'autopilot'})
        self.assertFalse(self.panel.plan_box.isHidden())
        text = self.panel.plan_label.text()
        self.assertIn('1/3', text)
        self.assertIn('<s>Read the &lt;table&gt;</s>', text, 'done is struck through, and escaped')
        self.assertIn('Fix B9', text)

    def test_esc_stops_a_run(self):
        from PyQt6.QtGui import QShortcut
        shortcut = next(item for item in self.panel.findChildren(QShortcut)
                        if item.key().toString() == 'Esc')
        with patch.object(self.panel, 'running', lambda: True), patch.object(self.panel, 'stop') as stop:
            shortcut.activated.emit()
        stop.assert_called_once()

    def test_token_counts_read_as_a_terminal_writes_them(self):
        self.assertEqual([llm_panel.count(n) for n in (812, 3400, 1000, 701_548, 1_000_000, 1_250_000)],
                         ['812', '3.4k', '1k', '701.5k', '1M', '1.2M'])

    def test_a_fade_takes_its_effect_off_when_it_is_done(self):
        import chat_motion
        card = self.panel.note('Hello.')
        if chat_motion.enabled():
            self.assertIsNotNone(card.graphicsEffect(), 'the line fades in')
        self.assertTrue(self.pump_until(lambda: card.graphicsEffect() is None, 5))
        with patch.dict(os.environ, {'SUMMIT_REDUCE_MOTION': '1'}):
            self.assertIsNone(chat_motion.fade_in(card))
            self.assertIsNone(card.graphicsEffect(), 'reduced motion: nothing moves')


class GuidedTests(PanelTestCase):
    """Guided conversion: the window follows the assistant through the steps, and it
    stops before leaving each one until the person presses Continue."""

    def files(self):
        from test_guided import make_pdf
        source = make_pdf(self.root / f'scan-{self._testMethodName}.pdf')
        example = self.write_csv('goal.csv')
        return source, example

    def test_it_follows_the_steps_and_waits_for_continue(self):
        source, example = self.files()
        provider = self.scripted([call('open_document', path=str(source), discard_unsaved=True),
                                  call('list_packs'), 'Converted.'])
        self.assertTrue(self.panel.start_guided(source, example, 'one row per bundle', pause=True))
        self.assertEqual(self.cards()[0][2], f'Make {source.name} look like goal.csv.')
        self.assertTrue(self.pump_until(lambda: self.panel._checkpoint is not None), 'it never stopped to wait')
        self.assertIn('Guided conversion', json.dumps(provider.requests[0]['messages'], default=str))

        navigation = self.window.navigation
        self.assertEqual(navigation.currentRow(), self.window.IMPORT_STEP, 'still showing the step it finished')
        self.assertEqual(self.panel.guide_bar.pills[0].state, 'doing')
        self.assertEqual(self.panel._checkpoint.title.text(), 'Next: Scan options')
        self.assertEqual(len(provider.requests), 2, 'the list_packs call waits')
        self.assertTrue(self.panel.running())

        self.panel.guide_continue()
        self.assertTrue(self.panel.wait(60))
        self.settle()
        self.assertEqual(navigation.currentRow(), self.window.SCAN_STEP, 'the window followed')
        self.assertEqual([pill.state for pill in self.panel.guide_bar.pills],
                         ['done', 'skipped', 'done', 'todo', 'todo'])
        checkpoint = self.card_of('checkpoint')
        self.assertEqual(checkpoint.outcome.text(), 'Continued.')
        self.assertIn('Converted.', [body for _kind, _title, body in self.cards()])
        self.assertIn(Path(example).resolve(), self.panel.session.protected(), 'the example is never written')

    def test_without_pauses_it_runs_through_and_stop_ends_a_wait(self):
        source, example = self.files()
        self.scripted([call('open_document', path=str(source), discard_unsaved=True), call('list_packs'),
                       'Converted.'])
        self.assertTrue(self.panel.start_guided(source, example, pause=False))
        self.assertTrue(self.panel.wait(60))
        self.settle()
        self.assertNotIn('checkpoint', self.kinds())
        self.assertEqual(self.window.navigation.currentRow(), self.window.SCAN_STEP)

        self.scripted([call('open_document', path=str(source), discard_unsaved=True), call('list_packs'),
                       'Never.'])
        self.assertTrue(self.panel.start_guided(source, example, pause=True))
        self.assertTrue(self.pump_until(lambda: self.panel._checkpoint is not None))
        checkpoint = self.panel._checkpoint
        self.panel.stop()
        self.assertTrue(self.panel.wait(30), 'Stop did not end the wait')
        self.settle()
        self.assertEqual(checkpoint.outcome.text(), 'Stopped.')
        self.assertEqual(self.window.navigation.currentRow(), self.window.IMPORT_STEP)

    def test_a_bad_pair_of_files_does_not_start(self):
        source, _example = self.files()
        self.assertFalse(self.panel.start_guided(source, source))
        self.assertIn('is the PDF to convert', self.cards()[-1][2])
        self.assertIsNone(self.panel.guide)
        self.assertTrue(self.panel.guide_bar.isHidden())

    def test_the_dialog_starts_only_with_two_usable_files(self):
        source, example = self.files()
        dialog = llm_panel.GuidedDialog(self.panel, source=str(source), cloud='Anthropic (Claude)')
        self.addCleanup(dialog.deleteLater)
        self.assertFalse(dialog.start_button.isEnabled())
        dialog.example_edit.setText(str(source))
        self.assertIn('is the PDF to convert', dialog.problem.text())
        dialog.example_edit.setText(str(example))
        dialog.notes.setPlainText('Totals at the bottom.')
        self.assertTrue(dialog.start_button.isEnabled())
        self.assertEqual(dialog.values(), (str(source), str(example), 'Totals at the bottom.', True))
        self.assertIn('go to Anthropic (Claude) too', ' '.join(labels(dialog)))


class GateTests(PanelTestCase):
    """The permission gate through the panel: what it asks, and what a No does."""

    mode = 'propose'

    def asking(self, answer):
        """Patch the prompt with one that records what the panel asked and answers it."""
        asked = []

        def question(_parent, title, text, *_rest, key=None):
            asked.append((key, title, text))
            return answer

        patched = patch.object(prompter, 'question', question)
        patched.start()
        self.addCleanup(patched.stop)
        return asked

    def test_writing_a_file_asks_when_proposing_and_a_no_reaches_the_model(self):
        asked = self.asking(prompter.Button.No)
        provider = self.scripted([call('export', format='json', path='fine.json'), 'I did not write it.'])
        self.ask('Export the table.')

        self.assertEqual([(key, title) for key, title, _text in asked],
                         [('ai_approve_write', 'Write a file?')])
        self.assertIn('fine.json', asked[0][2])
        self.assertIn('needs the person', tool_text(provider.requests[1])[0])
        self.assertEqual(self.titles()[1], 'export · failed')
        self.assertFalse((self.out / 'fine.json').exists(), 'nothing was written')

    def test_a_yes_lets_the_file_be_written(self):
        asked = self.asking(prompter.Button.Yes)
        self.scripted([call('export', format='json', path='fine.json'), 'Written.'])
        self.ask('Export the table.')

        self.assertEqual([title for _key, title, _text in asked], ['Write a file?'])
        self.assertTrue((self.out / 'fine.json').is_file())
        self.assertIn('Wrote', self.cards()[-1][2])

    def test_a_written_file_shows_as_a_card_that_opens_it(self):
        self.asking(prompter.Button.Yes)
        self.scripted([call('export', format='json', path='fine.json'), 'Written.'])
        self.ask('Export the table.')

        card = self.card_of('file')
        self.assertIsInstance(card, llm_panel.FileCard)
        self.assertEqual(card.title.text(), 'Exported · fine.json')
        self.assertEqual(card.path, self.out / 'fine.json')
        self.assertIn(str(self.out), labels(card))
        for text in ('Open', 'Show in folder', 'Copy path'):
            self.assertIsNotNone(button(card, text), text)
        with patch.object(llm_panel.filetools, 'open_file') as opened:
            button(card, 'Open').click()
        opened.assert_called_once_with(str(self.out / 'fine.json'))
        with patch.object(llm_panel.QDesktopServices, 'openUrl', return_value=True) as shown:
            button(card, 'Show in folder').click()
        self.assertEqual(shown.call_args[0][0].toLocalFile(), str(self.out))
        button(card, 'Copy path').click()
        self.assertEqual(QApplication.clipboard().text(), str(self.out / 'fine.json'))

        (self.out / 'fine.json').unlink()
        with patch.object(llm_panel.filetools, 'open_file') as opened:
            self.assertFalse(card.open())
        opened.assert_not_called()
        self.assertIn('not there any more', card.outcome.text())
        with prompter.automated({}), patch.object(llm_panel.filetools, 'open_file') as opened:
            self.assertFalse(card.open(), 'automation never opens a file on the desktop')
        opened.assert_not_called()

    def test_replacing_an_existing_file_asks_and_a_no_keeps_it(self):
        self.panel.mode_box.setCurrentIndex(self.panel.mode_box.findData('autopilot'))
        self.out.mkdir(parents=True)
        (self.out / 'report.json').write_text('keep', 'utf-8')
        asked = self.asking(prompter.Button.No)
        provider = self.scripted([call('export', format='json', path='report.json', overwrite=True),
                                  'Written beside it.'])
        self.ask('Export the table over report.json.')

        self.assertEqual([(key, title) for key, title, _text in asked],
                         [('ai_approve_overwrite', 'Replace the file?')])
        self.assertEqual((self.out / 'report.json').read_text('utf-8'), 'keep')
        self.assertTrue((self.out / 'report (2).json').is_file())
        self.assertIn('already exists in the output folder', tool_text(provider.requests[1])[0])


class ConsentTests(PanelTestCase):
    """Nothing leaves this computer until the person agrees, once per provider."""

    mode = 'autopilot'

    def cloud(self, script):
        provider = self.scripted(script)
        provider.base_url = 'https://api.openai.com/v1'
        self.assertEqual(provider.where, 'cloud')
        return provider

    def answering(self, answer):
        answers = []

        def question(_parent, title, text, *_rest, key=None):
            answers.append((key, title))
            return answer

        patched = patch.object(prompter, 'question', question)
        patched.start()
        self.addCleanup(patched.stop)
        return answers

    def test_a_cloud_model_sends_nothing_until_the_person_agrees(self):
        asked = self.answering(prompter.Button.No)
        provider = self.cloud(['Done.'])

        self.assertFalse(self.panel.ask('Check the flagged cells.'))
        self.assertFalse(self.panel.running(), 'no run started')
        self.assertEqual(provider.requests, [], 'nothing was sent')
        self.assertEqual([key for key, _title in asked], ['ai_cloud_consent'])
        self.assertEqual(self.kinds(), ['note'], 'a note explains, and no message was posted')
        self.assertIn('Nothing was sent', self.cards()[0][2])
        self.assertEqual(consented(self.settings), [])

    def test_agreeing_starts_the_run_and_is_remembered(self):
        asked = self.answering(prompter.Button.Yes)
        provider = self.cloud(['Nothing needs changing.', 'Still nothing.'])
        self.ask('Check the flagged cells.')

        self.assertEqual(len(provider.requests), 1)
        self.assertEqual(consented(self.settings), ['openai'])
        self.assertEqual(self.kinds(), ['user', 'assistant', 'summary'])

        self.ask('Check them again.')  # the agreement is not asked for twice
        self.assertEqual([key for key, _title in asked], ['ai_cloud_consent'])
        self.assertEqual(len(provider.requests), 2)

    def test_a_model_on_this_computer_never_asks(self):
        asked = self.answering(prompter.Button.No)
        provider = self.scripted(['Nothing needs changing.'])
        self.assertEqual(provider.where, 'local')
        self.ask('Check the flagged cells.')
        self.assertEqual(asked, [])
        self.assertEqual(len(provider.requests), 1)
        self.assertEqual(consented(self.settings), [], 'a local model needs no agreement')


class GuiSessionTests(PanelTestCase):
    """GuiSession: the folders follow the open document, and an input is never written."""

    def session(self, **options):
        session = GuiSession(self.window, **options)
        self.addCleanup(session.close)
        return session

    def test_the_folders_are_the_output_folder_and_the_documents_own(self):
        session = self.session(output_folder=self.out)
        self.assertEqual(session.document_folder(), self.root)
        self.assertEqual(session.roots, [self.out, self.root])
        self.assertEqual(session.prepare_output(), self.out)
        self.assertTrue(self.out.is_dir(), 'the output folder is made for a write tool')

    def test_the_default_output_folder_sits_beside_the_document(self):
        session = self.session()
        self.assertEqual(session.default_output_folder(), self.root / 'Summit output')
        self.assertEqual(session.output_folder, self.root / 'Summit output')
        self.assertEqual(session.set_output_folder(self.out), self.out)
        self.assertEqual(session.refresh_roots(), [self.out, self.root])

    def test_writing_outside_the_folders_is_refused(self):
        session = self.session(output_folder=self.out)
        session.prepare_output()
        with self.assertRaisesRegex(SessionError, 'outside the folders'):
            session.writable(self.root.parent / 'outside.json')
        self.assertEqual(session.writable(self.out / 'inside.json'), self.out / 'inside.json')

    def test_an_input_file_is_never_written(self):
        session = self.session(output_folder=self.root)
        with self.assertRaisesRegex(SessionError, 'is an input of this session'):
            session.writable(self.csv_path, overwrite=True)
        self.assertIn(self.csv_path.resolve(), session.protected())


class WiringTests(PanelTestCase):
    """The window's side: the Assistant toggle and the after-extraction policy."""

    def setUp(self):
        super().setUp()
        self.window.show()
        self.app.processEvents()
        self.addCleanup(self.window.hide)

    def recorder(self):
        """``AssistantPanel.ask`` replaced by one that records the task, so no model runs."""
        asked = []
        patched = patch.object(llm_panel.AssistantPanel, 'ask',
                               lambda panel, task, **options: bool(asked.append(task)) or True)
        patched.start()
        self.addCleanup(patched.stop)
        return asked

    def test_the_toggle_in_the_header_shows_and_hides_the_pane(self):
        toggle = self.window.document_header.assistant_toggle
        self.assertTrue(toggle.isChecked(), 'show_assistant checked it')
        self.assertFalse(self.window.assistant_pane.isHidden())

        toggle.setChecked(False)
        self.assertTrue(self.window.assistant_pane.isHidden())
        toggle.setChecked(True)
        self.assertFalse(self.window.assistant_pane.isHidden())
        self.assertIs(self.window.ensure_assistant(), self.panel, 'the panel is made once')

    def test_the_panel_pops_out_into_its_own_window_and_docks_again(self):
        self.addCleanup(self.window.dock_assistant)
        toggle = self.window.document_header.assistant_toggle
        button(self.panel, 'Pop out').click()
        popped = self.window.assistant_window
        self.assertIs(self.panel.parent(), popped)
        self.assertTrue(popped.isWindow() and popped.isVisible())
        self.assertTrue(self.window.assistant_pane.isHidden())
        self.assertEqual(self.panel.pop_button.text(), 'Dock')

        popped.close()
        self.assertFalse(toggle.isChecked(), 'closing the window hides the assistant')
        toggle.setChecked(True)
        self.assertTrue(popped.isVisible(), 'it reopens in its own window')
        self.assertTrue(self.window.assistant_pane.isHidden())

        button(self.panel, 'Dock').click()
        self.assertIs(self.panel.parent(), self.window.assistant_pane)
        self.assertFalse(popped.isVisible())
        self.assertFalse(self.window.assistant_pane.isHidden())
        self.assertEqual(self.panel.pop_button.text(), 'Pop out')
        self.assertTrue(toggle.isChecked())

    def test_the_policy_never_runs_nothing(self):
        asked = self.recorder()
        self.settings.setValue('ai_after_extraction', 'never')
        self.window._assistant_after_extraction()
        self.assertEqual(asked, [])

    def test_automation_and_a_hidden_window_run_nothing(self):
        asked = self.recorder()
        self.settings.setValue('ai_after_extraction', 'always')
        with prompter.automated({}):
            self.assertIsNotNone(prompter.active())
            self.window._assistant_after_extraction()
        self.assertEqual(asked, [], 'automation drives its own model, if any')

        self.window.hide()
        self.app.processEvents()
        self.window._assistant_after_extraction()
        self.assertEqual(asked, [], 'a window nobody is looking at asks nobody')

    def test_the_policy_ask_asks_first(self):
        asked = self.recorder()
        questions = []

        def question(_parent, title, text, *_rest, key=None):
            questions.append(key)
            return prompter.Button.No

        self.settings.setValue('ai_after_extraction', 'ask')
        self.settings.setValue('ai_after_extraction_task', 'Check the totals')
        with patch.object(prompter, 'question', question):
            self.window._assistant_after_extraction()
            self.assertEqual(questions, ['ai_after_extraction'])
            self.assertEqual(asked, [], 'No runs nothing')

        with patch.object(prompter, 'question', lambda *args, **options: prompter.Button.Yes):
            self.window._assistant_after_extraction()
        self.assertEqual(asked, ['Check the totals'])

    def test_the_policy_always_starts_a_run(self):
        asked = self.recorder()
        self.settings.setValue('ai_after_extraction', 'always')
        self.settings.setValue('ai_after_extraction_task', 'Check the totals')
        self.window._assistant_after_extraction()
        self.assertEqual(asked, ['Check the totals'])
        self.assertFalse(self.window.assistant_pane.isHidden(), 'the pane opened with the run')


class ChatTests(PanelTestCase):
    """The chat window: bubbles, their Copy buttons, the composer and a new chat."""

    mode = 'autopilot'

    def setUp(self):
        super().setUp()
        QApplication.clipboard().clear()

    def key(self, key, modifiers=Qt.KeyboardModifier.NoModifier):
        """Press a key in the composer, as a person typing in it does."""
        event = QKeyEvent(QEvent.Type.KeyPress, key, modifiers, '\r')
        self.panel.composer.keyPressEvent(event)

    def test_the_models_reply_is_rendered_and_copies_both_ways(self):
        answer = 'Checked **B-1**:\n\n- C2 reads 101\n- the total reconciles\n'
        self.scripted([answer])
        self.ask('Check the first bundle.')

        card = self.card_of('assistant')
        self.assertEqual(card.text, answer, 'the bubble keeps what the model wrote')
        self.assertIn('<li', card.body.text(), 'the Markdown list is rendered')
        self.assertNotIn('**', card.body.text(), 'the marks themselves are not shown')

        card.copy_markdown()
        self.assertEqual(QApplication.clipboard().text(), answer, 'Copy as Markdown gives it back')
        card.copy()
        plain = QApplication.clipboard().text()
        self.assertIn('Checked B-1', plain)
        self.assertNotIn('**', plain, 'Copy gives plain text')

    def test_a_persons_own_words_are_never_reinterpreted_as_markdown(self):
        self.scripted(['Done.'])
        self.ask('Check *every* bundle_1 total.')
        card = self.card_of('user')
        self.assertEqual(card.body.text(), 'Check *every* bundle_1 total.')
        card.copy_markdown()
        self.assertEqual(QApplication.clipboard().text(), 'Check *every* bundle_1 total.')

    def test_a_message_that_wraps_is_shown_whole(self):
        # The bubble was one line tall, so "complete the document and export" showed
        # only "complete the document and".
        self.window.show()
        self.addCleanup(self.window.hide)
        self.scripted(['Done.'])
        self.ask('complete the document and export it as a packing list pdf and an xlsx, then tell '
                 'me which totals still do not reconcile and which cells you could not read')
        card = self.card_of('user')
        for width in (220, 600):
            card.fit(width)
            self.app.processEvents()
            self.assertGreaterEqual(card.body.height(), card.body.heightForWidth(card.body.width()), width)
            self.assertGreater(card.body.height(), card.body.fontMetrics().height() * 1.5, 'it wrapped')

    def test_every_bubble_offers_copy_and_copy_as_markdown(self):
        self.scripted([call('read_sheet'), 'Nothing to change.'])
        self.ask('Look at the table.')
        for card in self.panel.cards:
            self.assertEqual([card.copy_button.text(), card.markdown_button.text()],
                             ['Copy', 'Copy as Markdown'])
            self.assertEqual(card.copy_button.isHidden(), not card.text.strip())

    def test_copy_chat_puts_the_whole_conversation_on_the_clipboard(self):
        self.scripted(['All good.'])
        self.ask('Check the totals.')
        text = self.panel.copy_chat()

        self.assertEqual(QApplication.clipboard().text(), text)
        self.assertIn('**You**\n\nCheck the totals.', text)
        self.assertIn('**Assistant**\n\nAll good.', text)
        self.assertIn('Markdown', self.panel.status.text())

    def test_enter_sends_and_shift_enter_makes_a_new_line(self):
        self.scripted(['Done.'])
        self.panel.composer.setPlainText('Check C2')
        self.key(Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
        self.assertIn('Check C2', self.panel.composer.toPlainText())
        self.assertFalse(self.panel.running(), 'Shift+Enter does not send')

        self.panel.composer.setPlainText('Check C2')
        self.key(Qt.Key.Key_Return)
        self.assertEqual(self.panel.composer.toPlainText(), '', 'Enter sent it')
        self.assertTrue(self.panel.wait(60))
        self.settle()
        self.assertEqual(self.cards()[0][2], 'Check C2')

    def test_the_composer_grows_with_the_message_and_then_stops(self):
        self.panel.composer.setPlainText('one line')
        one = self.panel.composer.height()
        self.panel.composer.setPlainText('\n'.join(f'line {number}' for number in range(4)))
        self.assertGreater(self.panel.composer.height(), one, 'it grew')
        self.panel.composer.setPlainText('\n'.join(f'line {number}' for number in range(40)))
        tall = self.panel.composer.height()
        self.panel.composer.setPlainText('\n'.join(f'line {number}' for number in range(80)))
        self.assertEqual(self.panel.composer.height(), tall, 'it stops growing and scrolls')

    def test_new_chat_clears_the_conversation_and_keeps_the_document(self):
        self.scripted([call('edit_cells', cells=[{'cell': 'C2', 'value': '101'}], reason='page 1'), 'Done.'])
        self.ask('Fix C2.')
        self.assertTrue(self.panel.cards)

        self.assertTrue(self.panel.new_chat())
        self.assertEqual(self.panel.cards, [])
        self.assertEqual(self.panel.status.text(), '')
        self.assertEqual(self.bundle['sheets']['Data'][1][2], '101', 'the change stays')
        self.assertFalse(self.panel.empty.isHidden(), 'the empty state is back')

    def test_the_empty_state_asks_for_a_sign_in_until_there_is_a_model(self):
        save_setting(self.settings, 'model', '')
        self.panel.refresh_chip()
        self.assertIn('Sign in', self.panel.empty_title.text())
        self.assertFalse(self.panel.sign_in_now.isHidden())
        self.assertIn('sign in', self.panel.chip.text().casefold())

        save_setting(self.settings, 'model', 'scripted')
        self.panel.refresh_chip()
        self.assertIn('Ask about this document', self.panel.empty_title.text())
        self.assertTrue(self.panel.sign_in_now.isHidden())
        self.assertFalse(self.panel.starters.itemAt(0).widget().isHidden())


class SettingsTests(unittest.TestCase):
    """AI settings…: what it lists, what it saves, and where a key never goes."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        for guard in dialog_guard():
            guard.start()
            self.addCleanup(guard.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.settings = QSettings(str(self.folder / 'ai.ini'), QSettings.Format.IniFormat)
        self.addCleanup(llm._session_keys.pop, 'openai', None)

    def dialog(self):
        dialog = AiSettingsDialog(None, self.settings)
        self.addCleanup(dialog.deleteLater)
        return dialog

    def test_every_preset_is_listed_and_the_saved_settings_are_shown(self):
        for name, value in (('provider', 'openai'), ('model', 'gpt-5'), ('mode', 'autopilot'),
                            ('pdf_view', 'text'), ('max_steps', 7), ('output_folder', str(self.folder))):
            save_setting(self.settings, name, value)
        dialog = self.dialog()

        listed = [dialog.provider_box.itemData(index) for index in range(dialog.provider_box.count())]
        self.assertEqual(listed, list(llm.PRESETS))
        self.assertEqual(dialog.provider_box.currentData(), 'openai')
        self.assertEqual(dialog.model_box.currentText(), 'gpt-5')
        self.assertEqual(dialog.mode_box.currentData(), 'autopilot')
        self.assertEqual(dialog.view_box.currentData(), 'text')
        self.assertEqual(dialog.steps.value(), 7)
        self.assertEqual(dialog.folder.text(), str(self.folder))

    def test_accepting_saves_the_choices_and_never_the_key(self):
        dialog = self.dialog()
        dialog.provider_box.setCurrentIndex(dialog.provider_box.findData('anthropic'))
        dialog.model_box.setCurrentText('claude-sonnet-4-5')
        dialog.mode_box.setCurrentIndex(dialog.mode_box.findData('autopilot'))
        dialog.view_box.setCurrentIndex(dialog.view_box.findData('text'))
        dialog.steps.setValue(12)
        dialog.minutes.setValue(3)
        dialog.tokens.setValue(5000)
        dialog.context.setValue(64000)
        dialog.folder.setText(str(self.folder / 'writes here'))
        dialog.key_edit.setText('sk-secret-key')
        self.addCleanup(llm._session_keys.pop, 'anthropic', None)

        dialog.accept()
        self.settings.sync()
        self.assertEqual([setting(self.settings, name) for name in ('provider', 'model', 'mode', 'pdf_view')],
                         ['anthropic', 'claude-sonnet-4-5', 'autopilot', 'text'])
        self.assertEqual([setting(self.settings, name) for name in ('max_steps', 'max_minutes', 'max_tokens',
                                                                    'context')], [12, 3, 5000, 64000])
        self.assertEqual(setting(self.settings, 'output_folder'), str(self.folder / 'writes here'))

        saved = [str(self.settings.value(key)) for key in self.settings.allKeys()]
        self.assertFalse([value for value in saved if 'sk-secret-key' in value],
                         'an API key is never written to the settings')
        self.assertNotIn('sk-secret-key', (self.folder / 'ai.ini').read_text('utf-8'))
        self.assertEqual(llm._session_keys.get('anthropic'), 'sk-secret-key', 'it is kept for this session')
        self.assertEqual(dialog.session_key, 'sk-secret-key')

    def test_make_limits_honours_the_saved_limits(self):
        self.assertEqual(make_limits(self.settings, 'propose').steps, 20, "the mode's own default")
        self.assertEqual(make_limits(self.settings, 'autopilot').steps, 200)
        for name, value in (('max_steps', 12), ('max_minutes', 3), ('max_tokens', 5000)):
            save_setting(self.settings, name, value)
        limits = make_limits(self.settings, 'propose')
        self.assertEqual((limits.steps, limits.seconds, limits.tokens), (12, 180, 5000))


class SignInFirstTests(unittest.TestCase):
    """AI settings… leads with signing in; keys and other providers are under Advanced."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        for guard in dialog_guard():
            guard.start()
            self.addCleanup(guard.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.settings = QSettings(str(Path(self.temp.name) / 'ai.ini'), QSettings.Format.IniFormat)
        # Nobody is signed in here, whatever the person running the tests has done: the
        # sign-in store outlives a run now, so a signed-in developer would otherwise see
        # these fail on their machine alone.
        self.enterContext(patch.dict(os.environ,
                                     {'SUMMIT_AI_TOKENS_FILE': str(Path(self.temp.name) / 'sign-in.json')}))
        self.enterContext(patch.object(llm, '_keyring', lambda: None))
        llm._session_tokens.clear()
        self.addCleanup(llm._session_tokens.clear)

    def dialog(self):
        dialog = AiSettingsDialog(None, self.settings)
        self.addCleanup(dialog.deleteLater)
        return dialog

    def test_the_sign_in_is_offered_first_and_the_key_is_hidden(self):
        dialog = self.dialog()
        self.assertEqual([dialog.sign_in_box.itemData(index) for index in range(dialog.sign_in_box.count())],
                         list(llm.OAUTH), 'every provider with a sign-in is in the drop-down')
        self.assertEqual(dialog.sign_in_box.currentData(), 'anthropic')
        self.assertIn('Claude', dialog.sign_in_button.text())
        self.assertTrue(dialog.sign_in_button.isEnabled(), 'nobody is signed in yet')
        self.assertFalse(dialog.sign_out_button.isEnabled())
        self.assertEqual(dialog.sign_in_state.text(), 'Not signed in to Anthropic (Claude).')

        self.assertFalse(dialog.advanced_button.isChecked(), 'Advanced starts closed')
        self.assertTrue(dialog.advanced.isHidden(), 'the API key is not in a regular user\u2019s way')
        for widget in (dialog.key_edit, dialog.provider_box, dialog.base_url, dialog.keychain):
            self.assertIs(widget.parent(), dialog.advanced, 'it lives under Advanced')

    def test_opening_advanced_shows_the_key_and_is_remembered(self):
        dialog = self.dialog()
        dialog.advanced_button.setChecked(True)
        self.assertFalse(dialog.advanced.isHidden())
        self.assertIn('Advanced', dialog.advanced_button.text())
        self.assertEqual(setting(self.settings, 'advanced'), '1')

        self.assertFalse(self.dialog().advanced.isHidden(), 'it opens again for the same person')
        dialog.advanced_button.setChecked(False)
        self.assertEqual(setting(self.settings, 'advanced'), '')

    def test_listing_models_flags_the_ones_newer_than_this_release(self):
        dialog = self.dialog()

        class Listed:
            def list_models(self):
                return ['gpt-7', 'gpt-6-sol']

            def new_models(self):
                return ['gpt-7']

        with patch.object(dialog, '_provider', Listed):
            dialog._list_models()
        self.assertEqual([dialog.model_box.itemText(index) for index in range(dialog.model_box.count())],
                         ['gpt-7', 'gpt-6-sol'], 'the names stay plain: they are what is sent')
        self.assertIn('may not integrate fully', dialog.model_box.itemData(0, Qt.ItemDataRole.ToolTipRole))
        self.assertIsNone(dialog.model_box.itemData(1, Qt.ItemDataRole.ToolTipRole))
        self.assertEqual(dialog.result.text(), '2 model(s). New since this Summit was released, so they may '
                                               'not integrate fully: gpt-7.')

    def test_signing_in_chooses_the_provider_and_a_model_to_start_with(self):
        dialog = self.dialog()
        self.assertEqual(dialog.model_box.currentText(), '')
        signed = {'provider': 'anthropic', 'where': 'this session', 'account': 'april@example.com',
                  'expires_in': 3600}

        class Attempt:
            url = 'https://claude.ai/oauth/authorize?state=x'
            listens = False       # Claude shows a code to paste; it never calls back

            def answer(self):
                return 'code#state'

            def finish(self, code):
                pasted.append(code)
                return signed

            def wait(self, _timeout=None):
                return signed

        pasted = []
        with patch.object(prompter, 'question', lambda *args, **options: prompter.Button.Yes), \
             patch.object(llm_panel, 'ask_for_code', lambda *args: 'the-code#state'), \
             patch.object(llm, 'start_sign_in', lambda *args, **options: Attempt()), \
             patch.object(llm, 'signed_in', lambda preset_id: signed if preset_id == 'anthropic' else {}):
            self.assertEqual(dialog._sign_in(), signed)
        self.assertEqual(pasted, ['the-code#state'], 'the pasted code went to the exchange')

        self.assertEqual(dialog.provider_box.currentData(), 'anthropic', 'the sign-in chose it')
        self.assertEqual(dialog.model_box.currentText(), llm_panel.FIRST_MODEL['anthropic'])
        self.assertIn('april@example.com', dialog.result.text())
        dialog.accept()
        self.assertEqual([setting(self.settings, name) for name in ('provider', 'model')],
                         ['anthropic', llm_panel.FIRST_MODEL['anthropic']])

    def test_chatgpts_sign_in_is_offered_like_claudes(self):
        dialog = self.dialog()
        dialog.sign_in_box.setCurrentIndex(dialog.sign_in_box.findData('openai'))
        self.assertNotIn('not yet', dialog.sign_in_box.currentText())
        self.assertTrue(dialog.sign_in_button.isEnabled())
        self.assertEqual(dialog.sign_in_button.text(), 'Sign in with ChatGPT')
        self.assertEqual(dialog.sign_in_note.text(), llm.OAUTH['openai'].note)
        dialog.provider_box.setCurrentIndex(dialog.provider_box.findData('openai'))
        self.assertNotIn('API key for OpenAI', dialog.advanced_note.text())

    def keep_claude(self):
        llm.store_tokens('anthropic', {'access_token': 'kept-token-123456', 'account': 'luke@example.com'})
        self.addCleanup(llm.forget_tokens, 'anthropic')

    def test_a_sign_in_kept_from_before_is_used_when_nothing_else_is_set_up(self):
        # Ollama with no model beside a ✓ Signed in to Claude: List models asked
        # localhost:11434 instead of Claude.
        self.keep_claude()
        save_setting(self.settings, 'provider', 'ollama')
        dialog = self.dialog()
        self.assertEqual(dialog.provider_box.currentData(), 'anthropic')
        self.assertEqual(dialog.model_box.currentText(), llm_panel.FIRST_MODEL['anthropic'])
        self.assertEqual(dialog._provider().preset.id, 'anthropic')
        self.assertIs(dialog._provider().signed_in, True)

    def test_a_provider_already_set_up_is_left_alone_until_a_sign_in_is_picked(self):
        self.keep_claude()
        save_setting(self.settings, 'provider', 'ollama')
        save_setting(self.settings, 'model', 'llama3.2')
        dialog = self.dialog()
        self.assertEqual((dialog.provider_box.currentData(), dialog.model_box.currentText()),
                         ('ollama', 'llama3.2'))

        dialog.sign_in_box.setCurrentIndex(dialog.sign_in_box.findData('openai'))
        self.assertEqual(dialog.provider_box.currentData(), 'ollama', 'nobody is signed in to ChatGPT')
        dialog.sign_in_box.setCurrentIndex(dialog.sign_in_box.findData('anthropic'))
        self.assertEqual(dialog.provider_box.currentData(), 'anthropic')
        self.assertEqual(dialog.model_box.currentText(), llm_panel.FIRST_MODEL['anthropic'],
                         "Ollama's model name means nothing to Claude")

    def test_a_sign_in_that_is_kept_shows_who_and_where(self):
        signed = {'provider': 'anthropic', 'where': 'the system keychain', 'account': 'april',
                  'expires_in': 1800}
        dialog = self.dialog()
        with patch.object(llm, 'signed_in', lambda preset_id: signed if preset_id == 'anthropic' else {}):
            dialog._show_sign_in()
            self.assertEqual(dialog.sign_in_state.text(),
                             '✓ Signed in to Anthropic (Claude) as april · kept in the system '
                             'keychain, about 30 min left')
            self.assertEqual(dialog.sign_in_state.property('on'), 'yes')
            self.assertIn('no API key is needed', dialog.sign_in_note.text())
            self.assertTrue(dialog.sign_out_button.isEnabled())
            self.assertFalse(dialog.sign_in_button.isEnabled(), 'signing in again would do nothing')

        signed_out = []
        with patch.object(llm, 'forget_tokens', signed_out.append):
            dialog._sign_out()
        self.assertEqual(signed_out, ['anthropic'])
        self.assertIn('Signed out', dialog.result.text())

    def test_a_session_only_sign_in_says_it_will_not_last(self):
        signed = {'provider': 'anthropic', 'where': 'this session', 'account': '', 'expires_in': 0}
        dialog = self.dialog()
        with patch.object(llm, 'signed_in', lambda preset_id: signed if preset_id == 'anthropic' else {}):
            dialog._show_sign_in()
        self.assertEqual(dialog.sign_in_state.text(),
                         '✓ Signed in to Anthropic (Claude) · kept in this session')
        self.assertIn('ends when Summit closes', dialog.sign_in_note.text())

    def test_staying_signed_in_is_on_unless_the_last_sign_in_was_session_only(self):
        with patch.object(llm, 'signed_in_where', lambda: ''):
            self.assertTrue(self.dialog().remember.isChecked(), 'the plain path keeps you signed in')
        with patch.object(llm, 'signed_in_where', lambda: 'this session'):
            self.assertFalse(self.dialog().remember.isChecked())
        with patch.object(llm, 'signed_in_where', lambda: llm.KEPT_IN_FILE):
            self.assertTrue(self.dialog().remember.isChecked())


if __name__ == '__main__':
    unittest.main()
