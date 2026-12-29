"""The provider adapters (phase 2 of AI_AUTOMATION_PLAN.md).

Every test answers from ``llmfakes.FakeServer`` on 127.0.0.1, so the adapters' own
HTTP, streaming, retry and cancel code runs against recorded wire traffic: SSE for
OpenAI and Anthropic, NDJSON for Ollama. Nothing here reaches a real provider, and
nothing is written outside a temporary folder.
"""
import json
import os
from pathlib import Path
import struct
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import zlib

import llm_providers as llm
from llmfakes import FakeServer, ScriptedProvider, ndjson, sse

READ_SHEET = {'name': 'read_sheet', 'description': 'Read a sheet.',
              'parameters': {'type': 'object', 'properties': {'sheet': {'type': 'string',
                                                                        'description': 'Which sheet to read.'}},
                             'required': ['sheet'], 'additionalProperties': False}}
LIST_CHECKS = {'name': 'list_checks', 'description': 'List the checks.',
               'parameters': {'type': 'object', 'properties': {}, 'additionalProperties': False}}
SECRET = 'secret-key-123456'


class ServerTestCase(unittest.TestCase):
    """A fake server, a temporary models file and no system keychain. One server
    serves a whole class (closing one costs half a second) and is emptied each test."""

    @classmethod
    def setUpClass(cls):
        cls.server = FakeServer()
        cls.addClassCleanup(cls.server.close)

    def setUp(self):
        self.server.responses.clear()
        self.server.requests.clear()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.models_file = Path(folder.name) / 'ai-models.json'
        self.enterContext(patch.dict(os.environ, {'SUMMIT_AI_MODELS_FILE': str(self.models_file),
                                                  'SUMMIT_AI_TOKENS_FILE':
                                                      str(Path(folder.name) / 'ai-sign-in.json')}))
        self.enterContext(patch.object(llm, '_keyring', lambda: None))
        llm._session_keys.clear()
        llm._session_tokens.clear()
        self.addCleanup(llm._session_keys.clear)
        self.addCleanup(llm._session_tokens.clear)

    def openai(self, model='gpt-5', **extra):
        return llm.make_provider('openai', model, base_url=self.server.url + '/v1', key='k', **extra)

    def anthropic(self, model='claude-sonnet-4', **extra):
        return llm.make_provider('anthropic', model, base_url=self.server.url, key='k', **extra)

    def ollama(self, model='llama3.2', **extra):
        return llm.make_provider('ollama', model, base_url=self.server.url, **extra)

    def no_waiting(self, provider):
        """Replace the backoff with a record of what it was asked to wait."""
        waits = []
        provider.http._wait = lambda attempt, retry_after, cancel: waits.append(retry_after)
        return waits

    @property
    def body(self):
        return self.server.requests[0]['body']

    @property
    def headers(self):
        return self.server.requests[0]['headers']


class OpenAITests(ServerTestCase):
    def test_streamed_text_arrives_in_pieces_and_as_one_reply(self):
        self.server.add(sse({'choices': [{'delta': {'role': 'assistant', 'content': 'Two '}}]},
                            {'choices': [{'delta': {'content': 'sheets'}}]},
                            {'choices': [{'delta': {'content': ' match.'}, 'finish_reason': 'stop'}]},
                            {'choices': [], 'usage': {'prompt_tokens': 120, 'completion_tokens': 8,
                                                      'prompt_tokens_details': {'cached_tokens': 64}}},
                            done=True))
        pieces = []
        reply = self.openai().complete('Be brief.', [llm.user('How many sheets match?')], on_text=pieces.append)
        self.assertEqual(pieces, ['Two ', 'sheets', ' match.'])
        self.assertEqual(reply.text, 'Two sheets match.')
        self.assertEqual(reply.stop, 'end')
        self.assertEqual((reply.usage.input, reply.usage.output, reply.usage.cached), (120, 8, 64))
        self.assertFalse(reply.usage.estimated)

    def test_the_request_says_model_stream_tools_and_a_token_limit(self):
        self.server.add(sse({'choices': [{'delta': {'content': 'ok'}, 'finish_reason': 'stop'}]}, done=True))
        self.openai().complete('Be brief.', [llm.user('Hello.')], [READ_SHEET, LIST_CHECKS], max_tokens=256)
        self.assertEqual(self.server.requests[0]['path'], '/v1/chat/completions')
        self.assertEqual(self.headers['authorization'], 'Bearer k')
        self.assertEqual(self.body['model'], 'gpt-5')
        self.assertIs(self.body['stream'], True)
        self.assertEqual(self.body['stream_options'], {'include_usage': True})
        self.assertEqual(self.body['max_completion_tokens'], 256)  # OpenAI's newer field
        self.assertNotIn('max_tokens', self.body)
        self.assertEqual(self.body['messages'][0], {'role': 'system', 'content': 'Be brief.'})
        self.assertEqual(self.body['messages'][1], {'role': 'user', 'content': 'Hello.'})
        self.assertEqual(self.body['tools'][0], {'type': 'function', 'function': {
            'name': 'read_sheet', 'description': 'Read a sheet.', 'parameters': READ_SHEET['parameters']}})
        self.assertEqual([tool['function']['name'] for tool in self.body['tools']], ['read_sheet', 'list_checks'])

    def test_two_tool_calls_are_assembled_from_streamed_fragments(self):
        self.server.add(sse(
            {'choices': [{'delta': {'tool_calls': [{'index': 0, 'id': 'call_a',
                                                    'function': {'name': 'read_sheet', 'arguments': ''}}]}}]},
            {'choices': [{'delta': {'tool_calls': [{'index': 0, 'function': {'arguments': '{"sheet"'}}]}}]},
            {'choices': [{'delta': {'tool_calls': [{'index': 1, 'id': 'call_b',
                                                    'function': {'name': 'list_checks', 'arguments': '{}'}}]}}]},
            {'choices': [{'delta': {'tool_calls': [{'index': 0, 'function': {'arguments': ': "Totals"}'}}]}}]},
            {'choices': [{'delta': {}, 'finish_reason': 'tool_calls'}]}, done=True))
        reply = self.openai().complete('', [llm.user('Read the totals and list the checks.')],
                                       [READ_SHEET, LIST_CHECKS])
        self.assertEqual(reply.stop, 'tools')
        self.assertEqual(reply.text, '')
        self.assertEqual([(call.id, call.name, call.arguments) for call in reply.tool_calls],
                         [('call_a', 'read_sheet', {'sheet': 'Totals'}), ('call_b', 'list_checks', {})])
        self.assertEqual([call.problem for call in reply.tool_calls], ['', ''])

    def test_a_tool_call_with_broken_arguments_says_why(self):
        self.server.add(sse({'choices': [{'delta': {'tool_calls': [
            {'index': 0, 'id': 'call_a', 'function': {'name': 'read_sheet', 'arguments': '{"sheet": '}}]},
            'finish_reason': 'tool_calls'}]}, done=True))
        reply = self.openai().complete('', [llm.user('Read it.')], [READ_SHEET])
        self.assertEqual(reply.tool_calls[0].arguments, {})
        self.assertIn('not valid JSON', reply.tool_calls[0].problem)

    def test_a_server_that_does_not_stream_is_read_whole(self):
        self.server.add_json({'choices': [{'message': {'content': 'Done.', 'tool_calls': [
            {'id': 'call_1', 'type': 'function', 'function': {'name': 'list_checks', 'arguments': '{}'}}]},
            'finish_reason': 'tool_calls'}],
            'usage': {'prompt_tokens': 30, 'completion_tokens': 4}})
        reply = self.openai().complete('', [llm.user('List the checks.')], [LIST_CHECKS])
        self.assertEqual(reply.text, 'Done.')
        self.assertEqual(reply.stop, 'tools')
        self.assertEqual([call.name for call in reply.tool_calls], ['list_checks'])
        self.assertEqual((reply.usage.input, reply.usage.output), (30, 4))

    def test_a_reply_cut_short_reports_its_length_and_an_estimated_usage(self):
        self.server.add(sse({'choices': [{'delta': {'content': 'Half an answ'}, 'finish_reason': 'length'}]},
                            done=True))
        reply = self.openai().complete('Be brief.', [llm.user('Write a long answer.')])
        self.assertEqual(reply.stop, 'length')
        self.assertTrue(reply.usage.estimated)
        self.assertGreater(reply.usage.input, 0)

    def test_the_model_list_comes_from_the_models_endpoint(self):
        self.server.add_json({'data': [{'id': 'gpt-5'}, {'id': 'gpt-4.1'}]})
        self.assertEqual(self.openai().list_models(), ['gpt-4.1', 'gpt-5'])
        self.assertEqual(self.server.requests[0]['path'], '/v1/models')

    def test_a_transcript_of_tool_calls_and_results_becomes_openai_messages(self):
        self.server.add(sse({'choices': [{'delta': {'content': 'ok'}, 'finish_reason': 'stop'}]}, done=True))
        messages = [llm.user('Read the totals.'),
                    {'role': 'assistant', 'content': [llm.text('Reading.')],
                     'tool_calls': [{'id': 'call_a', 'name': 'read_sheet', 'arguments': {'sheet': 'Totals'}}]},
                    {'role': 'tool', 'results': [{'id': 'call_a', 'name': 'read_sheet',
                                                  'content': [llm.text('100 BF')]}]}]
        self.openai().complete('', messages, [READ_SHEET])
        roles = [message['role'] for message in self.body['messages']]
        self.assertEqual(roles, ['user', 'assistant', 'tool'])
        self.assertEqual(self.body['messages'][1]['tool_calls'][0]['function'],
                         {'name': 'read_sheet', 'arguments': '{"sheet": "Totals"}'})
        self.assertEqual(self.body['messages'][2],
                         {'role': 'tool', 'tool_call_id': 'call_a', 'content': '100 BF'})


class AnthropicTests(ServerTestCase):
    def stream(self):
        return sse(('message_start', {'type': 'message_start', 'message': {
                        'usage': {'input_tokens': 10, 'cache_creation_input_tokens': 5,
                                  'cache_read_input_tokens': 20}}}),
                   ('ping', {'type': 'ping'}),
                   ('content_block_start', {'type': 'content_block_start', 'index': 0,
                                            'content_block': {'type': 'text', 'text': ''}}),
                   ('content_block_delta', {'type': 'content_block_delta', 'index': 0,
                                            'delta': {'type': 'text_delta', 'text': 'Checking'}}),
                   ('content_block_delta', {'type': 'content_block_delta', 'index': 0,
                                            'delta': {'type': 'text_delta', 'text': ' the sheet.'}}),
                   ('content_block_stop', {'type': 'content_block_stop', 'index': 0}),
                   ('content_block_start', {'type': 'content_block_start', 'index': 1,
                                            'content_block': {'type': 'tool_use', 'id': 'toolu_1',
                                                              'name': 'read_sheet', 'input': {}}}),
                   ('content_block_delta', {'type': 'content_block_delta', 'index': 1,
                                            'delta': {'type': 'input_json_delta', 'partial_json': '{"sheet"'}}),
                   ('content_block_delta', {'type': 'content_block_delta', 'index': 1,
                                            'delta': {'type': 'input_json_delta', 'partial_json': ': "Totals"}'}}),
                   ('content_block_stop', {'type': 'content_block_stop', 'index': 1}),
                   ('message_delta', {'type': 'message_delta', 'delta': {'stop_reason': 'tool_use'},
                                      'usage': {'output_tokens': 7}}),
                   ('message_stop', {'type': 'message_stop'}))

    def test_text_and_a_tool_use_block_come_out_of_one_stream(self):
        self.server.add(self.stream())
        pieces = []
        reply = self.anthropic().complete('Be brief.', [llm.user('Read the totals.')], [READ_SHEET],
                                          max_tokens=512, on_text=pieces.append)
        self.assertEqual(pieces, ['Checking', ' the sheet.'])
        self.assertEqual(reply.text, 'Checking the sheet.')
        self.assertEqual(reply.stop, 'tools')
        self.assertEqual([(call.id, call.name, call.arguments) for call in reply.tool_calls],
                         [('toolu_1', 'read_sheet', {'sheet': 'Totals'})])
        self.assertEqual((reply.usage.input, reply.usage.output, reply.usage.cached), (35, 7, 20))

    def test_the_request_goes_to_v1_messages_with_the_key_and_the_version(self):
        self.server.add(self.stream())
        self.anthropic().complete('Be brief.', [llm.user('Read the totals.')], [READ_SHEET], max_tokens=512)
        self.assertEqual(self.server.requests[0]['path'], '/v1/messages')
        self.assertEqual(self.headers['x-api-key'], 'k')
        self.assertEqual(self.headers['anthropic-version'], llm.ANTHROPIC_VERSION)
        self.assertNotIn('authorization', self.headers)
        self.assertEqual(self.body['max_tokens'], 512)
        self.assertIs(self.body['stream'], True)
        self.assertEqual(self.body['tools'][0], {'name': 'read_sheet', 'description': 'Read a sheet.',
                                                 'input_schema': READ_SHEET['parameters']})

    def test_the_system_prompt_the_last_two_pages_and_the_end_are_cache_breakpoints(self):
        self.server.add(self.stream())
        messages = [llm.user(llm.text('Page 1', cache=True), llm.text('Page 2', cache=True),
                             llm.text('Page 3', cache=True)),
                    {'role': 'assistant', 'content': [llm.text('Reading.')]},
                    llm.user('What is in them?')]
        self.anthropic().complete('Be brief.', messages, [READ_SHEET])
        self.assertEqual(self.body['system'],
                         [{'type': 'text', 'text': 'Be brief.', 'cache_control': {'type': 'ephemeral'}}])
        pages = self.body['messages'][0]['content']
        self.assertEqual([block['text'] for block in pages], ['Page 1', 'Page 2', 'Page 3'])
        self.assertNotIn('cache_control', pages[0])  # only the last two marked parts keep theirs
        self.assertEqual(pages[1]['cache_control'], {'type': 'ephemeral'})
        self.assertEqual(pages[2]['cache_control'], {'type': 'ephemeral'})
        self.assertEqual(self.body['messages'][-1]['content'][-1]['cache_control'], {'type': 'ephemeral'})
        marked = sum('cache_control' in block for message in self.body['messages']
                     for block in message['content'])
        self.assertEqual(marked, 3)  # with the system prompt: Anthropic's four at most

    def test_tool_results_and_the_next_message_are_one_user_turn(self):
        self.server.add(self.stream())
        messages = [llm.user('Read the totals.'),
                    {'role': 'assistant', 'content': [], 'tool_calls': [
                        {'id': 'toolu_1', 'name': 'read_sheet', 'arguments': {'sheet': 'Totals'}}]},
                    {'role': 'tool', 'results': [{'id': 'toolu_1', 'name': 'read_sheet',
                                                  'content': [llm.text('100 BF')], 'error': True}]},
                    llm.user('Thanks.')]
        self.anthropic().complete('', messages, [READ_SHEET])
        roles = [message['role'] for message in self.body['messages']]
        self.assertEqual(roles, ['user', 'assistant', 'user'])
        self.assertEqual(self.body['messages'][1]['content'][0]['type'], 'tool_use')
        turn = self.body['messages'][2]['content']
        self.assertEqual(turn[0]['type'], 'tool_result')
        self.assertIs(turn[0]['is_error'], True)
        self.assertEqual(turn[1]['text'], 'Thanks.')

    def test_an_error_event_in_the_stream_is_reported(self):
        self.server.add(sse(('error', {'type': 'error', 'error': {'type': 'invalid_request_error',
                                                                 'message': 'max_tokens is too large'}})))
        with self.assertRaises(llm.ProviderError) as caught:
            self.anthropic().complete('', [llm.user('Hello.')])
        self.assertEqual(caught.exception.kind, 'bad_request')
        self.assertIn('max_tokens is too large', str(caught.exception))
        self.assertEqual(len(self.server.requests), 1)


class CodexTests(ServerTestCase):
    """The Responses API on ChatGPT's Codex backend, as a ChatGPT sign-in speaks it."""

    def codex(self, model='gpt-5.5'):
        llm.store_tokens('openai', {'access_token': 'chatgpt-token-123456', 'account_id': 'acct-1',
                                    'expires_at': time.time() + 3600})
        return llm.make_provider('openai', model, base_url=self.server.url + '/backend-api/codex',
                                 auth='sign-in')

    def test_text_and_a_tool_call_stream_in_and_the_request_is_codexs(self):
        self.server.add(sse(
            ('response.created', {'type': 'response.created', 'response': {'id': 'r1'}}),
            {'type': 'response.output_text.delta', 'delta': 'Reading '},
            {'type': 'response.output_text.delta', 'delta': 'the sheet.'},
            {'type': 'response.output_item.added', 'item': {'type': 'function_call', 'call_id': 'call_a',
                                                             'name': 'read_sheet', 'arguments': ''}},
            {'type': 'response.function_call_arguments.delta', 'delta': '{"sheet": '},
            {'type': 'response.output_item.done', 'item': {'type': 'function_call', 'id': 'fc_1', 'call_id': 'call_a',
                                                            'name': 'read_sheet', 'arguments': '{"sheet": "Tallies"}'}},
            {'type': 'response.completed', 'response': {'status': 'completed', 'usage': {
                'input_tokens': 40, 'output_tokens': 9, 'input_tokens_details': {'cached_tokens': 30}}}}))
        heard = []
        reply = self.codex().complete('Be careful.', [llm.user('Check the totals.')], [READ_SHEET],
                                      on_text=heard.append)

        self.assertEqual(heard, ['Reading ', 'the sheet.'])
        self.assertEqual(reply.text, 'Reading the sheet.')
        self.assertEqual([(call.id, call.name, call.arguments) for call in reply.tool_calls],
                         [('call_a', 'read_sheet', {'sheet': 'Tallies'})])
        self.assertEqual(reply.stop, 'tools')
        self.assertEqual((reply.usage.input, reply.usage.output, reply.usage.cached), (40, 9, 30))

        request = self.server.requests[0]
        self.assertEqual(request['path'], '/backend-api/codex/responses')
        self.assertEqual(self.headers['authorization'], 'Bearer chatgpt-token-123456')
        self.assertEqual(self.headers['chatgpt-account-id'], 'acct-1')
        self.assertEqual(self.headers['originator'], 'codex_cli_rs')
        self.assertEqual(self.headers['user-agent'], f'codex_cli_rs/{llm.CODEX_CLIENT_VERSION}')
        self.assertEqual(self.headers['session-id'], self.headers['session_id'])
        self.assertEqual(self.headers['thread-id'], self.headers['session_id'])
        self.assertEqual(self.body['instructions'], 'Be careful.')
        self.assertIs(self.body['store'], False)
        self.assertIs(self.body['stream'], True)
        self.assertNotIn('max_output_tokens', self.body, 'the Codex backend refuses it')
        self.assertEqual(self.body['input'], [{'type': 'message', 'role': 'user',
                                               'content': [{'type': 'input_text', 'text': 'Check the totals.'}]}])
        self.assertEqual(self.body['tools'], [{'type': 'function', 'name': 'read_sheet',
                                               'description': 'Read a sheet.',
                                               'parameters': READ_SHEET['parameters'], 'strict': False}])

    def test_the_whole_conversation_goes_back_as_items_with_the_pictures_after_the_output(self):
        picture = llm.image(llm.probe_png(size=8), 'image/png', width=8, height=8)
        messages = [llm.user('Check it.'),
                    {'role': 'assistant', 'content': [llm.text('Looking.')],
                     'tool_calls': [{'id': 'call_a', 'name': 'read_sheet', 'arguments': {'sheet': 'Tallies'}}]},
                    {'role': 'tool', 'results': [{'id': 'call_a', 'name': 'read_sheet',
                                                  'content': [llm.text('100 BF'), picture]}]}]
        self.server.add(sse({'type': 'response.output_text.delta', 'delta': 'Fine.'},
                            {'type': 'response.completed', 'response': {'status': 'completed', 'usage': {}}}))
        reply = self.codex().complete('', messages, [READ_SHEET])
        self.assertEqual((reply.text, reply.stop), ('Fine.', 'end'))

        items = self.body['input']
        self.assertEqual([item['type'] for item in items],
                         ['message', 'message', 'function_call', 'function_call_output', 'message'])
        self.assertEqual(items[1], {'type': 'message', 'role': 'assistant',
                                    'content': [{'type': 'output_text', 'text': 'Looking.'}]})
        self.assertEqual(items[2], {'type': 'function_call', 'call_id': 'call_a', 'name': 'read_sheet',
                                    'arguments': '{"sheet": "Tallies"}'})
        self.assertEqual(items[3], {'type': 'function_call_output', 'call_id': 'call_a', 'output': '100 BF'})
        self.assertEqual(items[4]['role'], 'user')
        self.assertEqual(items[4]['content'][1]['type'], 'input_image')
        self.assertTrue(items[4]['content'][1]['image_url'].startswith('data:image/png;base64,'))

    def test_a_reply_cut_short_and_a_failed_response_are_told_apart(self):
        self.server.add(sse({'type': 'response.output_text.delta', 'delta': 'Half'},
                            {'type': 'response.incomplete', 'response': {
                                'status': 'incomplete', 'incomplete_details': {'reason': 'max_output_tokens'}}}))
        self.assertEqual(self.codex().complete('', [llm.user('Go.')]).stop, 'length')

        self.server.add(sse({'type': 'response.failed', 'response': {
            'status': 'failed', 'error': {'code': 'usage_limit_reached', 'message': 'You have hit your usage limit.'}}}))
        with self.assertRaises(llm.ProviderError) as caught:
            self.codex().complete('', [llm.user('Go.')])
        self.assertIn('usage limit', str(caught.exception))
        self.assertNotIn('chatgpt-token-123456', str(caught.exception))

    def test_a_whole_json_reply_is_read_too(self):
        self.server.add_json({'status': 'completed', 'output': [
            {'type': 'reasoning', 'summary': []},
            {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': 'Done.'}]},
            {'type': 'function_call', 'call_id': 'call_b', 'name': 'list_checks', 'arguments': '{}'}],
            'usage': {'input_tokens': 5, 'output_tokens': 2}})
        reply = self.codex().complete('', [llm.user('Go.')], [LIST_CHECKS])
        self.assertEqual(reply.text, 'Done.')
        self.assertEqual([call.name for call in reply.tool_calls], ['list_checks'])

    def test_the_plan_s_whole_catalogue_is_offered_default_first(self):
        # As the backend answers a current client: code-mode-only models are the plan's
        # newest and take ordinary function tools, so they are offered (before 1.0.3 they
        # were dropped, leaving only gpt-5.5, which the backend then refused).
        self.server.add_json({'models': [
            {'slug': 'gpt-5.5', 'visibility': 'list', 'tool_mode': None, 'priority': 14},
            {'slug': 'gpt-6-sol', 'visibility': 'list', 'tool_mode': 'code_mode_only', 'priority': 7,
             'context_window': 272000, 'input_modalities': ['text', 'image']},
            {'slug': 'gpt-6-astra', 'visibility': 'list', 'tool_mode': 'code_mode_only', 'priority': 6},
            {'slug': 'gpt-6-luna', 'visibility': 'list', 'priority': 8, 'is_default': True},
            {'slug': 'codex-auto-review', 'visibility': 'hide', 'priority': 1},
            {'slug': 'internal-only', 'supported_in_api': False, 'priority': 2},
            {'slug': 'gpt-6-astra', 'priority': 3},
            {'slug': 'no-priority'}]})
        provider = self.codex('gpt-6-sol')
        self.assertEqual(provider.list_models(),
                         ['gpt-6-luna', 'gpt-6-astra', 'gpt-6-sol', 'gpt-5.5', 'no-priority'])
        self.assertEqual(self.server.requests[0]['path'],
                         f'/backend-api/codex/models?client_version={llm.CODEX_CLIENT_VERSION}')
        self.assertEqual(self.headers['chatgpt-account-id'], 'acct-1')
        self.assertEqual(self.headers['originator'], 'codex_cli_rs')
        self.assertEqual(self.headers['user-agent'], f'codex_cli_rs/{llm.CODEX_CLIENT_VERSION}')
        self.assertEqual(provider.capabilities(), {'tools': True, 'images': True, 'context': 272000})
        self.assertEqual(len(self.server.requests), 1, 'the catalogue is asked for once')

    def test_the_client_version_is_a_recent_codex_and_can_be_overridden(self):
        major, minor, _ = (int(part) for part in llm.CODEX_CLIENT_VERSION.split('.'))
        self.assertGreaterEqual((major, minor), (0, 180), 'older clients get only part of the catalogue')
        for value, expected in (('0.190.1', '0.190.1'), (' 1.2.3 ', '1.2.3'), ('latest', llm.CODEX_CLIENT_VERSION),
                                ('0.190', llm.CODEX_CLIENT_VERSION), ('0.1.2&x=y', llm.CODEX_CLIENT_VERSION)):
            with patch.dict(os.environ, {'SUMMIT_CODEX_CLIENT_VERSION': value}):
                self.assertEqual(llm.codex_client_version(), expected, value)
        with patch.dict(os.environ, {'SUMMIT_CODEX_CLIENT_VERSION': '0.190.1'}):
            self.server.add_json({'models': [{'slug': 'gpt-6-sol'}, {'slug': 'gpt-7'}]})
            self.server.add_json({'models': [{'slug': 'gpt-6-sol'}]})
            provider = self.codex()
            self.assertEqual(provider.list_models(), ['gpt-6-sol', 'gpt-7'])
            self.assertEqual(provider.new_models(), ['gpt-7'])
        self.assertIn('client_version=0.190.1', self.server.requests[0]['path'])
        self.assertEqual(self.headers['user-agent'], 'codex_cli_rs/0.190.1')
        self.assertIn(f'client_version={llm.CODEX_CLIENT_VERSION}', self.server.requests[1]['path'])

    def releases(self):
        return patch.dict(os.environ, {'SUMMIT_CODEX_RELEASES_URL': self.server.url + '/repos/openai/codex/releases/latest'})

    def test_the_latest_codex_release_is_asked_of_github_once_a_day(self):
        with self.releases():
            self.server.add_json({'tag_name': 'rust-v0.190.0', 'prerelease': False})
            self.assertEqual(llm.latest_codex_release(now=1000), '0.190.0')
            self.assertEqual(self.headers['accept'], 'application/vnd.github+json')
            self.assertEqual(llm.latest_codex_release(now=1000 + 3600), '0.190.0')
            self.assertEqual(len(self.server.requests), 1, 'within a day the version found is used')

            day = llm.CODEX_RELEASE_CHECK_SECONDS
            self.server.add_json({'message': 'API rate limit exceeded'}, status=403)
            self.assertEqual(llm.latest_codex_release(now=1000 + day), '0.190.0', 'a failure keeps the last one')
            self.server.add_json({'tag_name': 'rust-v0.191.0-alpha.2'})
            self.assertEqual(llm.latest_codex_release(now=1000 + 2 * day), '0.190.0', 'not a release')
            self.server.add_json({'tag_name': 'rust-v0.191.0'})
            self.assertEqual(llm.latest_codex_release(now=1000 + 2 * day + 60), '0.190.0', 'checked a minute ago')
            self.assertEqual(llm.latest_codex_release(now=1000 + 3 * day), '0.191.0')
            self.assertEqual(len(self.server.requests), 4)
        self.assertIsNone(llm.latest_codex_release(now=1000 + 9 * day), 'an empty URL turns the lookup off')
        self.assertEqual(len(self.server.requests), 4)

    def test_a_newer_codex_release_is_claimed_and_the_models_it_adds_are_flagged(self):
        with self.releases():
            self.server.add_json({'tag_name': 'rust-v0.190.0'})
            self.server.add_json({'models': [{'slug': 'gpt-7', 'is_default': True}, {'slug': 'gpt-6-sol'},
                                             {'slug': 'gpt-6-luna'}]})
            self.server.add_json({'models': [{'slug': 'gpt-6-sol'}, {'slug': 'gpt-6-luna'}]})
            self.server.add(sse({'type': 'response.completed', 'response': {'status': 'completed'}}))
            provider = self.codex('gpt-7')
            self.assertEqual(provider.list_models(), ['gpt-7', 'gpt-6-sol', 'gpt-6-luna'])
            self.assertEqual(provider.new_models(), ['gpt-7'])
            provider.complete('', [llm.user('Go.')])
        github, current, bundled, reply = self.server.requests
        self.assertEqual(github['path'], '/repos/openai/codex/releases/latest')
        self.assertNotIn('chatgpt-token-123456', json.dumps(github['headers']), 'GitHub gets no sign-in')
        self.assertEqual(current['path'], '/backend-api/codex/models?client_version=0.190.0')
        self.assertEqual(current['headers']['user-agent'], 'codex_cli_rs/0.190.0')
        self.assertEqual(bundled['path'], f'/backend-api/codex/models?client_version={llm.CODEX_CLIENT_VERSION}')
        self.assertEqual(bundled['headers']['user-agent'], f'codex_cli_rs/{llm.CODEX_CLIENT_VERSION}')
        self.assertEqual(reply['headers']['user-agent'], 'codex_cli_rs/0.190.0')

    def test_without_the_bundled_list_a_model_s_minimal_client_version_flags_it(self):
        with self.releases():
            self.server.add_json({'tag_name': 'rust-v0.190.0'})
            self.server.add_json({'models': [{'slug': 'gpt-7', 'minimal_client_version': '0.185.0'},
                                             {'slug': 'gpt-6-sol', 'minimal_client_version': '0.150.0'},
                                             {'slug': 'gpt-6-luna'}]})
            self.server.add_json({'error': {'message': 'bad request'}}, status=400)
            self.assertEqual(self.codex('gpt-7').new_models(), ['gpt-7'])

    def test_an_older_or_missing_release_keeps_the_bundled_version_and_flags_nothing(self):
        for answer in ({'tag_name': 'rust-v0.170.0'}, {'message': 'Not Found'}):
            with self.subTest(answer), self.releases():
                self.server.requests.clear()
                self.models_file.with_name('codex-release.json').unlink(missing_ok=True)
                self.server.add_json(answer, status=200 if 'tag_name' in answer else 404)
                self.server.add_json({'models': [{'slug': 'gpt-6-sol'}]})
                provider = self.codex('gpt-6-sol')
                self.assertEqual(provider.list_models(), ['gpt-6-sol'])
                self.assertEqual(provider.new_models(), [])
                self.assertEqual(len(self.server.requests), 2, 'no second catalogue is asked for')
                self.assertIn(f'client_version={llm.CODEX_CLIENT_VERSION}', self.server.requests[1]['path'])

    def test_testing_a_new_model_says_it_may_not_integrate_fully(self):
        with patch.dict(os.environ, {'SUMMIT_CODEX_CLIENT_VERSION': '0.190.0'}):
            self.server.add_json({'models': [{'slug': 'gpt-7'}]})
            self.server.add_json({'models': []})
            self.server.add(sse({'type': 'response.output_item.done', 'item': {
                'type': 'function_call', 'call_id': 'c', 'name': 'record_number', 'arguments': '{"number": 7}'}},
                {'type': 'response.completed', 'response': {'status': 'completed'}}))
            report = llm.test_connection(self.codex('gpt-7'))
        self.assertEqual(report['tools'], 'native')
        self.assertIn('may not integrate fully', report['model_note'])


class OllamaTests(ServerTestCase):
    def test_ndjson_text_tool_calls_and_counts(self):
        self.server.add(ndjson({'message': {'role': 'assistant', 'content': 'Reading'}},
                               {'message': {'content': ' the sheet.'}},
                               {'message': {'content': '', 'tool_calls': [
                                   {'function': {'name': 'read_sheet', 'arguments': {'sheet': 'Totals'}}}]}},
                               {'done': True, 'done_reason': 'stop', 'prompt_eval_count': 90, 'eval_count': 12}),
                        content_type='application/x-ndjson')
        pieces = []
        reply = self.ollama(context=8192).complete('Be brief.', [llm.user('Read the totals.')], [READ_SHEET],
                                                   max_tokens=300, on_text=pieces.append)
        self.assertEqual(self.server.requests[0]['path'], '/api/chat')
        self.assertEqual(pieces, ['Reading', ' the sheet.'])
        self.assertEqual(reply.text, 'Reading the sheet.')
        self.assertEqual(reply.stop, 'tools')
        self.assertEqual([(call.name, call.arguments) for call in reply.tool_calls],
                         [('read_sheet', {'sheet': 'Totals'})])
        self.assertEqual((reply.usage.input, reply.usage.output), (90, 12))

    def test_the_request_sets_the_context_window_and_the_token_limit(self):
        self.server.add(ndjson({'message': {'content': 'ok'}}, {'done': True, 'done_reason': 'stop'}),
                        content_type='application/x-ndjson')
        self.ollama(context=8192).complete('Be brief.', [llm.user('Hello.')], [READ_SHEET], max_tokens=300)
        self.assertEqual(self.body['options'], {'num_ctx': 8192, 'num_predict': 300})
        self.assertIs(self.body['stream'], True)
        self.assertEqual(self.body['messages'][0], {'role': 'system', 'content': 'Be brief.'})
        self.assertEqual(self.body['tools'][0]['function']['name'], 'read_sheet')

    def test_an_error_in_the_stream_is_reported(self):
        self.server.add(ndjson({'error': 'model "ghost" not found'}), content_type='application/x-ndjson')
        with self.assertRaises(llm.ProviderError) as caught:
            self.ollama(model='ghost').complete('', [llm.user('Hello.')])
        self.assertIn('not found', str(caught.exception))

    def test_capabilities_come_from_api_show(self):
        self.server.add_json({'capabilities': ['tools', 'vision'],
                              'model_info': {'llama.context_length': 16384}})
        self.assertEqual(self.ollama().capabilities(), {'tools': True, 'images': True, 'context': 16384})
        self.assertEqual(self.server.requests[0]['path'], '/api/show')

    def test_the_model_list_comes_from_api_tags(self):
        self.server.add_json({'models': [{'name': 'llama3.2:latest'}, {'name': 'qwen3:8b'}]})
        self.assertEqual(self.ollama().list_models(), ['llama3.2:latest', 'qwen3:8b'])


class ImageTests(ServerTestCase):
    def setUp(self):
        super().setUp()
        self.picture = llm.image(llm.probe_png(size=8), 'image/png', width=8, height=8)
        self.message = llm.user('What colour is this?', self.picture)

    def test_openai_sends_an_image_url_data_url(self):
        self.server.add(sse({'choices': [{'delta': {'content': 'Red.'}, 'finish_reason': 'stop'}]}, done=True))
        self.openai().complete('', [self.message])
        content = self.body['messages'][0]['content']
        self.assertEqual(content[0], {'type': 'text', 'text': 'What colour is this?'})
        self.assertEqual(content[1]['type'], 'image_url')
        self.assertEqual(content[1]['image_url']['url'], f'data:image/png;base64,{self.picture["data"]}')

    def test_anthropic_sends_a_base64_image_block(self):
        self.server.add(sse(('content_block_delta', {'type': 'content_block_delta', 'index': 0,
                                                     'delta': {'type': 'text_delta', 'text': 'Red.'}}),
                            ('message_stop', {'type': 'message_stop'})))
        self.anthropic().complete('', [self.message])
        block = self.body['messages'][0]['content'][1]
        self.assertEqual(block['type'], 'image')
        self.assertEqual(block['source'], {'type': 'base64', 'media_type': 'image/png',
                                          'data': self.picture['data']})

    def test_ollama_sends_the_image_beside_the_text(self):
        self.server.add(ndjson({'message': {'content': 'Red.'}}, {'done': True, 'done_reason': 'stop'}),
                        content_type='application/x-ndjson')
        self.ollama().complete('', [self.message])
        message = self.body['messages'][0]
        self.assertEqual(message['content'], 'What colour is this?')
        self.assertEqual(message['images'], [self.picture['data']])

    def test_a_provider_without_vision_gets_a_note_instead_of_the_image(self):
        self.server.add(sse({'choices': [{'delta': {'content': 'I saw nothing.'}, 'finish_reason': 'stop'}]},
                            done=True))
        self.openai(images=False).complete('', [self.message])
        content = self.body['messages'][0]['content']
        self.assertEqual(content, f'What colour is this?\n{llm.IMAGE_LEFT_OUT}')
        self.assertNotIn(self.picture['data'], json.dumps(self.body))

    def test_an_image_in_a_tool_result_follows_as_the_user_message(self):
        self.server.add(sse({'choices': [{'delta': {'content': 'ok'}, 'finish_reason': 'stop'}]}, done=True))
        messages = [{'role': 'tool', 'results': [{'id': 'call_a', 'name': 'view_region',
                                                  'content': [llm.text('Page 1'), self.picture]}]}]
        self.openai().complete('', messages)
        self.assertEqual(self.body['messages'][0], {'role': 'tool', 'tool_call_id': 'call_a', 'content': 'Page 1'})
        follow_up = self.body['messages'][1]
        self.assertEqual(follow_up['role'], 'user')
        self.assertIn('Images from view_region', follow_up['content'][0]['text'])
        self.assertEqual(follow_up['content'][1]['type'], 'image_url')


class ErrorTests(ServerTestCase):
    def test_a_429_is_tried_again_after_the_wait_the_server_asked_for(self):
        self.server.add_json({'error': {'message': 'Slow down.'}}, status=429, headers={'Retry-After': '0.7'})
        self.server.add(sse({'choices': [{'delta': {'content': 'Fine.'}, 'finish_reason': 'stop'}]}, done=True))
        provider = self.openai()
        waits = self.no_waiting(provider)
        reply = provider.complete('', [llm.user('Hello.')])
        self.assertEqual(reply.text, 'Fine.')
        self.assertEqual(len(self.server.requests), 2)
        self.assertEqual(waits, [0.7])

    def test_a_500_is_tried_again(self):
        self.server.add_json({'error': {'message': 'Internal error.'}}, status=500)
        self.server.add(sse({'choices': [{'delta': {'content': 'Fine.'}, 'finish_reason': 'stop'}]}, done=True))
        provider = self.openai()
        waits = self.no_waiting(provider)
        self.assertEqual(provider.complete('', [llm.user('Hello.')]).text, 'Fine.')
        self.assertEqual(len(self.server.requests), 2)
        self.assertEqual(waits, [None])  # no Retry-After: backoff decides

    def test_the_wait_honours_retry_after_and_sleeps_in_small_steps(self):
        self.assertEqual(llm._retry_after({'retry-after': '2'}), 2.0)
        self.assertEqual(llm._retry_after({'retry-after-ms': '250'}), 0.25)
        self.assertEqual(llm._retry_after({'retry-after': '9999'}), llm.MAX_RETRY_WAIT)
        self.assertEqual(llm._retry_after({'retry-after': 'Wed, 21 Oct 2015 07:28:00 GMT'}), 0.0)
        self.assertIsNone(llm._retry_after({}))
        http, slept = llm.Http(), []

        def sleep(seconds):
            slept.append(seconds)
            time.sleep(seconds)
        http.sleep = sleep
        started = time.monotonic()
        http._wait(0, 0.05, None)
        self.assertGreaterEqual(time.monotonic() - started, 0.05)
        self.assertLessEqual(max(slept), 0.1)  # so stopping is noticed quickly

    def test_a_bad_request_says_what_the_server_said_and_is_not_tried_again(self):
        self.server.add_json({'error': {'message': 'Unknown parameter: temperature.'}}, status=400)
        with self.assertRaises(llm.ProviderError) as caught:
            self.openai().complete('', [llm.user('Hello.')])
        self.assertEqual(caught.exception.kind, 'bad_request')
        self.assertEqual(caught.exception.status, 400)
        self.assertIn('Unknown parameter: temperature.', str(caught.exception))
        self.assertIn('127.0.0.1', str(caught.exception))
        self.assertEqual(len(self.server.requests), 1)

    def test_a_refused_key_says_to_check_the_key_and_never_shows_it(self):
        self.server.add_json({'error': {'message': f'Incorrect API key provided: {SECRET}.'}}, status=401)
        provider = llm.make_provider('openai', 'gpt-5', base_url=self.server.url + '/v1', key=SECRET)
        with self.assertRaises(llm.ProviderError) as caught:
            provider.complete('', [llm.user('Hello.')])
        message = str(caught.exception)
        self.assertEqual(caught.exception.kind, 'auth')
        self.assertIn('Check the API key.', message)
        self.assertNotIn(SECRET, message)
        self.assertIn('[key]', message)
        self.assertNotIn(SECRET, json.dumps(provider.describe()))

    def test_a_model_that_cannot_call_tools_is_recognised(self):
        self.server.add_json({'error': {'message': 'This model does not support tools.'}}, status=400)
        with self.assertRaises(llm.ProviderError) as caught:
            self.openai().complete('', [llm.user('Hello.')], [READ_SHEET])
        self.assertEqual(caught.exception.kind, 'no_tools')
        for message in ('Tool calling is unsupported for this model.', 'tools are not supported',
                        'tool use is not available', 'Model does not yet support function calling',
                        'Function calling is not supported by this model.', 'Function calls are not supported.',
                        'Tool calling is not supported.'):
            with self.subTest(message):
                self.assertEqual(llm._classify(400, message), 'no_tools')

    def test_a_stream_event_that_is_not_json_is_reported(self):
        self.server.add([b'data: {"choices": [\n\n'])
        with self.assertRaises(llm.ProviderError) as caught:
            self.openai().complete('', [llm.user('Hello.')])
        self.assertEqual(caught.exception.kind, 'protocol')
        self.assertIn('not JSON', str(caught.exception))

    def test_an_answer_that_is_not_json_at_all_is_reported(self):
        self.server.add(b'<html>502 Bad Gateway</html>', content_type='application/json')
        with self.assertRaises(llm.ProviderError) as caught:
            self.openai().complete('', [llm.user('Hello.')])
        self.assertEqual(caught.exception.kind, 'protocol')

    def test_nothing_listening_says_so(self):
        provider = llm.make_provider('openai', 'gpt-5', base_url='http://127.0.0.1:9/v1', key='k')
        self.no_waiting(provider)
        with self.assertRaises(llm.ProviderError) as caught:
            provider.complete('', [llm.user('Hello.')])
        self.assertEqual(caught.exception.kind, 'network')
        self.assertIn('is the server running?', str(caught.exception))

    def test_a_model_is_needed_before_a_request_is_made(self):
        with self.assertRaises(llm.ProviderError) as caught:
            self.openai(model='').complete('', [llm.user('Hello.')])
        self.assertEqual(caught.exception.kind, 'config')
        self.assertEqual(self.server.requests, [])


class CancelTests(ServerTestCase):
    def test_stopping_mid_stream_raises_cancelled(self):
        self.server.add(sse({'choices': [{'delta': {'content': 'Half a '}}]})
                        + [0.15]
                        + sse({'choices': [{'delta': {'content': 'sentence.'}, 'finish_reason': 'stop'}]},
                              done=True))
        cancel, pieces = threading.Event(), []

        def on_text(piece):
            pieces.append(piece)
            cancel.set()

        with self.assertRaises(llm.Cancelled) as caught:
            self.openai().complete('', [llm.user('Write something.')], on_text=on_text, cancel=cancel)
        self.assertEqual(caught.exception.kind, 'cancelled')
        self.assertEqual(pieces, ['Half a '])

    def test_a_cancel_set_before_the_request_sends_nothing(self):
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(llm.Cancelled):
            self.openai().complete('', [llm.user('Hello.')], cancel=cancel)
        self.assertEqual(self.server.requests, [])


class JsonTextTests(ServerTestCase):
    def test_the_tools_are_described_in_the_system_prompt(self):
        inner = ScriptedProvider(['{"answer": "Nothing to do."}'])
        reply = llm.JsonText(inner).complete('Be careful.', [llm.user('Hello.')], [READ_SHEET])
        prompt = inner.requests[0]['system']
        self.assertIn('Be careful.', prompt)
        self.assertIn('exactly one JSON object', prompt)
        self.assertIn('- read_sheet {"sheet": string}', prompt)
        self.assertIn('Which sheet to read.', prompt)
        self.assertEqual(inner.requests[0]['tools'], [])  # no native tools are sent
        self.assertEqual((reply.text, reply.stop, reply.tool_calls), ('Nothing to do.', 'end', []))

    def test_a_fenced_json_action_in_sloppy_text_becomes_a_tool_call(self):
        said = 'Sure thing!\n```json\n{"tool": "read_sheet", "arguments": {"sheet": "Totals"}}\n```\nOn it.'
        reply = llm.JsonText(ScriptedProvider([said])).complete('', [llm.user('Read the totals.')], [READ_SHEET])
        self.assertEqual(reply.stop, 'tools')
        self.assertEqual([(call.name, call.arguments) for call in reply.tool_calls],
                         [('read_sheet', {'sheet': 'Totals'})])

    def test_a_reply_without_json_is_repaired_exactly_once(self):
        inner = ScriptedProvider(['I will read the sheet now.', '{"answer": "Two sheets match."}'])
        spoken = []
        reply = llm.JsonText(inner).complete('', [llm.user('Read the totals.')], [READ_SHEET],
                                             on_text=spoken.append)
        self.assertEqual(len(inner.requests), 2)
        repair = inner.requests[1]['messages'][-1]['content'][0]['text']
        self.assertIn('Reply again with exactly one JSON object', repair)
        self.assertIn('there was no JSON object in it', repair)
        self.assertEqual((reply.text, reply.stop), ('Two sheets match.', 'end'))
        self.assertEqual(spoken, ['Two sheets match.'])

    def test_a_model_that_keeps_writing_prose_has_its_prose_as_the_answer(self):
        inner = ScriptedProvider(['Still thinking.', 'Still thinking, sorry.'])
        reply = llm.JsonText(inner).complete('', [llm.user('Read the totals.')], [READ_SHEET])
        self.assertEqual(len(inner.requests), 2)  # one repair, then the text is the answer
        self.assertEqual((reply.text, reply.stop), ('Still thinking, sorry.', 'end'))

    def test_the_usage_of_both_tries_is_added_up(self):
        inner = ScriptedProvider(['Not JSON.', '{"answer": "Done."}'], usage=(100, 10))
        reply = llm.JsonText(inner).complete('', [llm.user('Hello.')], [READ_SHEET])
        self.assertEqual((reply.usage.input, reply.usage.output), (200, 20))

    def test_over_the_openai_adapter_a_json_reply_becomes_a_tool_call(self):
        provider = self.openai(model='small-model', tool_calls='json-text')
        self.server.add(sse({'choices': [{'delta': {'content': '{"tool": "read_sheet", "arguments": '
                                                              '{"sheet": "Totals",}}'},
                                          'finish_reason': 'stop'}]}, done=True))
        reply = provider.complete('Be careful.', [llm.user('Read the totals.')], [READ_SHEET], max_tokens=200)
        self.assertEqual(provider.tool_calls, 'json-text')
        self.assertEqual(provider.describe()['tool_calls'], 'json-text')
        self.assertNotIn('tools', self.body)  # the tools are prose, not a schema
        self.assertIn('read_sheet', self.body['messages'][0]['content'])
        self.assertEqual([(call.name, call.arguments) for call in reply.tool_calls],
                         [('read_sheet', {'sheet': 'Totals'})])  # a trailing comma is forgiven

    def test_an_action_is_read_from_the_shapes_small_models_write(self):
        names = ('read_sheet',)
        self.assertEqual(llm.parse_action('{"tool": "read_sheet", "arguments": {"sheet": "A"}}', names)[0],
                         {'tool': 'read_sheet', 'arguments': {'sheet': 'A'}})
        self.assertEqual(llm.parse_action("{'action': 'read_sheet', 'action_input': {'sheet': 'A'}}", names)[0],
                         {'tool': 'read_sheet', 'arguments': {'sheet': 'A'}})
        self.assertEqual(llm.parse_action('{"function": {"name": "read_sheet", "arguments": "{\\"sheet\\": \\"A\\"}"}}',
                                          names)[0], {'tool': 'read_sheet', 'arguments': {'sheet': 'A'}})
        self.assertEqual(llm.parse_action('{"answer": "All done."}')[0], {'answer': 'All done.'})
        self.assertEqual(llm.parse_action('No JSON here.')[1], 'there was no JSON object in it')
        self.assertIn('there is no tool "wander"', llm.parse_action('{"tool": "wander", "arguments": {}}', names)[1])

    def test_lenient_json_forgives_what_small_models_get_wrong(self):
        self.assertEqual(llm.lenient_json('{"a": 1,}')[0], {'a': 1})
        self.assertEqual(llm.lenient_json("{'a': 'b'}")[0], {'a': 'b'})
        self.assertEqual(llm.lenient_json('{"a": true, "b": null}')[0], {'a': True, 'b': None})
        value, problem = llm.lenient_json('{"a": ')
        self.assertIsNone(value)
        self.assertTrue(problem)


class HelperTests(ServerTestCase):
    def test_locality_tells_this_machine_from_a_network_and_the_cloud(self):
        for url, where in (('http://localhost:11434', 'local'), ('http://127.0.0.1:1234/v1', 'local'),
                           ('http://[::1]:8080/v1', 'local'), ('http://0.0.0.0:8000', 'local'),
                           ('http://192.168.1.50:11434', 'network'), ('http://10.0.0.8/v1', 'network'),
                           ('http://workshop.lan:1234/v1', 'network'), ('http://nas/v1', 'network'),
                           ('https://api.openai.com/v1', 'cloud'), ('https://8.8.8.8/v1', 'cloud'),
                           ('not a url', 'cloud')):
            with self.subTest(url):
                self.assertEqual(llm.locality(url), where)

    def test_a_key_is_found_in_the_environment_then_the_session(self):
        self.assertEqual(llm.find_key('openai', {'OPENAI_API_KEY': ' abc123 '}), ('abc123', '$OPENAI_API_KEY'))
        self.assertEqual(llm.find_key('gemini', {'GOOGLE_API_KEY': 'g'}), ('g', '$GOOGLE_API_KEY'))
        self.assertEqual(llm.find_key('openai', {}), (None, ''))
        self.assertEqual(llm.store_key('openai', ' abc123 '), 'this session')
        self.assertEqual(llm.find_key('openai', {}), ('abc123', 'this session'))
        self.assertEqual(llm.find_key('openai', {'OPENAI_API_KEY': 'env'}), ('env', '$OPENAI_API_KEY'))
        llm.forget_key('openai')
        self.assertEqual(llm.find_key('openai', {}), (None, ''))

    def test_an_empty_key_and_a_missing_keychain_are_explained(self):
        with self.assertRaises(llm.ProviderError) as caught:
            llm.store_key('openai', '  ')
        self.assertEqual(caught.exception.kind, 'config')
        with self.assertRaises(llm.ProviderError) as caught:
            llm.store_key('openai', 'abc123', keychain=True)
        self.assertIn('keyring', str(caught.exception))

    def test_what_a_model_can_do_is_remembered_and_used_next_time(self):
        provider = self.ollama()
        self.assertEqual(llm.remembered(provider), {})
        llm.remember(provider, tools='json-text', images=False, context=8192, mood='sunny')
        learned = llm.remembered(provider)
        self.assertEqual(learned['tools'], 'json-text')
        self.assertIs(learned['images'], False)
        self.assertEqual(learned['context'], 8192)
        self.assertNotIn('mood', learned)
        self.assertIn('checked', learned)
        self.assertTrue(self.models_file.exists())
        again = self.ollama()
        self.assertEqual(again.tool_calls, 'json-text')
        self.assertIs(again.images, False)
        self.assertEqual(again.context, 8192)
        self.assertEqual(llm.remembered(again), learned)  # the wrapper reads the wrapped provider's facts

    def test_make_provider_checks_what_it_is_asked_for(self):
        with self.assertRaises(llm.ProviderError) as caught:
            llm.make_provider('nowhere', 'any')
        self.assertEqual(caught.exception.kind, 'config')
        with self.assertRaises(llm.ProviderError):
            llm.make_provider('openai', 'gpt-5', key='k', tool_calls='telepathy')
        with self.assertRaises(llm.ProviderError) as caught:
            llm.make_provider('anthropic', 'claude-sonnet-4', key='', base_url=self.server.url)
        self.assertEqual(caught.exception.kind, 'auth')
        self.assertIn('$ANTHROPIC_API_KEY', str(caught.exception))
        self.assertIsInstance(self.ollama(), llm.OllamaProvider)
        self.assertIsInstance(self.anthropic(), llm.AnthropicProvider)
        self.assertIsInstance(self.openai(), llm.OpenAIProvider)

    def test_how_a_provider_is_authenticated_is_in_what_it_describes(self):
        self.assertEqual(self.openai().describe()['auth'], 'key')
        self.assertEqual(self.ollama().describe()['auth'], 'none')  # a local server needs nothing
        with self.assertRaises(llm.ProviderError) as caught:
            llm.make_provider('openai', 'gpt-5', key='k', auth='telepathy')
        self.assertEqual(caught.exception.kind, 'config')
        self.assertIn('auto, key or sign-in', str(caught.exception))

    def test_tokens_are_estimated_from_characters_and_image_sizes(self):
        self.assertEqual(llm.image_tokens(), 1600)
        self.assertEqual(llm.image_tokens(64, 64), 85)
        self.assertEqual(llm.image_tokens(1568, 1000), 2090)
        messages = [llm.user('a' * 400, llm.image(b'x', 'image/png', width=64, height=64)),
                    {'role': 'assistant', 'content': [], 'tool_calls': [
                        {'id': 'c', 'name': 'read_sheet', 'arguments': {'sheet': 'Totals'}}]}]
        self.assertEqual(llm.estimate_tokens('b' * 200, messages), (400 + 200 + len('{"sheet": "Totals"}') + 20) // 4 + 85)
        self.assertEqual(llm.estimate_tokens(), 0)

    def test_the_probe_picture_is_a_valid_png(self):
        data = llm.probe_png(size=8, colour=(220, 30, 30))
        self.assertTrue(data.startswith(b'\x89PNG\r\n\x1a\n'))
        kinds, position = [], 8
        while position < len(data):
            length = struct.unpack('>I', data[position:position + 4])[0]
            kind, body = data[position + 4:position + 8], data[position + 8:position + 8 + length]
            crc = struct.unpack('>I', data[position + 8 + length:position + 12 + length])[0]
            self.assertEqual(crc, zlib.crc32(kind + body) & 0xffffffff)
            if kind == b'IHDR':
                self.assertEqual(struct.unpack('>IIBB', body[:10]), (8, 8, 8, 2))  # 8x8, 8-bit RGB
            if kind == b'IDAT':
                rows = zlib.decompress(body)
                self.assertEqual(len(rows), 8 * (8 * 3 + 1))
                self.assertEqual(rows[1:4], bytes((220, 30, 30)))
            kinds.append(kind)
            position += 12 + length
        self.assertEqual(kinds, [b'IHDR', b'IDAT', b'IEND'])


class ConnectionTests(ServerTestCase):
    def test_a_model_that_calls_the_tool_and_sees_the_picture_is_remembered(self):
        self.server.add_json({'data': [{'id': 'gpt-5'}]})
        self.server.add(sse({'choices': [{'delta': {'tool_calls': [
            {'index': 0, 'id': 'call_1',
             'function': {'name': 'record_number', 'arguments': '{"number": 7}'}}]},
            'finish_reason': 'tool_calls'}]}, done=True))
        self.server.add(sse({'choices': [{'delta': {'content': 'Red.'}, 'finish_reason': 'stop'}]}, done=True))
        provider = self.openai()
        report = llm.test_connection(provider)
        self.assertTrue(report['reachable'])
        self.assertEqual(report['models'], ['gpt-5'])
        self.assertEqual(report['tools'], 'native')
        self.assertIs(report['images'], True)
        self.assertNotIn('error', report)
        self.assertEqual(len(self.server.requests), 3)
        self.assertIn('record_number', json.dumps(self.server.requests[1]['body']['tools']))
        learned = llm.remembered(provider)
        self.assertEqual(learned['tools'], 'native')
        self.assertIs(learned['images'], True)

    def test_a_model_that_answers_in_text_is_marked_json_text(self):
        self.server.add_json({'data': [{'id': 'small-model'}]})
        self.server.add(sse({'choices': [{'delta': {'content': 'I would call record_number(7).'},
                                          'finish_reason': 'stop'}]}, done=True))
        self.server.add(sse({'choices': [{'delta': {'content': 'A picture.'}, 'finish_reason': 'stop'}]}, done=True))
        provider = self.openai(model='small-model')
        report = llm.test_connection(provider)
        self.assertEqual(report['tools'], 'json-text')
        self.assertIn('json-text', report['tools_note'])
        self.assertIs(report['images'], False)
        self.assertIn('A picture.', report['images_note'])
        self.assertEqual(llm.remembered(provider)['tools'], 'json-text')

    def test_a_server_that_refuses_the_key_is_reported_not_raised(self):
        self.server.add_json({'error': {'message': f'Invalid key {SECRET}.'}}, status=401)
        provider = llm.make_provider('openai', 'gpt-5', base_url=self.server.url + '/v1', key=SECRET)
        report = llm.test_connection(provider)
        self.assertFalse(report['reachable'])
        self.assertIn('Check the API key.', report['error'])
        self.assertNotIn(SECRET, json.dumps(report))
        self.assertEqual(len(self.server.requests), 1)
        self.assertEqual(llm.remembered(provider), {})  # nothing was learned, nothing is remembered

    def test_a_model_the_server_does_not_list_is_noted(self):
        self.server.add_json({'data': [{'id': 'gpt-4.1'}]})
        self.server.add(sse({'choices': [{'delta': {'content': 'Hello.'}, 'finish_reason': 'stop'}]}, done=True))
        self.server.add(sse({'choices': [{'delta': {'content': 'Red.'}, 'finish_reason': 'stop'}]}, done=True))
        report = llm.test_connection(self.openai())
        self.assertIs(report['model_listed'], False)
        self.assertIsInstance(report['seconds'], float)


if __name__ == '__main__':
    unittest.main()
