"""The MCP server (phase 1 of AI_AUTOMATION_PLAN.md).

ProtocolTests start `automation_cli.py mcp` as a client would, on pipes. ServerTests
run the server in this process (serve() on the Qt thread, the client script on
another) to cover progress, cancellation, roots, elicitation and images.
"""
import base64
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import automation_tools
import mcp_server
from test_automation_tools import ROWS, SessionTestCase

SRC = Path(__file__).resolve().parents[1] / 'src'


class Client:
    """The client end: sends messages and reads every line the server writes (each must
    be one JSON-RPC message). ``answer(request)`` replies to the server's requests."""

    def __init__(self, write, lines, answer=None):
        self._write, self._lines = write, lines
        self.answer = answer
        self.notifications, self.server_requests, self.replies = [], [], {}

    def send(self, message):
        self._write((json.dumps(message) + '\n').encode())

    def notify(self, method, params=None):
        self.send({'jsonrpc': '2.0', 'method': method, **({'params': params} if params is not None else {})})

    def start(self, request_id, method, params=None):
        self.send({'jsonrpc': '2.0', 'id': request_id, 'method': method,
                   **({'params': params} if params is not None else {})})

    def request(self, request_id, method, params=None, timeout=120):
        self.start(request_id, method, params)
        return self.reply(request_id, timeout)

    def call(self, request_id, name, timeout=120, meta=None, **arguments):
        params = {'name': name, 'arguments': arguments}
        if meta:
            params['_meta'] = meta
        return self.request(request_id, 'tools/call', params, timeout)['result']

    def _take(self, timeout):
        line = self._lines.get(timeout=timeout)
        if line is None:
            raise AssertionError('The server closed its output.')
        message = json.loads(line)
        if 'method' in message and 'id' in message:
            self.server_requests.append(message)
            if self.answer is not None:
                self.send({'jsonrpc': '2.0', 'id': message['id'], 'result': self.answer(message)})
        elif 'method' in message:
            self.notifications.append(message)
        else:
            self.replies[message.get('id')] = message

    def reply(self, request_id, timeout=120):
        return self.wait_for(lambda: request_id in self.replies, timeout) and self.replies.pop(request_id)

    def wait_for(self, condition, timeout=120):
        deadline = time.monotonic() + timeout
        while not condition():
            if time.monotonic() > deadline:
                raise AssertionError('Timed out waiting for the server.')
            try:
                self._take(0.1)
            except queue.Empty:
                pass
        return True


def _lines_of(stream):
    lines = queue.Queue()

    def read():
        with stream:
            for line in iter(stream.readline, b''):
                lines.put(line)
        lines.put(None)
    threading.Thread(target=read, daemon=True).start()
    return lines


def _text(result):
    return result['content'][0]['text']


class ProtocolTests(unittest.TestCase):
    def start(self, *options):
        process = subprocess.Popen(
            [sys.executable, str(SRC / 'automation_cli.py'), 'mcp', '--root', self.temp.name,
             '--default-settings', *options],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=dict(os.environ, QT_QPA_PLATFORM='offscreen'))
        self.addCleanup(lambda: process.poll() is None and process.kill())

        def write(data):
            process.stdin.write(data)
            process.stdin.flush()
        return process, Client(write, _lines_of(process.stdout))

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

    def test_handshake_tools_prompts_and_errors(self):
        process, client = self.start()
        # A 2026-07-28 client probes first; the plain "Method not found" makes it use initialize.
        probe = client.request('probe', 'server/discover', {'_meta': {
            'io.modelcontextprotocol/protocolVersion': '2026-07-28'}})
        self.assertEqual(probe['error'], {'code': -32601, 'message': 'Method not found'})
        started = client.request(1, 'initialize', {'protocolVersion': '2025-06-18', 'capabilities': {},
                                                  'clientInfo': {'name': 'tests', 'version': '1'}})['result']
        self.assertEqual(started['protocolVersion'], '2025-06-18')
        self.assertEqual(set(started['capabilities']), {'tools', 'prompts', 'logging'})
        self.assertEqual(started['serverInfo']['name'], 'summit-form-converter')
        self.assertIn('never guess a value', started['instructions'])
        newest = client.request(2, 'initialize', {'protocolVersion': '2099-01-01', 'capabilities': {}})
        self.assertEqual(newest['result']['protocolVersion'], mcp_server.PROTOCOL_VERSIONS[0])
        client.notify('notifications/initialized')

        tools = {tool['name']: tool for tool in client.request(3, 'tools/list')['result']['tools']}
        self.assertEqual(set(tools), set(automation_tools.TOOLS))
        self.assertTrue(tools['view_pages']['annotations']['readOnlyHint'])
        self.assertEqual({key: tools['export']['annotations'][key] for key in ('readOnlyHint', 'destructiveHint')},
                         {'readOnlyHint': False, 'destructiveHint': True})
        self.assertFalse(tools['edit_cells']['annotations']['destructiveHint'])
        self.assertFalse(any(tool['annotations']['openWorldHint'] for tool in tools.values()))
        self.assertEqual(tools['read_sheet']['title'], 'Read sheet')

        prompts = client.request(4, 'prompts/list')['result']['prompts']
        self.assertEqual({prompt['name'] for prompt in prompts}, set(mcp_server.PROMPTS))
        convert = client.request(5, 'prompts/get', {'name': 'convert_document', 'arguments': {'path': 'a.pdf'}})
        self.assertIn("'a.pdf'", convert['result']['messages'][0]['content']['text'])
        self.assertEqual(client.request(6, 'prompts/get', {'name': 'convert_document'})['error']['code'], -32602)
        self.assertEqual(client.request(7, 'tools/call', {'name': 'nope'})['error']['code'], -32602)
        self.assertEqual(client.request(8, 'resources/list')['error']['code'], -32601)
        client._write(b'{not json\n')
        self.assertEqual(client.reply(None)['error']['code'], -32700)
        client.send({'jsonrpc': '1.0', 'id': 9, 'method': 'ping'})
        self.assertEqual(client.reply(9)['error']['code'], -32600)
        self.assertEqual(client.request(10, 'ping')['result'], {})

        self.assertEqual(client.request(11, 'logging/setLevel', {'level': 'info'})['result'], {})
        status = client.call(12, 'summit_status')
        self.assertFalse(status['isError'])
        self.assertIsNone(status['structuredContent']['document'])
        self.assertTrue(_text(status).startswith('No document: 0 table(s).\n{'))
        self.assertTrue(any(note['method'] == 'notifications/message' for note in client.notifications))
        missing = client.call(13, 'open_document', path='missing.pdf')
        self.assertTrue(missing['isError'])
        self.assertIn('does not exist', _text(missing))
        invalid = client.call(14, 'edit_cells', cells=[{'cell': 'B2'}])
        self.assertTrue(invalid['isError'])
        self.assertIn('missing "reason"', invalid['structuredContent']['error'])

        process.stdin.close()
        self.assertEqual(process.wait(60), 0)

    def test_read_only_servers_offer_only_reading(self):
        process, client = self.start('--read-only')
        client.request(1, 'initialize', {'protocolVersion': '2025-11-25', 'capabilities': {}})
        names = {tool['name'] for tool in client.request(2, 'tools/list')['result']['tools']}
        self.assertIn('view_region', names)
        self.assertIn('extract', names)
        self.assertFalse({'edit_cells', 'export', 'save_project'} & names)
        process.stdin.close()
        self.assertEqual(process.wait(60), 0)


class InProcess:
    """A Server on pipes in this process: serve() runs on the calling (Qt) thread while
    a script plays the client on another thread."""

    def __init__(self, session, answer=None, **options):
        server_in, client_out = os.pipe()
        client_in, server_out = os.pipe()
        self._input = os.fdopen(server_in, 'rb')
        self._to_server = os.fdopen(client_out, 'wb', buffering=0)
        self._output = os.fdopen(server_out, 'wb', buffering=0)
        self._from_server = os.fdopen(client_in, 'rb')
        self.server = mcp_server.Server(session, self._output, **options)
        self.client = Client(self._to_server.write, _lines_of(self._from_server), answer)

    def run(self, script):
        failures = []

        def play():
            try:
                script(self.client)
            except BaseException as error:  # noqa: BLE001 - re-raised on the test thread
                failures.append(error)
            finally:
                self._to_server.close()
        thread = threading.Thread(target=play)
        thread.start()
        try:
            self.server.serve(self._input)
        finally:
            self._output.close()  # as the process exiting would
            thread.join(60)
            self._input.close()
        if failures:
            raise failures[0]


def _endless(*_args, cancel=None, **_kwargs):
    deadline = time.monotonic() + 60
    while not cancel() and time.monotonic() < deadline:
        time.sleep(0.02)
    raise RuntimeError('Extraction cancelled.')


class ServerTests(SessionTestCase):
    def make_pdf(self):
        try:
            import pymupdf
        except ModuleNotFoundError:
            import fitz as pymupdf
        path = self.root / 'scan.pdf'
        document = pymupdf.open()
        page = document.new_page(width=612, height=792)
        for r, row in enumerate(ROWS):
            for c, value in enumerate(row):
                page.insert_text((80 + c * 120, 120 + r * 24), value, fontsize=11)
        document.save(path)
        document.close()
        return path

    def test_roots_images_and_older_protocols(self):
        self.make_pdf()
        unrooted = self.make_session()
        unrooted.roots = []

        def answer(request):
            self.assertEqual(request['method'], 'roots/list')
            return {'roots': [{'uri': self.root.as_uri(), 'name': 'work'}, {'uri': 'https://example.com/'}]}

        def script(client):
            client.request(1, 'initialize', {'protocolVersion': '2025-06-18', 'capabilities': {'roots': {}},
                                             'clientInfo': {'name': 'tests', 'version': '2'}})
            client.notify('notifications/initialized')
            opened = client.call(2, 'open_document', path='scan.pdf')
            self.assertFalse(opened['isError'], _text(opened))
            self.assertEqual(unrooted.actor, {'by': 'mcp', 'client': 'tests 2'})
            pages = client.call(3, 'view_pages')
            kinds = [block['type'] for block in pages['content']]
            self.assertEqual(kinds, ['text', 'text', 'image'])
            image = pages['content'][2]
            self.assertEqual(image['mimeType'], 'image/jpeg')
            self.assertEqual(base64.b64decode(image['data'])[:2], b'\xff\xd8')
            self.assertEqual(pages['content'][1]['text'], 'Page 1 of 1')
            self.assertNotIn('structuredContent', pages)  # so clients keep the image blocks
            shown = json.loads(_text(pages).split('\n', 1)[1])
            self.assertEqual(shown['pages'][0]['image']['width'], 943)
            self.assertNotIn('data', json.dumps(shown))
            client.request(4, 'initialize', {'protocolVersion': '2024-11-05', 'capabilities': {}})
            tool = client.request(5, 'tools/list')['result']['tools'][0]
            self.assertEqual(set(tool), {'name', 'description', 'inputSchema'})
            old = client.call(6, 'summit_status')
            self.assertNotIn('structuredContent', old)
            self.assertEqual(json.loads(_text(old).split('\n', 1)[1])['document'], 'scan.pdf')

        InProcess(unrooted, answer=answer).run(script)
        self.assertEqual(unrooted.roots, [self.root.resolve()])

    def test_progress_and_cancellation_stop_the_work(self):
        self.ok('open_document', path=str(self.make_pdf()))

        def script(client):
            client.request(1, 'initialize', {'protocolVersion': '2025-11-25', 'capabilities': {}})
            client.start(2, 'tools/call', {'name': 'extract', 'arguments': {'pack': 'generic'},
                                           '_meta': {'progressToken': 'scan'}})
            client.wait_for(lambda: any(note['params'].get('progressToken') == 'scan'
                                        for note in client.notifications if note['method'] == 'notifications/progress'))
            progress = [note['params'] for note in client.notifications if note['method'] == 'notifications/progress']
            self.assertTrue(progress[0]['message'])
            client.notify('notifications/cancelled', {'requestId': 2, 'reason': 'Stop'})
            self.assertEqual(client.request(3, 'ping')['result'], {})
            status = client.call(4, 'summit_status')['structuredContent']
            self.assertEqual((status['busy'], status['jobs'][-1]['state']), (False, 'cancelled'))
            self.assertNotIn(2, client.replies)  # a cancelled request gets no reply

        with patch('pdftotable.extract_in_subprocess', _endless), patch.object(mcp_server, 'PROGRESS_SECONDS', 0.1):
            InProcess(self.session).run(script)
        self.assertFalse(self.session.window.rows)  # the stopped extraction replaced nothing

    def test_long_calls_return_jobs_to_wait_for(self):
        self.ok('open_document', path=str(self.make_pdf()))

        def script(client):
            client.request(1, 'initialize', {'protocolVersion': '2025-11-25', 'capabilities': {}})
            started = client.call(2, 'extract', pack='generic', recognition='whole')['structuredContent']
            self.assertEqual(started['job']['state'], 'running')
            done = client.call(3, 'wait_for_job', job=started['job']['id'], timeout=600)['structuredContent']
            while done['job']['state'] == 'running':
                done = client.call(4, 'wait_for_job', job=started['job']['id'], timeout=600)['structuredContent']
            self.assertEqual(done['job']['state'], 'done')
            self.assertTrue(done['tables'])

        InProcess(self.session, call_seconds=0).run(script)

    def test_replacing_a_file_asks_the_person(self):
        self.ok('open_document', path=str(self.write_csv()))
        target = self.root / 'out.json'
        target.write_text('{}', encoding='utf-8')
        answers = iter([{'action': 'accept', 'content': {'replace': True}}, {'action': 'decline'}])

        def script(client):
            client.request(1, 'initialize', {'protocolVersion': '2025-11-25',
                                             'capabilities': {'elicitation': {'form': {}}}})
            replaced = client.call(2, 'export', format='json', path='out.json', overwrite=True)
            self.assertFalse(replaced['isError'], _text(replaced))
            asked = client.server_requests[-1]
            self.assertEqual(asked['method'], 'elicitation/create')
            self.assertIn('out.json', asked['params']['message'])
            kept = client.call(3, 'export', format='json', path='out.json', overwrite=True)
            self.assertIn('chose to keep out.json', _text(kept))
            client.request(4, 'initialize', {'protocolVersion': '2025-11-25', 'capabilities': {}})
            refused = client.call(5, 'export', format='json', path='out.json', overwrite=True)
            self.assertIn('--overwrite', _text(refused))

        InProcess(self.session, answer=lambda _request: next(answers)).run(script)
        self.assertNotEqual(target.read_text(encoding='utf-8'), '{}')

    def test_a_window_session_ends_when_its_window_closes(self):
        from PyQt6.QtCore import QTimer
        import prompter
        shown = self.make_session(visible=True, prompts='calls')
        self.assertIsNot(prompter.active(), shown.automation)  # a person may use the window between calls
        closed = []

        def script(client):
            client.request(1, 'initialize', {'protocolVersion': '2025-11-25', 'capabilities': {}})
            self.assertFalse(client.call(2, 'summit_status')['isError'])
            closed.append(True)
            with self.assertRaisesRegex(AssertionError, 'closed its output'):
                client.wait_for(lambda: False, 30)

        def close_when_done():
            if closed:
                shown.window.close()
            else:
                QTimer.singleShot(50, close_when_done)
        QTimer.singleShot(50, close_when_done)
        InProcess(shown, window=True).run(script)
        self.assertFalse(shown.window.isVisible())


if __name__ == '__main__':
    unittest.main()
