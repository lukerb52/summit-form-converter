"""The agent loop: a scripted model operating Summit (phase 2 of AI_AUTOMATION_PLAN.md).

No model is ever called: ``llmfakes.ScriptedProvider`` answers from a script and keeps
every request, so what the model was shown can be read back. Every test runs in a
headless session with Qt's dialogs replaced by a function that fails the test.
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
from PyQt6.QtWidgets import QApplication

import automation_tools
from automation_session import HeadlessSession
import llm_agent
import llm_providers as llm
from llmfakes import ScriptedProvider, call, calls
from test_automation_tools import ROWS, dialog_guard

try:
    import pymupdf
except ModuleNotFoundError:
    import fitz as pymupdf


def tool_messages(request):
    """The tool results of one request to the model, as text."""
    return [json.dumps(message['results'], ensure_ascii=False, default=str)
            for message in request['messages'] if message['role'] == 'tool']


def parts(request, index=0):
    """(kind, text) of every part of one message of a request."""
    return [(part['type'], part.get('text', '')) for part in llm.parts_of(request['messages'][index])]


def images(message):
    return sum(part['type'] == 'image' for part in llm.parts_of(message))


class AgentTestCase(unittest.TestCase):
    """One headless session for the whole class; each test opens its document afresh."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.root = Path(cls.temp.name) / 'work'
        cls.root.mkdir()
        cls.session = HeadlessSession(roots=[cls.root], user_settings=False)
        cls.addClassCleanup(cls.session.close)

    def setUp(self):
        for guard in dialog_guard():
            guard.start()
            self.addCleanup(guard.stop)
        # What a model can do is never remembered in the person's own file.
        models = patch.dict(os.environ, {'SUMMIT_AI_MODELS_FILE': str(self.root / 'models.json')})
        models.start()
        self.addCleanup(models.stop)
        self.out = self.root / f'out-{self._testMethodName}'
        self.asked = []
        self.session.window.ai_proposals.clear()
        self.session.plan.clear()

    # -- the pieces of a test -----------------------------------------------------

    def write_csv(self, name='bundles.csv', rows=ROWS):
        path = self.root / name
        with open(path, 'w', newline='', encoding='utf-8') as handle:
            csv.writer(handle).writerows(rows)
        return path

    def write_pdf(self, name='pages.pdf', pages=('A', 'B')):
        path = self.root / name
        document = pymupdf.open()
        for label in pages:
            page = document.new_page(width=612, height=792)
            page.insert_text((72, 100), f'Page {label} heading', fontsize=18)
            page.insert_text((72, 200), f'Total {label} 1234', fontsize=11)
        document.save(path)
        document.close()
        return path

    def open_csv(self, name='bundles.csv', rows=ROWS):
        path = self.write_csv(name, rows)
        opened = self.session.call('open_document', {'path': str(path), 'discard_unsaved': True})
        self.assertTrue(opened['ok'], opened)
        return path

    def open_pdf(self, name='pages.pdf', pages=('A', 'B')):
        path = self.write_pdf(name, pages)
        opened = self.session.call('open_document', {'path': str(path), 'discard_unsaved': True})
        self.assertTrue(opened['ok'], opened)
        return path

    def approve(self, answer):
        """An ``approve`` callback that records what it was asked and answers ``answer``."""
        def ask(kind, question):
            self.asked.append((kind, question))
            return answer
        return ask

    def agent(self, script, **options):
        """(agent, provider) for a script of replies."""
        provider = ScriptedProvider(script, **{key: options.pop(key) for key in ('model', 'context', 'images',
                                                                                 'usage') if key in options})
        return llm_agent.Agent(self.session, provider, **options), provider

    @property
    def bundle(self):
        return self.session.window.extraction_bundle


class RunTests(AgentTestCase):
    """A whole run on autopilot: the tools, the marks and what the run reports."""

    def setUp(self):
        super().setUp()
        self.open_csv()

    def test_a_run_reads_then_edits_then_answers(self):
        agent, provider = self.agent([
            call('read_sheet'),
            call('edit_cells', cells=[{'cell': 'B2', 'value': 'White Ash'}],
                 reason='page 1 reads White Ash', evidence='page_image'),
            'Set B2 to White Ash; it is marked for you to check.',
        ], mode='autopilot', output_folder=self.out, approve=self.approve(True))
        result = agent.run('Fix the species in B2.')

        # Each tool's result went back to the model before it was asked again.
        self.assertEqual(len(provider.requests), 3)
        self.assertEqual(tool_messages(provider.requests[0]), [])
        self.assertIn('B-2', tool_messages(provider.requests[1])[0])
        self.assertIn('Oak', tool_messages(provider.requests[1])[0])
        self.assertIn('White Ash', tool_messages(provider.requests[2])[1])
        self.assertIn('marked ✓', tool_messages(provider.requests[2])[1])
        self.assertIn('Task: Fix the species in B2.', json.dumps(provider.requests[0]['messages'][0]))
        self.assertIn('Mode: Autopilot', json.dumps(provider.requests[0]['messages'][0]))

        # The cell changed, carries a ✓ mark, and the provenance names the model.
        self.assertEqual(self.bundle['sheets']['Data'][1][1], 'White Ash')
        self.assertTrue(self.bundle['sheet_rechecks']['Data'][0][1])
        written = self.bundle['sheet_provenance']['Data'][0][1]
        self.assertEqual((written['by'], written['model'], written['tool'], written['previous']),
                         ('assistant', 'scripted-model', 'edit_cells', 'Ash'))
        self.assertEqual((written['reason'], written['evidence']), ('page 1 reads White Ash', 'page_image'))
        self.assertFalse(self.asked, 'nothing within the boundaries asks on autopilot')

        reported = result.as_dict()
        self.assertEqual((reported['status'], reported['reason']), ('done', 'answered'))
        self.assertEqual(reported['answer'], 'Set B2 to White Ash; it is marked for you to check.')
        self.assertEqual((reported['steps'], reported['tool_calls'], reported['tool_errors']), (3, 2, 0))
        self.assertEqual([change['tool'] for change in reported['changes']], ['edit_cells'])
        self.assertEqual(reported['changes'][0]['arguments']['reason'], 'page 1 reads White Ash')
        self.assertTrue(reported['undo_run'])
        self.assertEqual(reported['proposals'], [])
        self.assertGreater(reported['tokens']['input'], 0)
        json.dumps(reported)  # a report is JSON
        self.assertEqual([entry['type'] for entry in agent.transcript],
                         ['user', 'assistant', 'tool', 'assistant', 'tool', 'assistant', 'stop'])

    def test_what_still_needs_a_person(self):
        agent, _ = self.agent([
            call('update_plan', steps=[{'step': 'Check the species', 'status': 'done'}]),
            call('edit_cells', cells=[{'cell': 'B2', 'value': 'White Ash'}], reason='page 1 reads White Ash'),
            'Done.',
        ])
        result = agent.run('Fix B2.')
        self.assertEqual(result.plan, [{'step': 'Check the species', 'status': 'done'}])

        found = llm_agent.needs_person(self.session)
        self.assertEqual(found['marked_cells'], 1)
        self.assertEqual(found['pending_proposals'], 0)
        self.assertEqual(found['totals_not_reconciled'], [])
        self.assertEqual(found['marked'][0]['cell'], 'B2')
        self.assertIn('written by scripted-model', found['marked'][0]['why'][0])

    def test_the_agent_cannot_clear_a_mark(self):
        """Writing a marked cell again leaves it marked, with the new reason."""
        self.session.call('edit_cells', {'cells': [{'cell': 'B2', 'value': 'White Ash'}], 'reason': 'first'})
        agent, _ = self.agent([call('edit_cells', cells=[{'cell': 'B2', 'value': 'Ash'}], reason='second'), 'Back.'])
        agent.run('Put B2 back.')
        self.assertTrue(self.bundle['sheet_rechecks']['Data'][0][1])
        self.assertEqual(self.bundle['sheet_provenance']['Data'][0][1]['reason'], 'second')
        self.assertEqual(self.bundle['sheet_provenance']['Data'][0][1]['previous'], 'White Ash')

    def test_a_failed_call_comes_back_as_an_error_it_can_read(self):
        agent, provider = self.agent([call('read_sheet', sheet='Nope'),
                                      call('edit_cells', cells=[{'cell': 'B2'}]),
                                      'I will stop.'])
        result = agent.run('Read the wrong table.')
        self.assertEqual((result.status, result.tool_errors), ('done', 2))
        self.assertIn('There is no table', tool_messages(provider.requests[1])[0])
        self.assertIn('missing \\"value\\"', tool_messages(provider.requests[2])[1])
        self.assertTrue(all(result['error'] for message in provider.requests[2]['messages']
                            if message['role'] == 'tool' for result in message['results']))

    def test_a_tool_the_model_invented_is_named_back_with_the_real_ones(self):
        agent, provider = self.agent([call('save_project', path='x.summitfc'), 'Sorry.'], tools='core')
        result = agent.run('Save it.')
        self.assertEqual(result.tool_errors, 1)
        self.assertIn("There is no tool 'save_project'", tool_messages(provider.requests[1])[0])
        self.assertNotIn('save_project', provider.requests[0]['tools'])


class UndoTests(AgentTestCase):
    """Undo run (autopilot) and Revert (an applied proposal)."""

    def setUp(self):
        super().setUp()
        self.open_csv()

    def test_the_whole_run_is_one_undo_step(self):
        window = self.session.window
        self.assertEqual(window.undo_stack, [])
        agent, _ = self.agent([
            call('edit_cells', cells=[{'cell': 'B2', 'value': 'White Ash'}], reason='one'),
            call('edit_cells', cells=[{'cell': 'C2', 'value': '101'}], reason='two'),
            call('edit_rows', action='insert', at=5, count=1),
            'Three changes.',
        ])
        result = agent.run('Fix the first bundle.')
        self.assertEqual(len(result.changes), 3)
        self.assertTrue(result.undo_run)
        self.assertEqual(len(window.undo_stack), 1)
        self.assertEqual(self.session.undo_kinds, ['document'])
        self.assertEqual(self.bundle['sheets']['Data'][1], ['B-1', 'White Ash', '101'])

        window.undo()  # one Undo in the window puts the starting bundle back
        self.assertEqual(window.rows, ROWS)
        self.assertIsNone(window.extraction_bundle)

    def test_a_run_that_changed_nothing_adds_no_undo_step(self):
        agent, _ = self.agent([call('read_sheet'), 'Nothing to change.'])
        result = agent.run('Look at the table.')
        self.assertFalse(result.undo_run)
        self.assertEqual(self.session.window.undo_stack, [])


class ProposeTests(AgentTestCase):
    """Ask before changes: an edit changes nothing until a person applies it."""

    def setUp(self):
        super().setUp()
        self.open_csv()

    def test_an_edit_becomes_a_pending_proposal_and_changes_nothing(self):
        agent, provider = self.agent([
            call('edit_cells', cells=[{'cell': 'B2', 'value': 'White Ash'}], reason='page 1 reads White Ash'),
            'Proposed p1 for you to apply.',
        ], mode='propose')
        result = agent.run('Fix B2.')
        window = self.session.window

        self.assertEqual(result.changes, [])
        self.assertEqual(window.rows, ROWS, 'the document is unchanged')
        self.assertIsNone(window.extraction_bundle)
        self.assertEqual(window.undo_stack, [])
        self.assertEqual(self.session.undo_kinds, [])

        pending = llm_agent.pending_proposals(window)
        self.assertEqual([entry['id'] for entry in pending], ['p1'])
        self.assertEqual(pending[0]['tool'], 'edit_cells')
        self.assertEqual(pending[0]['by']['model'], 'scripted-model')
        self.assertEqual(pending[0]['reason'], 'page 1 reads White Ash')
        # A dry run told the model what it would do, without doing it.
        self.assertEqual(pending[0]['preview']['written'],
                         [{'cell': 'B2', 'value': 'White Ash', 'previous': 'Ash'}])
        self.assertIn('Proposed as p1, not applied', tool_messages(provider.requests[1])[0])
        self.assertEqual([entry['id'] for entry in result.proposals], ['p1'])
        self.assertIn('Mode: Ask before changes', json.dumps(provider.requests[0]['messages'][0]))

    def test_applying_a_proposal_is_one_undo_step_with_the_mark(self):
        agent, _ = self.agent([call('edit_cells', cells=[{'cell': 'B2', 'value': 'White Ash'}],
                                    reason='page 1 reads White Ash'), 'Proposed.'], mode='propose')
        agent.run('Fix B2.')
        window = self.session.window
        proposal = llm_agent.pending_proposals(window)[0]

        applied = llm_agent.apply_proposal(self.session, proposal)
        self.assertTrue(applied['ok'], applied)
        self.assertEqual(proposal['status'], 'applied')
        self.assertEqual(self.bundle['sheets']['Data'][1][1], 'White Ash')
        self.assertTrue(self.bundle['sheet_rechecks']['Data'][0][1])
        written = self.bundle['sheet_provenance']['Data'][0][1]
        self.assertEqual((written['by'], written['model']), ('assistant', 'scripted-model'))
        self.assertEqual(self.session.actor, {'by': 'automation'}, 'the session keeps its own actor')
        self.assertEqual(llm_agent.pending_proposals(window), [])

        # Revert: one undo step of its own.
        self.assertEqual(len(window.undo_stack), 1)
        window.undo()
        self.assertEqual(window.rows, ROWS)
        self.assertTrue(window.unsaved_changes)

    def test_rejecting_a_proposal_drops_it(self):
        agent, _ = self.agent([call('edit_cells', cells=[{'cell': 'B2', 'value': 'White Ash'}], reason='why'),
                               'Proposed.'], mode='propose')
        agent.run('Fix B2.')
        window = self.session.window
        proposal = llm_agent.pending_proposals(window)[0]

        llm_agent.reject_proposal(self.session, proposal)
        self.assertEqual(proposal['status'], 'rejected')
        self.assertEqual(llm_agent.pending_proposals(window), [])
        self.assertEqual(window.rows, ROWS)
        with self.assertRaisesRegex(Exception, 'not pending'):
            llm_agent.apply_proposal(self.session, proposal)

    def test_a_change_that_would_fail_is_refused_before_it_is_proposed(self):
        agent, provider = self.agent([call('edit_cells', cells=[{'cell': 'B99', 'value': 'x'}], reason='bad'),
                                      'It would not work.'], mode='propose')
        result = agent.run('Write outside the table.')
        self.assertEqual(result.tool_errors, 1)
        self.assertEqual(result.proposals, [])
        self.assertIn('B99', tool_messages(provider.requests[1])[0])
        self.assertEqual(self.session.window.rows, ROWS)

    def test_undo_withdraws_the_pending_proposals(self):
        agent, provider = self.agent([call('edit_cells', cells=[{'cell': 'B2', 'value': 'White Ash'}],
                                           reason='why'),
                                      call('undo'), 'Withdrawn.'], mode='propose')
        result = agent.run('Fix B2, then think again.')
        self.assertEqual([entry['status'] for entry in result.proposals], ['withdrawn'])
        self.assertEqual(llm_agent.pending_proposals(self.session.window), [])
        self.assertIn('Withdrew proposal(s) p1', tool_messages(provider.requests[2])[1])


class GateTests(AgentTestCase):
    """The permission gate: what asks, what does not, and what is always refused."""

    def setUp(self):
        super().setUp()
        self.source = self.open_csv()

    def test_reading_running_and_editing_never_ask_on_autopilot(self):
        agent, _ = self.agent([
            calls(('summit_status', {}), ('read_sheet', {}), ('list_checks', {}), ('find_cells', {'query': 'ash'})),
            call('open_document', path=str(self.source), discard_unsaved=True),
            call('edit_cells', cells=[{'cell': 'B2', 'value': 'White Ash'}], reason='page 1'),
            'Nothing asked.',
        ], mode='autopilot', output_folder=self.out, approve=self.approve(False))
        result = agent.run('Look around and fix B2.')
        self.assertEqual((result.status, result.tool_errors), ('done', 0))
        self.assertEqual(self.asked, [])
        self.assertEqual(self.bundle['sheets']['Data'][1][1], 'White Ash')

    def test_a_taken_output_name_gets_a_number_when_nobody_allows_the_replacement(self):
        self.out.mkdir(parents=True)
        (self.out / 'report.json').write_text('keep', 'utf-8')
        agent, provider = self.agent([call('export', format='json', path='report.json', overwrite=True),
                                      'Written.'], mode='autopilot', output_folder=self.out,
                                     approve=self.approve(False))
        result = agent.run('Export the table.')
        self.assertEqual([kind for kind, _ in self.asked], ['overwrite'])
        self.assertIn('report.json', self.asked[0][1])
        self.assertEqual((self.out / 'report.json').read_text('utf-8'), 'keep')
        self.assertEqual([Path(path).name for path in result.files], ['report (2).json'])
        self.assertIn('already exists in the output folder', tool_messages(provider.requests[1])[0])

    def test_an_approved_replacement_replaces_the_file(self):
        session = HeadlessSession(roots=[self.root], user_settings=False, allow_overwrite=True)
        self.addCleanup(session.close)
        self.assertTrue(session.call('open_document', {'path': str(self.source)})['ok'])
        self.out.mkdir(parents=True)
        (self.out / 'report.json').write_text('keep', 'utf-8')
        provider = ScriptedProvider([call('export', format='json', path='report.json', overwrite=True), 'Replaced.'])
        agent = llm_agent.Agent(session, provider, mode='autopilot', output_folder=self.out,
                                approve=self.approve(True))
        result = agent.run('Replace the export.')
        self.assertEqual([kind for kind, _ in self.asked], ['overwrite'])
        self.assertEqual([Path(path).name for path in result.files], ['report.json'])
        self.assertIn('Bundle', (self.out / 'report.json').read_text('utf-8'))

    def test_writing_a_file_asks_when_proposing_and_a_refusal_reaches_the_model(self):
        agent, provider = self.agent([call('export', format='json', path='fine.json'), 'I did not write it.'],
                                     mode='propose', output_folder=self.out, approve=self.approve(False))
        result = agent.run('Export the table.')
        self.assertEqual([kind for kind, _ in self.asked], ['write'])
        self.assertIn('fine.json', self.asked[0][1])
        self.assertEqual((result.tool_errors, result.files), (1, []))
        self.assertIn('needs the person', tool_messages(provider.requests[1])[0])
        self.assertFalse((self.root / 'fine.json').exists())

    def test_nobody_to_ask_counts_as_no(self):
        agent, _ = self.agent([call('export', format='json', path='fine.json'), 'Not written.'],
                              mode='propose', output_folder=self.out)  # no approve callback
        result = agent.run('Export the table.')
        self.assertEqual((result.tool_errors, result.files), (1, []))

    def test_inputs_and_other_folders_are_never_written_in_any_mode(self):
        before = self.source.read_bytes()
        for mode in llm_agent.MODES:
            with self.subTest(mode):
                agent, provider = self.agent([
                    call('export', format='csv', path=str(self.source.with_suffix('.csv')), overwrite=True),
                    call('export', format='json', path=str(self.root.parent / 'outside.json')),
                    'Refused.',
                ], mode=mode, approve=self.approve(True))  # no output folder: the paths stand as given
                result = agent.run('Write over the input.')
                self.assertEqual(result.tool_errors, 2, result.as_dict())
                self.assertIn('.zip file', tool_messages(provider.requests[1])[0])
                self.assertIn('outside the folders', tool_messages(provider.requests[2])[1])
        self.assertEqual(self.source.read_bytes(), before)
        self.assertFalse((self.root.parent / 'outside.json').exists())

    def test_a_document_with_unsaved_changes_is_saved_before_it_is_replaced(self):
        other = self.write_csv('other.csv', [['X'], ['1']])
        self.session.call('edit_cells', {'cells': [{'cell': 'C2', 'value': '999'}], 'reason': 'test'})
        self.assertTrue(self.session.window.unsaved_changes)
        agent, provider = self.agent([call('open_document', path=str(other)), 'Opened the other one.'],
                                     mode='autopilot', output_folder=self.out, approve=self.approve(True))
        result = agent.run('Open other.csv.')
        self.assertEqual((result.status, result.tool_errors), ('done', 0))
        self.assertEqual(self.asked, [], 'autopilot saves instead of asking')
        self.assertEqual([Path(path).name for path in result.files], ['bundles (before replacing).summitfc'])
        self.assertTrue((self.out / 'bundles (before replacing).summitfc').is_file())
        self.assertIn('saved them to', tool_messages(provider.requests[1])[0])
        self.assertEqual(self.session.window.rows, [['X'], ['1']])

    def test_losing_unsaved_changes_asks_when_proposing(self):
        other = self.write_csv('other.csv', [['X'], ['1']])
        self.session.call('edit_cells', {'cells': [{'cell': 'C2', 'value': '999'}], 'reason': 'test'})
        agent, provider = self.agent([call('open_document', path=str(other), discard_unsaved=True),
                                      'I did not open it.'], mode='propose', output_folder=self.out,
                                     approve=self.approve(False))
        result = agent.run('Open other.csv.')
        self.assertEqual([kind for kind, _ in self.asked], ['discard'])
        self.assertEqual(result.tool_errors, 1)
        self.assertIn('unsaved changes', tool_messages(provider.requests[1])[0])
        self.assertEqual(self.session.window.rows[1], ['B-1', 'Ash', '999'], 'the work is still there')

    def test_the_kinds_the_gate_asks_about(self):
        """Only files and unsaved work can ask today. Installing or enabling a pack and
        changing a preference ask in every mode too, but no such tool exists yet: they
        arrive with pack_drafts in phase 4, and must pass this gate when they do."""
        other = self.write_csv('taken.csv', [['X'], ['1']])
        self.out.mkdir(parents=True)
        (self.out / 'book.summitfc').write_text('taken', 'utf-8')
        self.session.call('edit_cells', {'cells': [{'cell': 'C2', 'value': '999'}], 'reason': 'test'})
        agent, _ = self.agent([call('save_project', path='book.summitfc', overwrite=True),
                               call('open_document', path=str(other), discard_unsaved=True), 'Done.'],
                              mode='propose', output_folder=self.out, approve=self.approve(False))
        agent.run('Save and open the other one.')
        self.assertEqual([kind for kind, _ in self.asked], ['write', 'discard'])

        installs = [name for name in automation_tools.TOOLS
                    if name.startswith('pack_') or name.startswith('set_') or 'preference' in name]
        self.assertEqual(installs, [], 'a tool that installs a pack or sets a preference must pass the gate')


class LimitsTests(AgentTestCase):
    """Limits and control: steps, time, tokens, errors, stop and steering."""

    def setUp(self):
        super().setUp()
        self.open_csv()

    def test_the_step_limit_ends_the_run(self):
        agent, provider = self.agent([call('read_sheet')] * 10, limits=llm_agent.Limits(steps=3))
        result = agent.run('Keep reading.')
        self.assertEqual((result.status, result.reason, result.steps), ('stopped', 'steps', 3))
        self.assertEqual(len(provider.requests), 3)
        self.assertEqual(agent.transcript[-1], {'type': 'stop', 'status': 'stopped', 'reason': 'steps'})

    def test_the_time_limit_ends_the_run(self):
        def slow(_request):
            time.sleep(0.15)
            return call('read_sheet')

        agent, _ = self.agent([slow] * 10, limits=llm_agent.Limits(seconds=0.2))
        result = agent.run('Keep reading.')
        self.assertEqual((result.status, result.reason), ('stopped', 'time'))
        self.assertGreaterEqual(result.steps, 1)

    def test_the_token_budget_ends_the_run(self):
        agent, _ = self.agent([call('read_sheet')] * 10, limits=llm_agent.Limits(tokens=6000),
                              usage=(5000, 10))
        result = agent.run('Keep reading.')
        self.assertEqual((result.status, result.reason), ('stopped', 'tokens'))
        self.assertEqual(result.usage.input, 10_000)

    def test_three_failed_calls_in_a_row_end_the_run(self):
        agent, _ = self.agent([call('read_sheet', sheet='Nope')] * 10)
        result = agent.run('Read a table that is not there.')
        self.assertEqual((result.status, result.reason), ('stopped', 'errors'))
        self.assertEqual((result.steps, result.tool_errors), (3, 3))

    def test_a_good_call_clears_the_count_of_failures(self):
        agent, _ = self.agent([call('read_sheet', sheet='Nope'), call('read_sheet', sheet='Nope'),
                               call('read_sheet'), call('read_sheet', sheet='Nope'), 'Enough.'])
        result = agent.run('Try a few things.')
        self.assertEqual((result.status, result.reason, result.tool_errors), ('done', 'answered', 3))

    def test_a_failed_request_fails_the_run(self):
        agent, _ = self.agent([llm.ProviderError('The key was refused.', kind='auth')])
        result = agent.run('Go.')
        self.assertEqual((result.status, result.reason), ('failed', 'The key was refused.'))

    def test_stop_from_another_thread_cancels_the_run(self):
        asking = threading.Event()

        def wait_then_answer(_request):
            asking.set()
            time.sleep(0.2)
            return calls(('read_sheet', {}), ('list_checks', {}))

        agent, provider = self.agent([wait_then_answer] * 5)
        threading.Thread(target=lambda: (asking.wait(5), agent.stop()), daemon=True).start()
        result = agent.run('Keep reading.')
        self.assertEqual((result.status, result.reason), ('stopped', 'stopped'))
        self.assertEqual(result.steps, 1)
        self.assertEqual(len(provider.requests), 1)
        # Every call of the last reply still got a result, so the conversation stays whole.
        last = agent.messages[-1]
        self.assertEqual(last['role'], 'tool')
        self.assertEqual(len(last['results']), 2)
        self.assertIn('the run was stopped', json.dumps(last['results']))

    def test_before_call_sees_each_call_first_and_its_wait_is_not_run_time(self):
        seen = []

        def hold(name, arguments):
            seen.append((name, arguments))
            time.sleep(0.4)   # a person looking things over before Continue

        agent, provider = self.agent([call('read_sheet', sheet='Data'), 'Done.'],
                                     limits=llm_agent.Limits(seconds=0.3))
        agent.before_call = hold
        result = agent.run('Read it.')
        self.assertEqual((result.status, result.reason), ('done', 'answered'), 'the wait did not use up the time')
        self.assertEqual(seen, [('read_sheet', {'sheet': 'Data'})])
        self.assertEqual(len(provider.requests), 2)

    def test_a_stop_while_before_call_waits_runs_nothing(self):
        agent = None

        def stop_meanwhile(_name, _arguments):
            agent.stop()

        agent, provider = self.agent([call('read_sheet'), 'Never asked.'])
        agent.before_call = stop_meanwhile
        result = agent.run('Read it.')
        self.assertEqual((result.status, result.reason), ('stopped', 'stopped'))
        self.assertEqual(result.tool_calls, 0)
        self.assertIn('the run was stopped', json.dumps(agent.messages[-1]['results']))

    def test_a_steering_message_reaches_the_model_at_its_next_step(self):
        agent = None

        def say_something(_request):
            agent.steer('Also check C4.')
            return 'I fixed B2.'

        agent, provider = self.agent([say_something, 'And C4 adds up.'])
        result = agent.run('Fix B2.')
        self.assertEqual((result.status, result.steps), ('done', 2))
        self.assertEqual(result.answer, 'And C4 adds up.')
        self.assertIn('Message from the person: Also check C4.',
                      json.dumps(provider.requests[1]['messages'], ensure_ascii=False))
        self.assertIn({'type': 'user', 'text': 'Message from the person: Also check C4.'}, agent.transcript)

    def test_the_mode_can_be_switched_during_a_run(self):
        agent = None

        def switch(_request):
            agent.set_mode('propose')
            return call('read_sheet')

        agent, provider = self.agent([switch,
                                      call('edit_cells', cells=[{'cell': 'B2', 'value': 'White Ash'}],
                                           reason='why'),
                                      'Proposed instead.'], mode='autopilot')
        result = agent.run('Fix B2.')
        self.assertEqual(agent.mode, 'propose')
        self.assertEqual([entry['id'] for entry in result.proposals], ['p1'])
        self.assertEqual(result.changes, [])
        self.assertIn('The person switched the mode.', json.dumps(provider.requests[1]['messages']))

    def test_older_tool_results_shrink_when_the_conversation_fills_the_window(self):
        agent, provider = self.agent([call('read_sheet')] * 3 + ['Done.'], context=4000, max_output_tokens=100)
        agent.run('Read it a few times.')
        shortened = [part['text'] for message in provider.requests[-1]['messages'] if message['role'] == 'tool'
                     for result in message['results'] for part in result['content']]
        self.assertTrue(all(text.startswith('[Shortened to save room:') for text in shortened), shortened)
        self.assertTrue(any(entry['type'] == 'compacted' for entry in agent.transcript))


class PageTests(AgentTestCase):
    """What the model is shown of the pages: whole, on-request, text and the fallback."""

    def setUp(self):
        super().setUp()
        self.pdf = self.open_pdf()

    def test_whole_attaches_every_page_at_the_start(self):
        agent, provider = self.agent(['I see two pages.'], pdf_view='whole')
        agent.run('Look at the pages.')
        shown = parts(provider.requests[0])
        self.assertEqual([kind for kind, _ in shown],
                         ['text', 'text', 'text', 'image', 'text', 'image', 'text'])
        self.assertIn('The document has 2 page(s)', shown[1][1])
        self.assertIn('as an image with its text', shown[1][1])
        self.assertIn('Page A heading', shown[2][1])
        self.assertIn('Page B heading', shown[4][1])
        self.assertEqual(agent.transcript[0]['pages'], {'parts': 5, 'images': 2})

    def test_the_pages_are_sent_again_after_they_are_arranged(self):
        agent, provider = self.agent([call('arrange_pages', pages=[{'position': 2}, {'position': 1}]),
                                      'Swapped.'], pdf_view='whole')
        agent.run('Put page 2 first.')
        self.assertEqual(len(provider.requests), 2)
        self.assertEqual([images(message) for message in provider.requests[1]['messages']], [0, 0, 0, 2])
        first = parts(provider.requests[1], 0)
        self.assertIn('Earlier page images removed', json.dumps(first))
        fresh = parts(provider.requests[1], 3)
        self.assertIn('The pages Summit reads changed.', fresh[0][1])
        self.assertIn('Page B heading', fresh[2][1])
        self.assertTrue(any(entry['type'] == 'pages' for entry in agent.transcript))

    def test_on_request_only_lists_the_pages(self):
        agent, provider = self.agent([call('view_pages', pages=[1]), 'Page 1 is a tally.'],
                                     pdf_view='on-request')
        agent.run('Look at page 1.')
        shown = parts(provider.requests[0])
        self.assertEqual([kind for kind, _ in shown], ['text', 'text', 'text'])
        self.assertIn('They are not attached', shown[1][1])
        self.assertIn('view_pages', shown[1][1])
        # The pages the model asked for come back as images with the tool's result.
        self.assertEqual(images(provider.requests[1]['messages'][-1]), 1)

    def test_text_sends_the_page_text_without_images(self):
        agent, provider = self.agent(['Read the text.'], pdf_view='text')
        agent.run('Read the pages.')
        shown = parts(provider.requests[0])
        self.assertEqual([kind for kind, _ in shown], ['text'] * 5)
        self.assertIn("Each page's text follows (no images)", shown[1][1])
        self.assertIn('Page A heading', shown[2][1])

    def test_a_model_without_image_input_falls_back_to_text(self):
        agent, provider = self.agent(['Read the text.'], pdf_view='whole', images=False)
        agent.run('Look at the pages.')
        shown = parts(provider.requests[0])
        self.assertEqual([kind for kind, _ in shown], ['text'] * 5)
        self.assertIn('no images', shown[1][1])
        self.assertIn('Page B heading', shown[3][1])

    def test_pages_over_the_context_budget_are_listed_instead_of_attached(self):
        agent, provider = self.agent(['Too many pages.'], pdf_view='whole', context=2000)
        agent.run('Look at the pages.')
        shown = parts(provider.requests[0])
        self.assertEqual([kind for kind, _ in shown], ['text', 'text', 'text', 'text'])
        self.assertIn('Pages 1-2 are not attached', shown[2][1])
        self.assertIn('view_pages', shown[2][1])

    def test_the_model_told_it_takes_no_images_gets_text_instead(self):
        agent, provider = self.agent([llm.ProviderError('no images here', kind='no_images'), 'Text then.'],
                                     pdf_view='whole')
        result = agent.run('Look at the pages.')
        self.assertEqual((result.status, result.answer), ('done', 'Text then.'))
        self.assertFalse(provider.images)
        self.assertEqual([entry for entry in agent.transcript if entry['type'] == 'fallback'],
                         [{'type': 'fallback', 'what': 'images',
                           'detail': 'The model takes no images: it gets page text only.'}])


class ToolSetTests(AgentTestCase):
    """Which tools are offered, and the json-text fallback for a model that cannot call them."""

    def setUp(self):
        super().setUp()
        self.open_csv()

    def test_the_core_set_is_offered_to_a_small_model(self):
        core = ['summit_status', 'read_sheet', 'list_checks', 'cell_evidence', 'view_region', 'open_document',
                'extract', 'edit_cells', 'export', 'update_plan']
        agent, provider = self.agent(['Done.'], tools='core')
        self.assertEqual(agent.tool_names(), core)
        agent.run('Go.')
        self.assertEqual(provider.requests[0]['tools'], core)

        every, _ = self.agent(['Done.'], tools='all')
        self.assertEqual(every.tool_names(), list(automation_tools.TOOLS))
        chosen, _ = self.agent(['Done.'], tools=['read_sheet', 'nonsense'])
        self.assertEqual(chosen.tool_names(), ['read_sheet'])

    def test_auto_offers_every_tool_to_a_model_that_calls_them(self):
        agent, _ = self.agent(['Done.'], tools='auto')
        self.assertEqual(agent.tool_names(), list(automation_tools.TOOLS))

    def test_a_model_that_cannot_call_tools_falls_back_to_json_text(self):
        agent, provider = self.agent([llm.ProviderError('tools are not supported', kind='no_tools'),
                                      '{"tool": "read_sheet", "arguments": {}}',
                                      '{"answer": "Three bundles, 400 BF."}'], tools='auto', tool_calls='auto')
        result = agent.run('Read the table.')
        self.assertEqual((result.status, result.answer), ('done', 'Three bundles, 400 BF.'))
        self.assertIsInstance(agent.provider, llm.JsonText)
        self.assertEqual([entry for entry in agent.transcript if entry['type'] == 'fallback'],
                         [{'type': 'fallback', 'what': 'tool calls',
                           'detail': 'The model cannot call tools: Summit describes them in text instead '
                                     '(json-text).'}])
        # Afterwards the core set is described in the prompt instead of sent as tools.
        self.assertEqual(agent.tool_names()[:3], ['summit_status', 'read_sheet', 'list_checks'])
        self.assertEqual(provider.requests[-1]['tools'], [])
        self.assertIn('edit_cells', provider.requests[-1]['system'])
        self.assertNotIn('find_cells', provider.requests[-1]['system'])
        self.assertIn('exactly one JSON object', provider.requests[-1]['system'])

    def test_native_tool_calls_are_not_swapped_for_json_text(self):
        agent, _ = self.agent([llm.ProviderError('tools are not supported', kind='no_tools')],
                              tool_calls='native')
        result = agent.run('Read the table.')
        self.assertEqual(result.status, 'failed')
        self.assertNotIsInstance(agent.provider, llm.JsonText)

    def test_a_json_text_model_gets_one_repair_retry(self):
        provider = ScriptedProvider(['I will read the sheet now.', '{"answer": "Read it."}'])
        agent = llm_agent.Agent(self.session, llm.JsonText(provider))
        result = agent.run('Read the table.')
        self.assertEqual((result.status, result.answer, result.steps), ('done', 'Read it.', 1))
        self.assertEqual(len(provider.requests), 2, 'one step, one repair')
        self.assertIn('was not one JSON action', json.dumps(provider.requests[1]['messages'][-1]))

    def test_a_json_text_run_edits_and_marks_like_any_other(self):
        provider = ScriptedProvider([
            '{"tool": "edit_cells", "arguments": {"cells": [{"cell": "B2", "value": "White Ash"}], '
            '"reason": "page 1 reads White Ash"}}',
            '{"answer": "Set B2."}'])
        agent = llm_agent.Agent(self.session, llm.JsonText(provider), mode='autopilot')
        result = agent.run('Fix B2.')
        self.assertEqual((result.status, len(result.changes)), ('done', 1))
        self.assertEqual(self.bundle['sheets']['Data'][1][1], 'White Ash')
        self.assertEqual(self.bundle['sheet_provenance']['Data'][0][1]['model'], 'scripted-model')
        self.assertIn('Result of edit_cells', json.dumps(provider.requests[-1]['messages']))


class SettingsTests(AgentTestCase):
    """What the Agent refuses to be built with."""

    def test_the_mode_and_the_page_view_must_be_ones_it_knows(self):
        provider = ScriptedProvider(['Done.'])
        with self.assertRaisesRegex(ValueError, 'mode must be one of'):
            llm_agent.Agent(self.session, provider, mode='yolo')
        with self.assertRaisesRegex(ValueError, 'pdf_view must be one of'):
            llm_agent.Agent(self.session, provider, pdf_view='sideways')
        agent = llm_agent.Agent(self.session, provider)
        with self.assertRaisesRegex(ValueError, 'mode must be one of'):
            agent.set_mode('yolo')

    def test_the_default_limits_follow_the_mode(self):
        self.assertEqual(llm_agent.default_limits('propose').steps, 20)
        self.assertEqual(llm_agent.default_limits('autopilot').steps, 200)
        self.assertEqual(llm_agent.default_limits('autopilot').seconds, 30 * 60)
        self.assertEqual(llm_agent.default_limits('propose').errors_in_a_row, 3)

    def test_the_actor_names_the_model_behind_a_wrapper(self):
        provider = ScriptedProvider(['Done.'])
        agent = llm_agent.Agent(self.session, llm.JsonText(provider))
        self.assertIs(agent.inner, provider)
        self.assertEqual(agent.actor, {'by': 'assistant', 'model': 'scripted-model', 'provider': 'openai'})


if __name__ == '__main__':
    unittest.main()
