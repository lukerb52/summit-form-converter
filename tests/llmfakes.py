"""Language models for tests, without the network.

``ScriptedProvider`` answers from a script: replies, plain strings (a final answer),
exceptions to raise, or functions of the request. ``FakeServer`` is an HTTP server on
127.0.0.1 that answers each request from a queue of canned responses and records
what it received, so the adapters' real HTTP, streaming, retry and cancel code runs.
"""
import copy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import time

import llm_providers as llm


def call(name, call_id=None, **arguments):
    """A reply that calls one tool."""
    return llm.Reply('', [llm.ToolCall(call_id or f'call_{name}', name, arguments)], 'tools')


def calls(*pairs):
    """A reply that calls several tools: calls(('read_sheet', {}), ('list_checks', {}))."""
    return llm.Reply('', [llm.ToolCall(f'call_{n}', name, dict(arguments)) for n, (name, arguments) in
                          enumerate(pairs, 1)], 'tools')


class ScriptedProvider(llm.Provider):
    adapter = 'scripted'

    def __init__(self, script, *, model='scripted-model', preset='openai', context=200_000, images=True,
                 usage=None):
        super().__init__(preset, model, base_url='http://localhost:9/v1', context=context, images=images)
        self.script = list(script)
        self.requests = []
        self.usage_each = usage

    def _complete(self, system, messages, tools, max_tokens, on_text, cancel):
        request = {'system': system, 'messages': copy.deepcopy(messages), 'tools': [tool['name'] for tool in tools]}
        self.requests.append(request)
        step = self.script.pop(0) if self.script else 'Done.'
        if callable(step) and not isinstance(step, llm.Reply):
            step = step(request)
        if isinstance(step, BaseException):
            raise step
        if isinstance(step, str):
            step = llm.Reply(step)
        step = copy.deepcopy(step)
        if self.usage_each is not None:
            step.usage = llm.Usage(*self.usage_each)
        if step.text:
            on_text(step.text)
        return step


def sse(*events, done=False):
    """Chunks of a server-sent event stream: dicts (data only) or (event, dict) pairs."""
    chunks = []
    for event in events:
        name, data = event if isinstance(event, tuple) else (None, event)
        chunks.append(((f'event: {name}\n' if name else '') + f'data: {json.dumps(data)}\n\n').encode())
    if done:
        chunks.append(b'data: [DONE]\n\n')
    return chunks


def ndjson(*lines):
    return [(json.dumps(line) + '\n').encode() for line in lines]


class FakeServer:
    """Canned HTTP answers on 127.0.0.1. ``add`` queues one response; a float among
    ``chunks`` is a pause in seconds before the next chunk. A recorded request keeps
    its body as JSON (``body``, None when it is not JSON) and as text (``raw``)."""

    def __init__(self):
        self.responses = []
        self.requests = []
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), self._handler())
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self):
        return f'http://127.0.0.1:{self.httpd.server_address[1]}'

    def add(self, chunks=(), *, status=200, content_type='text/event-stream', headers=None):
        if isinstance(chunks, (bytes, str)):
            chunks = [chunks.encode() if isinstance(chunks, str) else chunks]
        self.responses.append((status, content_type, dict(headers or {}), list(chunks)))

    def add_json(self, value, *, status=200, headers=None):
        self.add(json.dumps(value).encode(), status=status, content_type='application/json', headers=headers)

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def _handler(self):
        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *_args):
                pass

            def _serve(self):
                length = int(self.headers.get('Content-Length') or 0)
                raw = self.rfile.read(length) if length else b''
                try:  # a form-encoded body (OAuth) is kept as it came
                    body = json.loads(raw) if raw else None
                except ValueError:
                    body = None
                server.requests.append({'method': self.command, 'path': self.path,
                                        'headers': {key.lower(): value for key, value in self.headers.items()},
                                        'body': body, 'raw': raw.decode('utf-8', 'replace')})
                if server.responses:
                    status, content_type, headers, chunks = server.responses.pop(0)
                else:
                    status, content_type, headers, chunks = 500, 'application/json', {}, [b'{"error": "no answer"}']
                try:
                    self.send_response(status)
                    self.send_header('Content-Type', content_type)
                    self.send_header('Transfer-Encoding', 'chunked')
                    for key, value in headers.items():
                        self.send_header(key, value)
                    self.end_headers()
                    for chunk in chunks:
                        if isinstance(chunk, float):
                            time.sleep(chunk)
                            continue
                        self.wfile.write(f'{len(chunk):x}\r\n'.encode() + chunk + b'\r\n')
                        self.wfile.flush()
                    self.wfile.write(b'0\r\n\r\n')
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    self.close_connection = True

            do_GET = do_POST = _serve

        return Handler
