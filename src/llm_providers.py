"""Language models for Summit's assistant, on the standard library alone.

Summit keeps one message format and speaks each wire protocol through an adapter:

  openai     POST {base}/chat/completions with tools, streamed (SSE): OpenAI and every
             OpenAI-compatible server (Azure OpenAI, Gemini, OpenRouter, Groq, Mistral,
             DeepSeek, xAI, Together; LM Studio, llama.cpp with --jinja, vLLM, LocalAI,
             Jan, Ollama's /v1).
  anthropic  POST {base}/v1/messages with tool_use and tool_result blocks, streamed (SSE).
  codex      POST {base}/responses (OpenAI's Responses API) on ChatGPT's Codex backend,
             streamed (SSE): what a "Sign in with ChatGPT" token can call.
  ollama     POST {base}/api/chat with tools, streamed (NDJSON). Native, so Summit sets
             the context window (options.num_ctx): Ollama's default is too small for the
             tool definitions plus a sheet, and /v1 cannot change it per request.
  json-text  ``JsonText`` wraps any of them for a model without tool calling: the tools
             are described in the system prompt, the model answers with one JSON action a
             reply, parsed leniently, with one repair retry.

Messages are plain dicts, so a transcript is JSON:

  {'role': 'user', 'content': [part, ...]}
  {'role': 'assistant', 'content': [text part, ...], 'tool_calls': [{'id', 'name', 'arguments'}]}
  {'role': 'tool', 'results': [{'id', 'name', 'content': [part, ...], 'error': bool}]}

A part is ``{'type': 'text', 'text': ...}`` or ``{'type': 'image', 'mime': ..., 'data':
base64}`` (``image`` also records its size, for token estimates). A part with
``'cache': True`` ends a prefix worth caching (an Anthropic ``cache_control``
breakpoint, after the pages); the last message always gets one too, so each step
of a run reads the conversation so far from the cache. OpenAI caches prefixes by
itself and Ollama keeps its context, so a stable prefix is all they need.

Presets (``PRESETS``) fill the base URL, how the key is sent, the key's environment
variables, the context window and the page-image size; ``custom`` takes any
OpenAI-compatible URL. ``Test connection`` (``test_connection``) checks that the
server answers, whether the model really calls tools (native, or json-text) and
whether it reads images; the result is remembered per model (``models_file``).

Keys come from environment variables (OPENAI_API_KEY, ANTHROPIC_API_KEY, ...), the
OS keychain through the optional ``keyring`` package, or are kept for the session
only. They are never written to settings, projects, logs or transcripts, and error
messages are scrubbed of them.

A provider that offers it can be used by **signing in** instead (``OAUTH``,
``start_sign_in``): Summit opens the provider's page in the browser, takes the code
back on a loopback address (or by paste), and keeps the token the same way it keeps a
key -- the session, or the OS keychain. Tokens refresh themselves and are scrubbed
from errors like keys. A subscription sign-in belongs to the person, so Summit never
signs in on its own and never shares a token between providers.

HTTP is urllib with the system's proxy settings (never for this machine's own
servers), TLS checked against certifi's CA file when it is installed (so the
portable Linux build works on other distributions), retries with backoff on 429
and 5xx that honour Retry-After, timeouts, and ``stop()``, which closes the stream.
"""
from __future__ import annotations

import ast
import base64
from dataclasses import dataclass, field
import hashlib
import http.server
import ipaddress
import json
import os
from pathlib import Path
import random
import re
import secrets
import socket
import ssl
import struct
import threading
import time
import webbrowser
from urllib import error as urlerror, request as urlrequest
from urllib.parse import parse_qs, quote, urlencode, urlsplit, urlunsplit
import zlib

ANTHROPIC_VERSION = '2023-06-01'
KEYRING_SERVICE = 'Summit Form Converter'
TOOL_CALLS = ('auto', 'native', 'json-text')
RETRY_STATUSES = frozenset({408, 409, 429, 500, 502, 503, 504, 529})
MAX_RETRY_WAIT = 120
IMAGE_LEFT_OUT = '[An image was left out: this model does not take images.]'
# What a cloud provider receives, for the consent the user gives before the first request.
CLOUD_SENDS = ('images and text of the pages Summit reads (never the PDF file itself)',
               'the tables, sheet names and review notes',
               'pack names and why a pack matched or not',
               'the example you give a guided conversion (its pages, text or tables)',
               'your task and your messages')


# -- presets ----------------------------------------------------------------------------

@dataclass(frozen=True)
class Preset:
    """A provider Summit knows: its wire protocol, its address, its key and its limits."""
    id: str
    name: str
    adapter: str                 # openai, anthropic or ollama
    base_url: str = ''           # '' when the user gives it (Azure, custom)
    key_env: tuple = ()          # environment variables that may hold its key
    needs_key: bool = True
    auth: str = 'bearer'         # how a key is sent: bearer, x-api-key (Anthropic) or api-key (Azure)
    context: int = 128_000       # context window assumed for its models, in tokens
    image_long_edge: int = 1568  # attached pages are rendered to fit these
    image_pixels: int = 1_150_000
    stream_usage: bool = False   # openai: ask for token counts at the end of the stream
    max_tokens_field: str = 'max_tokens'


def _presets(*presets):
    return {preset.id: preset for preset in presets}


_LOCAL = {'needs_key': False, 'context': 32_768}
PRESETS = _presets(
    Preset('openai', 'OpenAI', 'openai', 'https://api.openai.com/v1', ('OPENAI_API_KEY',),
           stream_usage=True, max_tokens_field='max_completion_tokens'),
    Preset('anthropic', 'Anthropic (Claude)', 'anthropic', 'https://api.anthropic.com', ('ANTHROPIC_API_KEY',),
           auth='x-api-key', context=200_000),
    Preset('ollama', 'Ollama', 'ollama', 'http://localhost:11434', ('OLLAMA_API_KEY',), **_LOCAL),
    Preset('openrouter', 'OpenRouter', 'openai', 'https://openrouter.ai/api/v1', ('OPENROUTER_API_KEY',),
           stream_usage=True),
    Preset('gemini', 'Google Gemini', 'openai', 'https://generativelanguage.googleapis.com/v1beta/openai',
           ('GEMINI_API_KEY', 'GOOGLE_API_KEY'), context=1_000_000),
    Preset('groq', 'Groq', 'openai', 'https://api.groq.com/openai/v1', ('GROQ_API_KEY',)),
    Preset('mistral', 'Mistral', 'openai', 'https://api.mistral.ai/v1', ('MISTRAL_API_KEY',)),
    Preset('deepseek', 'DeepSeek', 'openai', 'https://api.deepseek.com/v1', ('DEEPSEEK_API_KEY',), context=64_000),
    Preset('xai', 'xAI (Grok)', 'openai', 'https://api.x.ai/v1', ('XAI_API_KEY',)),
    Preset('together', 'Together AI', 'openai', 'https://api.together.xyz/v1', ('TOGETHER_API_KEY',)),
    # Azure: https://NAME.openai.azure.com/openai/v1, or .../openai/deployments/DEPLOYMENT?api-version=...
    Preset('azure', 'Azure OpenAI', 'openai', '', ('AZURE_OPENAI_API_KEY',), auth='api-key'),
    Preset('lmstudio', 'LM Studio', 'openai', 'http://localhost:1234/v1', **_LOCAL),
    Preset('llamacpp', 'llama.cpp server', 'openai', 'http://localhost:8080/v1', **_LOCAL),
    Preset('vllm', 'vLLM', 'openai', 'http://localhost:8000/v1', **_LOCAL),
    Preset('localai', 'LocalAI', 'openai', 'http://localhost:8080/v1', **_LOCAL),
    Preset('jan', 'Jan', 'openai', 'http://localhost:1337/v1', **_LOCAL),
    Preset('custom', 'Custom (OpenAI-compatible)', 'openai', '', ('SUMMIT_AI_API_KEY',), **_LOCAL),
)


def _default_base(preset, env=None):
    """The preset's base URL; Ollama's follows OLLAMA_HOST, as the ollama command does."""
    env = os.environ if env is None else env
    host = env.get('OLLAMA_HOST', '').strip() if preset.id == 'ollama' else ''
    if not host:
        return preset.base_url
    if '://' not in host:
        host = 'http://' + host
    parts = urlsplit(host)
    name = parts.hostname or 'localhost'
    if name in ('0.0.0.0', '::'):  # the address the server listens on: reach it here
        name = 'localhost'
    name = f'[{name}]' if ':' in name else name
    return f'{parts.scheme}://{name}:{parts.port or 11434}'


def locality(url):
    """Where ``url`` sends data: 'local' (this machine), 'network' (a private network)
    or 'cloud' (anywhere else). Only 'local' keeps everything on the machine."""
    host = (urlsplit(url).hostname or '').casefold().rstrip('.')
    if not host:
        return 'cloud'
    if host == 'localhost' or host.endswith('.localhost'):
        return 'local'
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        private = '.' not in host or host.endswith(('.local', '.lan', '.home.arpa', '.internal', '.intranet'))
        return 'network' if private else 'cloud'
    if address.is_loopback or address.is_unspecified:
        return 'local'
    return 'cloud' if address.is_global else 'network'


# -- keys -------------------------------------------------------------------------------

_session_keys: dict[str, str] = {}


def _keyring():
    try:
        import keyring
    except Exception:  # not installed, or no usable backend
        return None
    return keyring


def find_key(preset_id, env=None):
    """(key, where it came from) for a preset, or (None, '')."""
    env = os.environ if env is None else env
    preset = PRESETS.get(preset_id)
    for name in preset.key_env if preset else ():
        value = env.get(name, '').strip()
        if value:
            return value, f'${name}'
    if _session_keys.get(preset_id):
        return _session_keys[preset_id], 'this session'
    ring = _keyring()
    if ring is not None:
        try:
            value = ring.get_password(KEYRING_SERVICE, preset_id)
        except Exception:
            value = None
        if value:
            return value, 'the system keychain'
    return None, ''


def store_key(preset_id, key, *, keychain=False):
    """Keep ``key`` for this session only, or in the system keychain. Returns where it went."""
    key = (key or '').strip()
    if not key:
        raise ProviderError('The key is empty.', kind='config')
    if keychain:
        ring = _keyring()
        if ring is None:
            raise ProviderError('Keeping a key in the system keychain needs the Python package "keyring". '
                                'Set the key in an environment variable instead.', kind='config')
        try:
            ring.set_password(KEYRING_SERVICE, preset_id, key)
        except Exception as error:
            raise ProviderError(f'The system keychain refused the key: {type(error).__name__}.',
                                kind='config') from None
        return 'the system keychain'
    _session_keys[preset_id] = key
    return 'this session'


def forget_key(preset_id):
    """Drop the session's key and the keychain's for ``preset_id``."""
    _session_keys.pop(preset_id, None)
    ring = _keyring()
    if ring is not None:
        try:
            ring.delete_password(KEYRING_SERVICE, preset_id)
        except Exception:
            pass


# -- signing in -------------------------------------------------------------------------

@dataclass(frozen=True)
class OAuth:
    """How a provider lets a person sign in instead of pasting a key.

    The flow is OAuth 2.0 with PKCE and no client secret, as a desktop app must use:
    Summit opens ``authorize_url`` in the browser, the provider gives the code back
    (to a loopback address Summit is listening on, or on a page to paste), and Summit
    swaps it for a token at ``token_url``. ``headers`` are what a signed-in request
    needs beyond the bearer token, and ``base_url`` is the address those requests go
    to when it differs from the key's.

    ``redirect_uri`` is a redirect the provider registered itself (Claude's code page).
    When it is set there is no loopback server and no free port to find: the person
    copies the ``code#state`` the page shows and pastes it back.
    """

    preset: str
    name: str                      # what the button says
    client_id: str
    authorize_url: str
    token_url: str
    scopes: tuple = ()
    port: int = 0                  # the provider's registered redirect port; 0: any free one
    path: str = '/callback'
    redirect_uri: str = ''         # the provider's own redirect page; '': listen on loopback
    headers: dict = field(default_factory=dict)
    base_url: str = ''
    account_header: str = ''       # a header carrying the account the token belongs to
    json_body: bool = False        # the token endpoint takes JSON, not a form
    paste: bool = False            # the provider can show a code to paste instead
    system_prefix: str = ''        # a line a signed-in request's system prompt must open with
    note: str = ''                 # what a person should know before signing in
    works: bool = True             # False: the sign-in exists but Summit cannot use it yet
    authorize_extra: dict = field(default_factory=dict)  # more query parameters for the authorize page
    adapter: str = ''              # the wire protocol a signed-in request speaks, when not the key's

    @property
    def redirect(self):
        return self.redirect_uri or f'http://localhost:{self.port}{self.path}'

    @property
    def listens(self):
        """Whether the code comes back to a loopback server (else it is pasted)."""
        return not self.redirect_uri


# The line Claude requires a signed-in request's system prompt to open with: the
# subscription sign-in is Claude Code's, and its edge refuses a request that does
# not identify itself as that client.
CLAUDE_CODE_LINE = "You are Claude Code, Anthropic's official CLI for Claude."

# A subscription sign-in is the person's own, used through their own browser. Summit
# only offers what it can then actually talk to: Claude's sign-in gives a token for
# the Messages API, which is the API Summit speaks. ChatGPT's gives a token for the
# Codex backend (the Responses API), which Summit does not speak yet, so it is listed
# and refused rather than half-working.
#
# Claude's own numbers (client id, both URLs, the registered code page and the scopes)
# are the ones a working client uses — taken from xibe (MIT, github.com/xibe-ai/xibe,
# include/xibe/provider/anthropic/oauth.hpp and src/io/auth.cpp). Changing any of them
# breaks the flow: claude.ai only redirects to redirects it knows, and the loopback
# address a key-style client would use is not one of them.
OAUTH = {
    'anthropic': OAuth(
        'anthropic', 'Sign in with Claude (Pro or Max)',
        client_id='9d1c250a-e61b-44d9-88ed-5944d1962f5e',
        authorize_url='https://claude.ai/oauth/authorize',
        token_url='https://platform.claude.com/v1/oauth/token',
        redirect_uri='https://platform.claude.com/oauth/code/callback',
        scopes=('user:profile', 'user:inference', 'user:sessions:claude_code',
                'user:mcp_servers', 'user:file_upload'),
        paste=True,
        headers={'anthropic-beta': 'oauth-2025-04-20'},
        system_prefix=CLAUDE_CODE_LINE,
        note='Signs in to your own Claude subscription in your browser. Claude shows you '
             'a code to paste back into Summit; Summit keeps the token like a key (this '
             'session, or the system keychain) and never sees your password. Check your '
             'plan\'s terms before using it for work.'),
    'openai': OAuth(
        'openai', 'Sign in with ChatGPT',
        client_id='app_EMoamEEZ73f0CkXaXp7hrann',
        authorize_url='https://auth.openai.com/oauth/authorize',
        token_url='https://auth.openai.com/oauth/token',
        scopes=('openid', 'profile', 'email', 'offline_access'),
        port=1455, path='/auth/callback',
        base_url='https://chatgpt.com/backend-api/codex', account_header='chatgpt-account-id',
        # What the Codex CLI sends (github.com/openai/codex, codex-rs/login/src/server.rs
        # and auth/default_client.rs): the account id comes inside the id token, and the
        # backend only serves the client it knows as the originator.
        authorize_extra={'id_token_add_organizations': 'true', 'codex_cli_simplified_flow': 'true',
                         'originator': 'codex_cli_rs'},
        headers={'originator': 'codex_cli_rs'},
        adapter='codex',
        note='Signs in to your own ChatGPT plan (Plus, Pro, Business, Edu or Enterprise) in '
             'your browser, the way the Codex CLI does; the browser comes back to Summit by '
             'itself. Summit keeps the token like a key and never sees your password. Use '
             'counts against your plan\'s Codex limits. Check your plan\'s terms before using '
             'it for work.'),
}


def oauth_for(preset_id):
    """The sign-in a provider offers, or None."""
    return OAUTH.get(preset_id)


def signs_in(preset_id):
    """True when Summit can both sign in to this provider and use the result."""
    chosen = OAUTH.get(preset_id)
    return bool(chosen and chosen.works)


def sign_ins():
    """Every sign-in Summit can offer a person, in the order they are listed.

    This is what the settings dialog puts in front of a regular user: a provider is
    here only when signing in to it actually drives Summit (``works``).
    """
    return [chosen for chosen in OAUTH.values() if chosen.works]


_session_tokens: dict[str, dict] = {}
TOKEN_SERVICE = f'{KEYRING_SERVICE} (sign-in)'
KEPT_IN_FILE = 'a file only you can read'


def tokens_file():
    """Where a sign-in is kept when this machine has no system keychain.

    `keyring` is optional and often missing (it needs a desktop secret service), and
    losing the sign-in at every restart is worse than keeping it the way Claude's own
    tools do: one file in Summit's own folder, readable by this user alone. It is never
    the settings file, a project or a log — hard rule 2 still holds.
    """
    override = os.environ.get('SUMMIT_AI_TOKENS_FILE')
    return Path(override) if override else models_file().with_name('ai-sign-in.json')


def _file_tokens():
    try:
        kept = json.loads(tokens_file().read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return kept if isinstance(kept, dict) else {}


def _write_file_tokens(kept):
    """Write the sign-in file so only this user can read it, or say why not."""
    path = tokens_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix('.tmp')
        temporary.write_text(json.dumps(kept), encoding='utf-8')
        try:
            os.chmod(temporary, 0o600)       # before it takes the real name
        except OSError:
            pass                             # Windows: the user's own folder already is private
        os.replace(temporary, path)
    except OSError as error:
        raise ProviderError(f'Summit could not keep the sign-in in {path}: '
                            f'{error.strerror or error}.', kind='config') from None


def _kept_tokens(preset_id):
    """(tokens, where) from the places a sign-in outlives this run, or (None, '')."""
    ring = _keyring()
    if ring is not None:
        try:
            kept = ring.get_password(TOKEN_SERVICE, preset_id)
        except Exception:
            kept = None
        if kept:
            try:
                return json.loads(kept), 'the system keychain'
            except ValueError:
                pass
    kept = _file_tokens().get(preset_id)
    if isinstance(kept, dict) and kept.get('access_token'):
        return dict(kept), KEPT_IN_FILE
    return None, ''


def find_tokens(preset_id):
    """(tokens, where they came from) for a provider, or (None, '').

    The session's copy is the live one (a refresh lands there first), but *where* is
    the durable home when there is one — a person who ticked **Stay signed in** must
    be told it will last, not that it is only in memory.
    """
    kept, where = _kept_tokens(preset_id)
    session = _session_tokens.get(preset_id)
    if session:
        return dict(session), where or 'this session'
    return (dict(kept), where) if kept else (None, '')


def store_tokens(preset_id, tokens, *, keychain=False):
    """Keep a sign-in for this session, or past it. Returns where it went.

    ``keychain`` is “stay signed in”: the system keychain when this machine has one,
    otherwise `tokens_file`. Either way it is also held for this session, so the
    keychain is not asked again and again during one run.
    """
    if not (tokens or {}).get('access_token'):
        raise ProviderError('That sign-in returned no token.', kind='auth')
    if keychain:
        ring = _keyring()
        if ring is not None:
            try:
                ring.set_password(TOKEN_SERVICE, preset_id, json.dumps(tokens))
            except Exception as error:
                raise ProviderError(f'The system keychain refused the sign-in: {type(error).__name__}.',
                                    kind='config') from None
            _session_tokens[preset_id] = dict(tokens)
            return 'the system keychain'
        kept = _file_tokens()
        kept[preset_id] = dict(tokens)
        _write_file_tokens(kept)
        _session_tokens[preset_id] = dict(tokens)
        return KEPT_IN_FILE
    _session_tokens[preset_id] = dict(tokens)
    return 'this session'


def forget_tokens(preset_id):
    """Sign out: drop the session's tokens, the keychain's and the file's."""
    _session_tokens.pop(preset_id, None)
    ring = _keyring()
    if ring is not None:
        try:
            ring.delete_password(TOKEN_SERVICE, preset_id)
        except Exception:
            pass
    kept = _file_tokens()
    if kept.pop(preset_id, None) is not None:
        try:
            _write_file_tokens(kept)
        except ProviderError:
            pass


def signed_in(preset_id):
    """What a person is told about their sign-in: who it is for, where it is kept, when
    it runs out. Never the token itself."""
    tokens, where = find_tokens(preset_id)
    if not tokens:
        return {}
    left = int(tokens.get('expires_at', 0) - time.time()) if tokens.get('expires_at') else None
    return {'provider': preset_id, 'where': where, 'account': tokens.get('account') or '',
            'scopes': tokens.get('scope', ''), 'expires_in': left,
            'refreshes': bool(tokens.get('refresh_token'))}


def signed_in_where():
    """Where sign-ins are kept now: 'the system keychain' or `KEPT_IN_FILE` when one
    survives closing Summit, 'this session' when one is only in memory, or '' when
    nobody is signed in. This answers the **Stay signed in** box.
    """
    session = ''
    for preset_id in OAUTH:
        where = _kept_tokens(preset_id)[1]
        if where:
            return where
        if _session_tokens.get(preset_id):
            session = 'this session'
    return session


def _pkce():
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(64)).decode().rstrip('=')
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).decode().rstrip('=')


class _Callback(http.server.BaseHTTPRequestHandler):
    """The one page the provider's redirect lands on."""

    def log_message(self, *_args):
        pass

    def do_GET(self):
        parts = urlsplit(self.path)
        query = parse_qs(parts.query)
        self.server.answer = {key: value[0] for key, value in query.items()}
        ok = 'code' in self.server.answer
        body = ('<h2>Summit is signed in.</h2><p>You can close this tab and go back to Summit.</p>'
                if ok else '<h2>Summit was not signed in.</h2><p>'
                f'{self.server.answer.get("error_description") or self.server.answer.get("error", "No code came back.")}'
                '</p>')
        page = ('<!doctype html><meta charset="utf-8"><title>Summit</title>'
                '<body style="font-family:system-ui;margin:3rem">' + body + '</body>').encode()
        self.send_response(200 if ok else 400)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(page)))
        self.end_headers()
        self.wfile.write(page)


class SignIn:
    """One sign-in attempt: the page to open, then the token it comes back with.

    ``url`` is what the person's browser opens. ``wait`` blocks until the provider
    calls back (or the person pastes a code with ``finish``), and returns what
    ``signed_in`` reports. ``cancel`` stops waiting; nothing is kept until it works.
    """

    def __init__(self, oauth, *, keychain=False, open_browser=True, port=None, listen=None,
                 timeout=300):
        self.oauth = oauth
        self.keychain = keychain
        self.timeout = timeout
        self.verifier, challenge = _pkce()
        self.state = secrets.token_urlsafe(24)
        self._server = None
        self._thread = None
        self._stop = threading.Event()
        self.redirect = oauth.redirect
        if oauth.listens if listen is None else listen:
            # 0 asks the machine for a free port; a provider that registered an exact
            # redirect gives its own, and the code only comes back to that one.
            self._listen(oauth.port if port is None else port)
        # The order a working client sends them in, and `code=true` so the provider
        # also shows the code on its page for a machine with no browser of its own.
        parameters = {'response_type': 'code', 'client_id': oauth.client_id,
                      'redirect_uri': self.redirect}
        if oauth.scopes:
            parameters['scope'] = ' '.join(oauth.scopes)
        parameters['state'] = self.state
        parameters['code_challenge'] = challenge
        parameters['code_challenge_method'] = 'S256'
        parameters.update(oauth.authorize_extra)
        if oauth.paste:
            parameters['code'] = 'true'
        # %20 for the spaces between scopes, not '+': that is what a working client
        # sends, and claude.ai matches the redirect and scopes it was given exactly.
        self.url = f'{oauth.authorize_url}?{urlencode(parameters, quote_via=quote)}'
        if open_browser:
            self.open()

    @property
    def listens(self):
        """True when the code comes back by itself; False when the person pastes it."""
        return self._server is not None

    # -- the browser ------------------------------------------------------------------

    def open(self):
        """Open the provider's page; False when this machine has no browser to open it."""
        try:
            return bool(webbrowser.open(self.url))
        except Exception:
            return False

    def _listen(self, port):
        try:
            self._server = http.server.HTTPServer(('127.0.0.1', port), _Callback)
        except OSError as error:
            raise ProviderError(
                f'Summit could not listen on localhost:{port} for the sign-in ({error.strerror or error}). '
                'Close whatever is using that port, or sign in with a pasted code.', kind='config') from None
        self._server.answer = None
        self._server.timeout = 0.2          # so the thread notices cancel()
        self.redirect = f'http://localhost:{self._server.server_address[1]}{self.oauth.path}'
        self._thread = threading.Thread(target=self._serve, name='summit-oauth', daemon=True)
        self._thread.start()

    def _serve(self):
        while not self._stop.is_set():
            server = self._server
            if server is None or server.answer is not None:
                return
            try:
                server.handle_request()
            except Exception:
                return                      # the socket closed under us: the sign-in ended

    def cancel(self):
        self._stop.set()
        self._close()

    def _close(self):
        if self._server is not None:
            try:
                self._server.server_close()
            except Exception:
                pass
            self._server = None

    # -- the result -------------------------------------------------------------------

    def answer(self):
        """What the browser sent back, or None while nothing has arrived."""
        return getattr(self._server, 'answer', None) if self._server is not None else None

    def wait(self, timeout=None):
        """Block until the provider calls back, then keep the token."""
        deadline = time.time() + (self.timeout if timeout is None else timeout)
        while time.time() < deadline:
            if self._stop.is_set():
                raise Cancelled('The sign-in was stopped.')
            answer = self.answer()
            if answer is not None:
                return self._from(answer)
            time.sleep(0.05)
        self.cancel()
        raise ProviderError('The sign-in timed out: the browser never came back.', kind='auth')

    def finish(self, code):
        """Hand over a code the provider showed instead of calling back (``code#state``).

        Claude's page shows ``code#state``; the state half is what proves the code
        belongs to this sign-in, so a code pasted without it is refused rather than
        exchanged without the check.
        """
        code = (code or '').strip()
        if not code:
            raise ProviderError('Paste the code the provider showed you.', kind='auth')
        value, hash_, state = code.partition('#')
        if not hash_ or not state.strip():
            raise ProviderError('That code is missing its #state part. Copy the whole code '
                                'from the page and paste it again.', kind='auth')
        return self._from({'code': value.strip(), 'state': state.strip()})

    def _from(self, answer):
        self._close()
        if answer.get('error'):
            raise ProviderError(f'{self.oauth.name} refused: '
                                f'{answer.get("error_description") or answer["error"]}.', kind='auth')
        if not answer.get('code'):
            raise ProviderError('The provider sent no code back.', kind='auth')
        if answer.get('state') and answer['state'] != self.state:
            # A code for somebody else's request: never exchange it.
            raise ProviderError('The sign-in came back for a different request and was refused.',
                                kind='auth')
        tokens = _exchange(self.oauth, {'grant_type': 'authorization_code', 'code': answer['code'],
                                        'redirect_uri': self.redirect, 'code_verifier': self.verifier,
                                        'state': self.state})
        store_tokens(self.oauth.preset, tokens, keychain=self.keychain)
        return signed_in(self.oauth.preset)


def start_sign_in(preset_id, **options):
    """Begin signing in to ``preset_id``; the caller opens ``SignIn.url`` and waits."""
    chosen = OAUTH.get(preset_id)
    if chosen is None:
        offered = ', '.join(name for name, entry in OAUTH.items() if entry.works) or 'none'
        raise ProviderError(f'{PRESETS[preset_id].name if preset_id in PRESETS else preset_id} has no '
                            f'sign-in; use an API key. Signing in works with: {offered}.', kind='config')
    if not chosen.works:
        raise ProviderError(chosen.note, kind='config')
    return SignIn(chosen, **options)


def _exchange(oauth, body):
    """Swap a code or a refresh token for an access token."""
    body = {'client_id': oauth.client_id, **body}
    http_ = Http(timeout=60, retries=2)
    if oauth.json_body:
        answer = http_.json('POST', oauth.token_url, {'Content-Type': 'application/json'}, body)
    else:
        answer = http_.json('POST', oauth.token_url,
                            {'Content-Type': 'application/x-www-form-urlencoded'},
                            urlencode(body).encode())
    if not isinstance(answer, dict) or not answer.get('access_token'):
        raise ProviderError('The provider did not return an access token.', kind='auth')
    tokens = {'access_token': answer['access_token'],
              'refresh_token': answer.get('refresh_token', body.get('refresh_token', '')),
              'scope': answer.get('scope', ' '.join(oauth.scopes)),
              'token_type': answer.get('token_type', 'Bearer')}
    if answer.get('expires_in'):
        try:
            tokens['expires_at'] = time.time() + float(answer['expires_in'])
        except (TypeError, ValueError):
            pass
    account = answer.get('account') or answer.get('organization') or {}
    if isinstance(account, dict):
        account = account.get('email_address') or account.get('name') or account.get('uuid') or ''
    # OpenAI says who signed in inside its tokens (JWTs): the e-mail, and the ChatGPT
    # account a Codex request must name (``account_header``).
    for claims in (_jwt_claims(answer.get('id_token')), _jwt_claims(answer['access_token'])):
        chatgpt = claims.get('https://api.openai.com/auth') or {}
        if isinstance(chatgpt, dict) and chatgpt.get('chatgpt_account_id') and 'account_id' not in tokens:
            tokens['account_id'] = str(chatgpt['chatgpt_account_id'])
        profile = claims.get('https://api.openai.com/profile') or {}
        account = account or claims.get('email') or (profile.get('email') if isinstance(profile, dict) else '')
    if account:
        tokens['account'] = str(account)
    return tokens


def _jwt_claims(token):
    """The claims of a JWT, unchecked (only to read who it belongs to), or {}."""
    try:
        payload = str(token or '').split('.')[1]
        value = json.loads(base64.urlsafe_b64decode(payload + '=' * (-len(payload) % 4)))
    except (IndexError, ValueError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


def access_token(preset_id, *, refresh=True):
    """The signed-in token for a provider, refreshed when it is about to run out.

    Returns '' when nobody is signed in, so a caller can fall back to a key.
    """
    tokens, _ = find_tokens(preset_id)
    if not tokens:
        return ''
    expires = tokens.get('expires_at')
    if refresh and expires and expires - 60 <= time.time():
        chosen = OAUTH.get(preset_id)
        if chosen is None or not tokens.get('refresh_token'):
            raise ProviderError(f'The sign-in for {preset_id} has run out. Sign in again.', kind='auth')
        fresh = _exchange(chosen, {'grant_type': 'refresh_token',
                                   'refresh_token': tokens['refresh_token']})
        fresh.setdefault('account', tokens.get('account', ''))
        if tokens.get('account_id'):
            fresh.setdefault('account_id', tokens['account_id'])
        _, where = find_tokens(preset_id)
        # A refreshed token goes back where the old one was kept, so staying signed in
        # survives the refresh as well as the restart.
        store_tokens(preset_id, fresh, keychain=where in ('the system keychain', KEPT_IN_FILE))
        return fresh['access_token']
    return tokens['access_token']


# -- messages and replies ---------------------------------------------------------------

def text(value, **extra):
    return {'type': 'text', 'text': str(value), **extra}


def image(data, mime='image/png', *, width=None, height=None):
    """An image part from bytes, or from a ``page_images.Picture``."""
    if hasattr(data, 'data') and hasattr(data, 'mime'):
        data, mime, width, height = data.data, data.mime, data.width, data.height
    part = {'type': 'image', 'mime': mime, 'data': base64.b64encode(data).decode('ascii')}
    if width and height:
        part.update(width=int(width), height=int(height))
    return part


def user(*parts):
    return {'role': 'user', 'content': [text(part) if isinstance(part, str) else part for part in parts]}


def parts_of(message):
    """Every part of a message (a tool message: all its results' parts)."""
    if message.get('role') == 'tool':
        return [part for result in message.get('results', ()) for part in result.get('content', ())]
    return list(message.get('content') or ())


def _joined(parts, sep='\n'):
    return sep.join(part['text'] for part in parts if part.get('type') == 'text' and part.get('text'))


def image_tokens(width=None, height=None):
    """About how many tokens an image costs (Anthropic's rule; OpenAI's tiles come close)."""
    if not width or not height:
        return 1600
    return max(85, int(width * height / 750))


def estimate_tokens(system='', messages=(), tools=()):
    """A rough token count (four characters a token, images by size), for budgets."""
    chars = len(system or '') + sum(len(json.dumps(tool, ensure_ascii=False)) for tool in tools)
    images = 0
    for message in messages:
        for part in parts_of(message):
            if part.get('type') == 'image':
                images += image_tokens(part.get('width'), part.get('height'))
            else:
                chars += len(part.get('text') or '')
        for call in message.get('tool_calls') or ():
            chars += len(json.dumps(call.get('arguments'), ensure_ascii=False)) + 20
    return chars // 4 + images


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict
    problem: str = ''  # why the arguments could not be read, when they could not

    def as_dict(self):
        return {'id': self.id, 'name': self.name, 'arguments': self.arguments}


@dataclass
class Usage:
    input: int = 0       # prompt tokens, including any read from a cache
    output: int = 0
    cached: int = 0      # prompt tokens read from a cache
    estimated: bool = False  # the server reported nothing: counted from characters

    def add(self, other):
        self.input += other.input
        self.output += other.output
        self.cached += other.cached
        self.estimated = self.estimated or other.estimated
        return self

    @property
    def total(self):
        return self.input + self.output

    def as_dict(self):
        result = {'input': self.input, 'output': self.output, 'cached': self.cached}
        if self.estimated:
            result['estimated'] = True
        return result


@dataclass
class Reply:
    text: str = ''
    tool_calls: list = field(default_factory=list)
    stop: str = 'end'    # end, tools, length, refused or other
    usage: Usage = field(default_factory=Usage)


# -- errors -----------------------------------------------------------------------------

class ProviderError(Exception):
    """A request to a model failed; the message says what to do about it.

    ``kind``: auth, quota, not_found, rate_limited, server, network, bad_request,
    no_tools (the model cannot call tools), no_images (it cannot take images),
    too_long (the conversation is over its context window), protocol, config or
    cancelled."""

    def __init__(self, message, *, kind='bad_request', status=None, retry_after=None):
        super().__init__(message)
        self.kind, self.status, self.retry_after = kind, status, retry_after


class Cancelled(ProviderError):
    def __init__(self, message='Stopped.'):
        super().__init__(message, kind='cancelled')


_NO_TOOLS = re.compile(r"(does ?n[o']?t|not|no|never) (yet )?support\w*( for)?( the)? (tool|function)"
                       r"|(tool|function)[ _-]?(call\w*|use)?s? (is |are )?(not |un)(supported|available|enabled|allowed)"
                       r"|unsupported[^.]{0,30}(tool|function)")
_NO_IMAGES = re.compile(r'image|vision|multimodal|image_url')
_IMAGE_REFUSED = re.compile(r"support|invalid content|not allowed|cannot|can't|unable|only text|text only|unknown")
_TOO_LONG = re.compile(r'context[ _-]?(length|window)|too long|maximum context|too many tokens|exceeds? the '
                       r'(maximum|max)|prompt is too long|input length')


def _classify(status, message):
    lowered = message.casefold()
    if status in (401, 403):
        return 'auth'
    if status == 429:
        return 'quota' if 'quota' in lowered or 'billing' in lowered or 'credit' in lowered else 'rate_limited'
    if status == 404:
        return 'no_tools' if _NO_TOOLS.search(lowered) else 'not_found'
    if status in RETRY_STATUSES or status >= 500:
        return 'server'
    if _NO_TOOLS.search(lowered):
        return 'no_tools'
    if _NO_IMAGES.search(lowered) and _IMAGE_REFUSED.search(lowered):
        return 'no_images'
    if _TOO_LONG.search(lowered):
        return 'too_long'
    return 'bad_request'


def _error_message(raw):
    """The human part of an error body (OpenAI, Anthropic, Ollama and Gemini shapes)."""
    try:
        data = json.loads(raw)
    except ValueError:
        return re.sub(r'\s+', ' ', raw).strip()[:300]
    if isinstance(data, list) and data:
        data = data[0]
    if isinstance(data, dict):
        error = data.get('error', data)
        if isinstance(error, dict):
            message = error.get('message') or error.get('msg') or error.get('detail') or error.get('type')
            return str(message or json.dumps(error)[:300])
        if error:
            # OAuth puts the code in `error` and the sentence in `error_description`
            # (RFC 6749 §5.2); a person needs the sentence, so say both.
            detail = data.get('error_description') or data.get('error_detail')
            return f'{error}: {detail}'[:300] if detail else str(error)[:300]
        return str(data.get('message') or data.get('detail') or json.dumps(data)[:300])
    return str(data)[:300]


def _retry_after(headers):
    if headers is None:
        return None
    milliseconds = headers.get('retry-after-ms')
    try:
        if milliseconds:
            return min(MAX_RETRY_WAIT, max(0.0, float(milliseconds) / 1000))
        value = headers.get('retry-after')
        if value:
            return min(MAX_RETRY_WAIT, max(0.0, float(value)))
    except ValueError:
        from email.utils import parsedate_to_datetime
        try:
            moment = parsedate_to_datetime(headers.get('retry-after'))
            return min(MAX_RETRY_WAIT, max(0.0, moment.timestamp() - time.time()))
        except (TypeError, ValueError):
            return None
    return None


# -- HTTP -------------------------------------------------------------------------------

_ssl_context = None


def ssl_context():
    """TLS that checks certificates, with certifi's CA file when it is installed."""
    global _ssl_context
    if _ssl_context is None:
        try:
            import certifi
            _ssl_context = ssl.create_default_context(cafile=certifi.where())
        except Exception:
            _ssl_context = ssl.create_default_context()
    return _ssl_context


def _opener(url):
    """urllib with the system's proxies, except for servers on this machine."""
    handlers = [urlrequest.HTTPSHandler(context=ssl_context())]
    if locality(url) == 'local':
        handlers.append(urlrequest.ProxyHandler({}))
    return urlrequest.build_opener(*handlers)


def _check(cancel):
    if cancel is not None and cancel.is_set():
        raise Cancelled()


def _socket_of(response):
    raw = getattr(getattr(response, 'fp', None), 'raw', None)
    return getattr(raw, '_sock', None)


class Http:
    """Requests to one provider: JSON in; JSON or a stream out; retries; stop()."""

    def __init__(self, *, timeout=300, retries=4, secrets=()):
        self.timeout = timeout
        self.retries = retries
        self.secrets = [secret for secret in secrets if secret and len(secret) >= 6]
        self._lock = threading.Lock()
        self._open = set()
        self.sleep = time.sleep

    def scrub(self, value):
        value = str(value)
        for secret in self.secrets:
            value = value.replace(secret, '[key]')
        return value

    def stop(self):
        """Close every open response now, from any thread (a blocked read then ends)."""
        with self._lock:
            responses = list(self._open)
        for response in responses:
            sock = _socket_of(response)
            try:
                if sock is not None:
                    sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                response.close()
            except Exception:
                pass

    def release(self, response):
        with self._lock:
            self._open.discard(response)
        try:
            response.close()
        except Exception:
            pass

    def json(self, method, url, headers=None, body=None, *, cancel=None, timeout=None):
        response = self.open(method, url, headers, body, cancel=cancel, timeout=timeout)
        try:
            raw = response.read()
        except (OSError, ValueError) as error:
            _check(cancel)
            raise ProviderError(f'The connection to {urlsplit(url).netloc} dropped: {error}.',
                                kind='network') from None
        finally:
            self.release(response)
        try:
            return json.loads(raw or b'null')
        except ValueError:
            raise ProviderError(f'{urlsplit(url).netloc} answered with something that is not JSON.',
                                kind='protocol') from None

    def open(self, method, url, headers=None, body=None, *, cancel=None, timeout=None):
        """Send a request and return the open response; retries 429, 5xx and dropped
        connections with backoff, honouring Retry-After."""
        from appinfo import __version__
        # Bytes are sent as they are (a form-encoded OAuth body); anything else is JSON.
        data = (body if isinstance(body, (bytes, bytearray)) else
                None if body is None else json.dumps(body, ensure_ascii=False).encode('utf-8'))
        headers = {'User-Agent': f'SummitFormConverter/{__version__}', **(headers or {})}
        if data is not None:
            headers.setdefault('Content-Type', 'application/json')
        opener, host = _opener(url), urlsplit(url).netloc
        attempt = 0
        while True:
            _check(cancel)
            request = urlrequest.Request(url, data=data, headers=headers, method=method)
            try:
                response = opener.open(request, timeout=timeout or self.timeout)
            except urlerror.HTTPError as error:
                problem = self._http_error(error, host)
                if problem.kind in ('rate_limited', 'server') and attempt < self.retries:
                    self._wait(attempt, problem.retry_after, cancel)
                    attempt += 1
                    continue
                raise problem from None
            except (urlerror.URLError, OSError) as error:
                _check(cancel)
                reason = getattr(error, 'reason', error)
                if isinstance(reason, ConnectionRefusedError) or 'refused' in str(reason).casefold():
                    raise ProviderError(f'Nothing answers at {host}: is the server running?',
                                        kind='network') from None
                if isinstance(reason, ssl.SSLCertVerificationError):
                    raise ProviderError(f'The certificate of {host} could not be checked: {reason}.',
                                        kind='network') from None
                if attempt < min(self.retries, 2):
                    self._wait(attempt, None, cancel)
                    attempt += 1
                    continue
                raise ProviderError(f'Could not reach {host}: {self.scrub(reason)}.', kind='network') from None
            with self._lock:
                self._open.add(response)
            return response

    def _http_error(self, error, host):
        try:
            raw = error.read(65536).decode('utf-8', 'replace')
        except Exception:
            raw = ''
        message = _error_message(raw) if raw.strip() else str(error.reason or '')
        kind = _classify(error.code, message)
        hint = {'auth': ' Check the API key.', 'not_found': ' Check the model name and the base URL.',
                'quota': ' The account has no credit or quota left.'}.get(kind, '')
        return ProviderError(self.scrub(f'{host} answered {error.code}: {message or "no details"}.{hint}'),
                             kind=kind, status=error.code, retry_after=_retry_after(error.headers))

    def _wait(self, attempt, retry_after, cancel):
        delay = retry_after if retry_after is not None else min(30.0, 2.0 ** attempt) * random.uniform(0.75, 1.25)
        deadline = time.monotonic() + delay
        while True:
            _check(cancel)
            left = deadline - time.monotonic()
            if left <= 0:
                return
            self.sleep(min(0.1, left))


def _lines(response, cancel, host):
    """The response's lines, decoded; a stop() or a dropped connection ends them."""
    try:
        for raw in response:
            _check(cancel)
            yield raw.decode('utf-8', 'replace').rstrip('\r\n')
    except Cancelled:
        raise
    except Exception as error:
        _check(cancel)
        raise ProviderError(f'The connection to {host} dropped: {error}.', kind='network') from None
    _check(cancel)


def _sse(lines):
    """(event, data) pairs of a server-sent event stream."""
    event, data = '', []
    for line in lines:
        if not line:
            if data:
                yield event or 'message', '\n'.join(data)
            event, data = '', []
            continue
        if line.startswith(':'):
            continue
        name, _, value = line.partition(':')
        value = value[1:] if value.startswith(' ') else value
        if name == 'event':
            event = value
        elif name == 'data':
            data.append(value)
    if data:
        yield event or 'message', '\n'.join(data)


def _is_json(response):
    return response.headers.get_content_type() == 'application/json'


def _loads(data, host):
    try:
        value = json.loads(data)
    except ValueError:
        raise ProviderError(f'{host} sent a stream event that is not JSON: {data[:120]!r}.', kind='protocol') from None
    return value if isinstance(value, dict) else {}


def _arguments(raw):
    """(arguments dict, problem) from a tool call's arguments as sent."""
    if isinstance(raw, dict):
        return raw, ''
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return {}, ''
    value, problem = lenient_json(str(raw))
    if problem:
        return {}, f'its arguments are not valid JSON ({problem})'
    if not isinstance(value, dict):
        return {}, 'its arguments must be a JSON object'
    return value, ''


def _calls(entries):
    calls = []
    for number, entry in enumerate(entries, 1):
        arguments, problem = _arguments(entry.get('arguments'))
        calls.append(ToolCall(entry.get('id') or f'call_{number}', entry.get('name') or '', arguments, problem))
    return calls


_STOPS = {'stop': 'end', 'end_turn': 'end', 'stop_sequence': 'end', 'tool_calls': 'tools', 'function_call': 'tools',
          'tool_use': 'tools', 'length': 'length', 'max_tokens': 'length', 'content_filter': 'refused',
          'refusal': 'refused'}


def _stop(raw, calls):
    return 'tools' if calls else _STOPS.get(raw or 'stop', 'other')


# -- providers --------------------------------------------------------------------------

class Provider:
    """One model behind one endpoint. ``complete`` sends a conversation and returns the reply."""
    adapter = ''

    def __init__(self, preset, model='', *, base_url=None, key=None, headers=None, context=None,
                 timeout=300, retries=4, images=True, signed_in=False):
        self.preset = PRESETS[preset] if isinstance(preset, str) else preset
        self.model = model
        # A sign-in may point at a different address than a key does (ChatGPT's backend).
        self.signed_in = bool(signed_in)
        oauth = OAUTH.get(self.preset.id) if self.signed_in else None
        self.base_url = (base_url or (oauth.base_url if oauth and oauth.base_url else '')
                         or _default_base(self.preset)).strip().rstrip('/')
        if not self.base_url:
            raise ProviderError(f'{self.preset.name} needs a base URL (--base-url).', kind='config')
        if urlsplit(self.base_url).scheme not in ('http', 'https'):
            raise ProviderError(f'{self.base_url} is not an http(s) URL.', kind='config')
        self.key = key or None
        self.headers = dict(headers or {})
        self.context = int(context or self.preset.context)
        self.images = images
        self.http = Http(timeout=timeout, retries=retries, secrets=[self.key or ''])

    @property
    def where(self):
        return locality(self.base_url)

    @property
    def label(self):
        return f'{self.preset.name} · {self.model}' if self.model else self.preset.name

    @property
    def tool_calls(self):
        return 'native'

    def describe(self):
        """What a report may say about the provider (never the key)."""
        return {'provider': self.preset.id, 'name': self.preset.name, 'adapter': self.adapter,
                'tool_calls': self.tool_calls, 'model': self.model, 'base_url': self.base_url,
                'where': self.where, 'context': self.context, 'images': self.images,
                'auth': 'sign-in' if self.signed_in else 'key' if self.key else 'none'}

    def stop(self):
        self.http.stop()

    def _url(self, path):
        """``path`` under the base URL, keeping a query the base URL carries (Azure's api-version)."""
        parts = urlsplit(self.base_url)
        return urlunsplit((parts.scheme, parts.netloc, parts.path.rstrip('/') + path, parts.query, ''))

    def _auth(self):
        if self.signed_in:
            # Refreshed here, so a long run never dies of an expired token; the token
            # joins the scrubbed secrets, so it cannot reach an error message or a log.
            token = access_token(self.preset.id)
            if not token:
                raise ProviderError(f'Nobody is signed in to {self.preset.name}. Sign in again, '
                                    'or use an API key.', kind='auth')
            if token not in self.http.secrets:
                self.http.secrets = [*self.http.secrets, token]
            oauth = OAUTH.get(self.preset.id)
            extra = dict(oauth.headers) if oauth else {}
            tokens, _ = find_tokens(self.preset.id)
            if oauth and oauth.account_header and (tokens or {}).get('account_id'):
                extra[oauth.account_header] = tokens['account_id']
            return {'Authorization': f'Bearer {token}', **extra}
        if not self.key:
            return {}
        if self.preset.auth == 'x-api-key':
            return {'x-api-key': self.key}
        if self.preset.auth == 'api-key':
            return {'api-key': self.key}
        return {'Authorization': f'Bearer {self.key}'}

    def _headers(self):
        return {**self._auth(), **self.headers}

    def complete(self, system, messages, tools=(), *, max_tokens=4096, on_text=None, cancel=None):
        """The model's reply to ``messages``. ``tools``: [{'name', 'description', 'parameters'}].
        ``on_text`` gets the reply's text as it streams; ``cancel`` (a threading.Event) stops it."""
        if not self.model:
            raise ProviderError(f'Choose a model for {self.preset.name}.', kind='config')
        if not self.images:
            messages = _without_images(messages)
        emitted = []

        def relay(piece):
            emitted.append(piece)
            if on_text is not None:
                on_text(piece)

        attempt = 0
        while True:
            try:
                reply = self._complete(system, messages, list(tools), max_tokens, relay, cancel)
                break
            except ProviderError as error:
                # A stream that broke before it said anything is sent again, like a failed request.
                if error.kind not in ('network', 'server') or emitted or attempt >= 2 or isinstance(error, Cancelled):
                    raise
                self.http._wait(attempt, error.retry_after, cancel)
                attempt += 1
        if not reply.usage.input and not reply.usage.output:
            reply.usage = Usage(estimate_tokens(system, messages, tools),
                                (len(reply.text) + sum(len(json.dumps(c.arguments)) for c in reply.tool_calls)) // 4,
                                estimated=True)
        return reply

    def _complete(self, system, messages, tools, max_tokens, on_text, cancel):
        raise NotImplementedError

    def list_models(self, cancel=None):
        raise NotImplementedError

    def new_models(self, cancel=None):
        """Listed models this Summit was not released against: they may not integrate fully."""
        return []

    def capabilities(self, cancel=None):
        """What the server says the model can do: {'tools', 'images', 'context'}, or {}."""
        return {}


def _without_images(messages):
    """``messages`` with every image replaced by a note (for a model that takes none)."""
    def swap(parts):
        return [text(IMAGE_LEFT_OUT) if part.get('type') == 'image' else part for part in parts]
    changed = []
    for message in messages:
        if message.get('role') == 'tool':
            message = dict(message, results=[dict(result, content=swap(result.get('content', ())))
                                             for result in message['results']])
        else:
            message = dict(message, content=swap(message.get('content') or ()))
        changed.append(message)
    return changed


class OpenAIProvider(Provider):
    """Chat Completions: OpenAI and the OpenAI-compatible servers."""
    adapter = 'openai'

    def _content(self, parts):
        if not any(part.get('type') == 'image' for part in parts):
            return _joined(parts)
        content = []
        for part in parts:
            if part.get('type') == 'image':
                content.append({'type': 'image_url', 'image_url': {'url': f'data:{part["mime"]};base64,{part["data"]}'}})
            elif part.get('text'):
                content.append({'type': 'text', 'text': part['text']})
        return content

    def _messages(self, system, messages):
        out = [{'role': 'system', 'content': system}] if system else []
        for message in messages:
            role = message['role']
            if role == 'assistant':
                entry = {'role': 'assistant', 'content': _joined(message.get('content') or ()) or None}
                calls = message.get('tool_calls') or ()
                if calls:
                    entry['tool_calls'] = [{'id': call['id'], 'type': 'function',
                                            'function': {'name': call['name'],
                                                         'arguments': json.dumps(call['arguments'], ensure_ascii=False)}}
                                           for call in calls]
                elif entry['content'] is None:
                    entry['content'] = ''
                out.append(entry)
            elif role == 'tool':
                pictures = []
                for result in message['results']:
                    out.append({'role': 'tool', 'tool_call_id': result['id'],
                                'content': _joined(result.get('content', ())) or '(no output)'})
                    images = [part for part in result.get('content', ()) if part.get('type') == 'image']
                    if images:  # a tool message carries text only: the images follow as the user's
                        pictures += [text(f'Images from {result["name"]} ({result["id"]}):'), *images]
                if pictures:
                    out.append({'role': 'user', 'content': self._content(pictures)})
            else:
                out.append({'role': 'user', 'content': self._content(message.get('content') or ())})
        return out

    def _body(self, system, messages, tools, max_tokens):
        body = {'model': self.model, 'messages': self._messages(system, messages), 'stream': True}
        if tools:
            body['tools'] = [{'type': 'function', 'function': {'name': tool['name'], 'description': tool['description'],
                                                               'parameters': tool['parameters']}} for tool in tools]
        if max_tokens:
            body[self.preset.max_tokens_field] = max_tokens
        if self.preset.stream_usage:
            body['stream_options'] = {'include_usage': True}
        return body

    def _complete(self, system, messages, tools, max_tokens, on_text, cancel):
        url = self._url('/chat/completions')
        host = urlsplit(url).netloc
        response = self.http.open('POST', url, self._headers(), self._body(system, messages, tools, max_tokens),
                                  cancel=cancel)
        try:
            if _is_json(response):  # the server did not stream
                return self._whole(_loads(response.read(), host))
            pieces, calls, stop, usage = [], {}, '', Usage()
            for _event, data in _sse(_lines(response, cancel, host)):
                if data.strip() == '[DONE]':
                    break
                chunk = _loads(data, host)
                if chunk.get('error'):
                    message = _error_message(json.dumps(chunk))
                    raise ProviderError(self.http.scrub(f'{host} stopped: {message}'),
                                        kind=_classify(400, message) if 'overload' not in message else 'server')
                if chunk.get('usage'):
                    usage = _openai_usage(chunk['usage'])
                for choice in chunk.get('choices') or ():
                    delta = choice.get('delta') or choice.get('message') or {}
                    piece = delta.get('content')
                    if isinstance(piece, str) and piece:
                        pieces.append(piece)
                        on_text(piece)
                    for position, call in enumerate(delta.get('tool_calls') or ()):
                        entry = calls.setdefault(call.get('index', position), {'id': '', 'name': '', 'arguments': ''})
                        entry['id'] = call.get('id') or entry['id']
                        function = call.get('function') or {}
                        if function.get('name') and not entry['name']:
                            entry['name'] = function['name']
                        arguments = function.get('arguments')
                        if isinstance(arguments, dict):
                            entry['arguments'] = json.dumps(arguments)
                        elif isinstance(arguments, str):
                            entry['arguments'] += arguments
                    stop = choice.get('finish_reason') or stop
        finally:
            self.http.release(response)
        found = _calls(calls[index] for index in sorted(calls))
        return Reply(''.join(pieces), found, _stop(stop, found), usage)

    def _whole(self, data):
        choice = (data.get('choices') or [{}])[0]
        message = choice.get('message') or {}
        entries = [{'id': call.get('id'), 'name': (call.get('function') or {}).get('name'),
                    'arguments': (call.get('function') or {}).get('arguments')} for call in message.get('tool_calls') or ()]
        found = _calls(entries)
        return Reply(message.get('content') or '', found, _stop(choice.get('finish_reason'), found),
                     _openai_usage(data.get('usage') or {}))

    def list_models(self, cancel=None):
        data = self.http.json('GET', self._url('/models'), self._headers(), cancel=cancel, timeout=30)
        items = data.get('data', data.get('models', [])) if isinstance(data, dict) else data
        return sorted({str(item.get('id') or item.get('name')) for item in items or () if isinstance(item, dict)
                       and (item.get('id') or item.get('name'))})


def _openai_usage(usage):
    details = usage.get('prompt_tokens_details') or {}
    return Usage(int(usage.get('prompt_tokens') or 0), int(usage.get('completion_tokens') or 0),
                 int(details.get('cached_tokens') or 0))


_EPHEMERAL = {'type': 'ephemeral'}


class AnthropicProvider(Provider):
    """Claude's Messages API, with prompt caching."""
    adapter = 'anthropic'

    def _headers(self):
        return {**self._auth(), 'anthropic-version': ANTHROPIC_VERSION, **self.headers}

    def _url(self, path):
        base = urlsplit(self.base_url).path.rstrip('/')
        return super()._url(path if not base.endswith('/v1') else path.removeprefix('/v1'))

    def _system(self, system):
        """The system blocks, with the line a subscription sign-in requires first.

        A signed-in token is Claude Code's, and Claude refuses a request whose system
        prompt does not open with that client's own line; Summit's own instructions
        follow it. Only the last block is marked for caching — Claude allows four
        breakpoints in a request, and `_messages` uses the others.
        """
        oauth = OAUTH.get(self.preset.id) if self.signed_in else None
        prefix = (oauth.system_prefix if oauth else '') or ''
        blocks = [{'type': 'text', 'text': prefix}] if prefix else []
        if system:
            blocks.append({'type': 'text', 'text': system})
        if blocks:
            blocks[-1]['cache_control'] = dict(_EPHEMERAL)
        return blocks

    @staticmethod
    def _blocks(parts):
        blocks = []
        for part in parts:
            if part.get('type') == 'image':
                block = {'type': 'image', 'source': {'type': 'base64', 'media_type': part['mime'], 'data': part['data']}}
            elif part.get('text'):
                block = {'type': 'text', 'text': part['text']}
            else:
                continue
            if part.get('cache'):
                block['cache_control'] = dict(_EPHEMERAL)
            blocks.append(block)
        return blocks

    def _messages(self, messages):
        out = []
        for message in messages:
            role = message['role']
            if role == 'assistant':
                blocks = [{'type': 'text', 'text': part['text']} for part in message.get('content') or ()
                          if part.get('type') == 'text' and part.get('text', '').strip()]
                blocks += [{'type': 'tool_use', 'id': call['id'], 'name': call['name'], 'input': call['arguments']}
                           for call in message.get('tool_calls') or ()]
                out.append({'role': 'assistant', 'content': blocks or [{'type': 'text', 'text': '…'}]})
                continue
            if role == 'tool':
                blocks = []
                for result in message['results']:
                    block = {'type': 'tool_result', 'tool_use_id': result['id'],
                             'content': self._blocks(result.get('content', ())) or [{'type': 'text', 'text': '(no output)'}]}
                    if result.get('error'):
                        block['is_error'] = True
                    blocks.append(block)
            else:
                blocks = self._blocks(message.get('content') or ()) or [{'type': 'text', 'text': '…'}]
            if out and out[-1]['role'] == 'user':  # tool results and a message from the person: one turn
                out[-1]['content'].extend(blocks)
            else:
                out.append({'role': 'user', 'content': blocks})
        # Cache breakpoints: the system prompt, at most two marked parts (the pages) and the end.
        marked = [block for message in out for block in _nested(message['content']) if 'cache_control' in block]
        for block in marked[:-2]:
            del block['cache_control']
        if out:
            out[-1]['content'][-1]['cache_control'] = dict(_EPHEMERAL)
        return out

    def _complete(self, system, messages, tools, max_tokens, on_text, cancel):
        body = {'model': self.model, 'max_tokens': max_tokens or 4096, 'stream': True,
                'messages': self._messages(messages)}
        blocks = self._system(system)
        if blocks:
            body['system'] = blocks
        if tools:
            body['tools'] = [{'name': tool['name'], 'description': tool['description'],
                              'input_schema': tool['parameters']} for tool in tools]
        url = self._url('/v1/messages')
        if self.signed_in:
            url += ('&' if urlsplit(url).query else '?') + 'beta=true'
        host = urlsplit(url).netloc
        response = self.http.open('POST', url, self._headers(), body, cancel=cancel)
        try:
            if _is_json(response):
                return self._whole(_loads(response.read(), host))
            blocks, stop, usage = {}, '', Usage()
            for event, data in _sse(_lines(response, cancel, host)):
                if event == 'ping':
                    continue
                payload = _loads(data, host)
                kind = payload.get('type') or event
                if kind == 'message_start':
                    usage = _anthropic_usage((payload.get('message') or {}).get('usage') or {})
                elif kind == 'content_block_start':
                    block = payload.get('content_block') or {}
                    entry = {'type': block.get('type'), 'text': block.get('text') or '', 'id': block.get('id', ''),
                             'name': block.get('name', ''), 'json': ''}
                    if block.get('type') == 'tool_use' and block.get('input'):
                        entry['json'] = json.dumps(block['input'])
                    blocks[payload.get('index', len(blocks))] = entry
                elif kind == 'content_block_delta':
                    entry = blocks.setdefault(payload.get('index', 0), {'type': 'text', 'text': '', 'json': ''})
                    delta = payload.get('delta') or {}
                    if delta.get('type') == 'text_delta':
                        entry['text'] += delta.get('text', '')
                        on_text(delta.get('text', ''))
                    elif delta.get('type') == 'input_json_delta':
                        entry['json'] += delta.get('partial_json', '')
                elif kind == 'message_delta':
                    stop = (payload.get('delta') or {}).get('stop_reason') or stop
                    late = payload.get('usage') or {}
                    if late.get('output_tokens') is not None:
                        usage.output = int(late['output_tokens'])
                elif kind == 'error':
                    error = payload.get('error') or {}
                    kind_ = 'server' if error.get('type') in ('overloaded_error', 'api_error') else 'bad_request'
                    raise ProviderError(self.http.scrub(f'{host} stopped: {error.get("message") or error}'), kind=kind_)
                elif kind == 'message_stop':
                    break
        finally:
            self.http.release(response)
        ordered = [blocks[index] for index in sorted(blocks)]
        found = _calls({'id': block['id'], 'name': block['name'], 'arguments': block['json']}
                       for block in ordered if block['type'] == 'tool_use')
        reply_text = ''.join(block['text'] for block in ordered if block['type'] == 'text')
        return Reply(reply_text, found, _stop(stop, found), usage)

    def _whole(self, data):
        content = data.get('content') or []
        found = _calls({'id': block.get('id'), 'name': block.get('name'), 'arguments': block.get('input')}
                       for block in content if block.get('type') == 'tool_use')
        reply_text = ''.join(block.get('text', '') for block in content if block.get('type') == 'text')
        return Reply(reply_text, found, _stop(data.get('stop_reason'), found), _anthropic_usage(data.get('usage') or {}))

    def list_models(self, cancel=None):
        data = self.http.json('GET', self._url('/v1/models?limit=1000'), self._headers(), cancel=cancel, timeout=30)
        return sorted(str(item['id']) for item in (data or {}).get('data', ()) if isinstance(item, dict) and item.get('id'))


def _nested(blocks):
    for block in blocks:
        yield block
        if block.get('type') == 'tool_result':
            yield from block.get('content') or ()


def _anthropic_usage(usage):
    written = int(usage.get('cache_creation_input_tokens') or 0)
    read = int(usage.get('cache_read_input_tokens') or 0)
    return Usage(int(usage.get('input_tokens') or 0) + written + read, int(usage.get('output_tokens') or 0), read)


class OllamaProvider(Provider):
    """Ollama's own /api/chat, so Summit sets the context window."""
    adapter = 'ollama'

    def _messages(self, system, messages):
        out = [{'role': 'system', 'content': system}] if system else []
        for message in messages:
            role = message['role']
            if role == 'assistant':
                entry = {'role': 'assistant', 'content': _joined(message.get('content') or ())}
                if message.get('tool_calls'):
                    entry['tool_calls'] = [{'function': {'name': call['name'], 'arguments': call['arguments']}}
                                           for call in message['tool_calls']]
                out.append(entry)
            elif role == 'tool':
                pictures = []
                for result in message['results']:
                    out.append({'role': 'tool', 'tool_name': result['name'],
                                'content': _joined(result.get('content', ())) or '(no output)'})
                    images = [part for part in result.get('content', ()) if part.get('type') == 'image']
                    if images:
                        pictures.append((f'Images from {result["name"]} ({result["id"]}).', images))
                for label, images in pictures:
                    out.append({'role': 'user', 'content': label, 'images': [part['data'] for part in images]})
            else:
                parts = message.get('content') or ()
                entry = {'role': 'user', 'content': _joined(parts)}
                images = [part['data'] for part in parts if part.get('type') == 'image']
                if images:
                    entry['images'] = images
                out.append(entry)
        return out

    def _complete(self, system, messages, tools, max_tokens, on_text, cancel):
        options = {'num_ctx': self.context}
        if max_tokens:
            options['num_predict'] = max_tokens
        body = {'model': self.model, 'messages': self._messages(system, messages), 'stream': True, 'options': options}
        if tools:
            body['tools'] = [{'type': 'function', 'function': {'name': tool['name'], 'description': tool['description'],
                                                               'parameters': tool['parameters']}} for tool in tools]
        url = self._url('/api/chat')
        host = urlsplit(url).netloc
        response = self.http.open('POST', url, self._headers(), body, cancel=cancel)
        pieces, entries, stop, usage = [], [], '', Usage()
        try:
            for line in _lines(response, cancel, host):
                if not line.strip():
                    continue
                chunk = _loads(line, host)
                if chunk.get('error'):
                    message = str(chunk['error'])
                    raise ProviderError(self.http.scrub(f'{host} stopped: {message}'), kind=_classify(400, message))
                message = chunk.get('message') or {}
                piece = message.get('content')
                if isinstance(piece, str) and piece:
                    pieces.append(piece)
                    on_text(piece)
                for call in message.get('tool_calls') or ():
                    function = call.get('function') or {}
                    entries.append({'id': call.get('id'), 'name': function.get('name'),
                                    'arguments': function.get('arguments')})
                if chunk.get('done'):
                    stop = chunk.get('done_reason') or 'stop'
                    usage = Usage(int(chunk.get('prompt_eval_count') or 0), int(chunk.get('eval_count') or 0),
                                  int(chunk.get('prompt_eval_cached_count') or 0))
                    break
        finally:
            self.http.release(response)
        found = _calls(entries)
        return Reply(''.join(pieces), found, _stop(stop, found), usage)

    def list_models(self, cancel=None):
        data = self.http.json('GET', self._url('/api/tags'), self._headers(), cancel=cancel, timeout=30)
        return sorted(str(item.get('name') or item.get('model')) for item in (data or {}).get('models', ())
                      if isinstance(item, dict) and (item.get('name') or item.get('model')))

    def capabilities(self, cancel=None):
        try:
            data = self.http.json('POST', self._url('/api/show'), self._headers(), {'model': self.model},
                                  cancel=cancel, timeout=30)
        except ProviderError as error:
            if error.kind == 'cancelled':
                raise
            return {}
        found = {}
        if isinstance(data, dict) and isinstance(data.get('capabilities'), list):
            found.update(tools='tools' in data['capabilities'], images='vision' in data['capabilities'])
        info = (data or {}).get('model_info') or {} if isinstance(data, dict) else {}
        lengths = [value for key, value in info.items() if key.endswith('.context_length') and isinstance(value, int)]
        if lengths:
            found['context'] = max(lengths)
        return found


# The Codex version Summit's requests claim. The backend gates its catalogue on it: a model
# whose ``minimal_client_version`` is newer is left out, and the old pin (0.124.0) left a
# Plus plan with only gpt-5.5, which the backend then refused. Keep it at a recent Codex
# release (github.com/openai/codex/releases; xibe does the same). Summit follows newer
# releases without a new build: at most once a day it asks GitHub for the latest one
# (CODEX_RELEASES_URL; an empty SUMMIT_CODEX_RELEASES_URL turns that off) and claims it.
# Models only that newer client is shown were never tried with this Summit, so they are
# flagged (``new_models``). A dotted major.minor.patch in SUMMIT_CODEX_CLIENT_VERSION
# overrides both.
CODEX_CLIENT_VERSION = '0.180.0'
CODEX_RELEASES_URL = 'https://api.github.com/repos/openai/codex/releases/latest'
CODEX_RELEASE_CHECK_SECONDS = 24 * 3600
NEW_MODEL_NOTE = (f'new since this Summit was released (Codex {CODEX_CLIENT_VERSION}); '
                  'it may not integrate fully')


def _version_key(value):
    """(major, minor, patch) of a dotted version, or None."""
    if isinstance(value, str) and re.fullmatch(r'\d{1,6}\.\d{1,6}\.\d{1,6}', value):
        return tuple(int(part) for part in value.split('.'))
    return None


def _codex_override():
    value = os.environ.get('SUMMIT_CODEX_CLIENT_VERSION', '').strip()
    return value if _version_key(value) else None


def codex_client_version(latest=None):
    """The Codex version Summit claims: SUMMIT_CODEX_CLIENT_VERSION if set, else ``latest``
    (a release version) when it is newer than the bundled one, else the bundled one."""
    override = _codex_override()
    if override:
        return override
    newer = _version_key(latest)
    return latest if newer and newer > _version_key(CODEX_CLIENT_VERSION) else CODEX_CLIENT_VERSION


def codex_release_file():
    """Where the latest Codex release found on GitHub is kept, with when it was checked."""
    return models_file().with_name('codex-release.json')


def latest_codex_release(*, cancel=None, now=None):
    """The latest Codex release's version (``rust-v0.180.0`` gives '0.180.0'), or None.

    GitHub is asked at most once a day, failed or not; in between, and when it cannot be
    reached, the last version found is used. Never raises except Cancelled.
    """
    url = os.environ.get('SUMMIT_CODEX_RELEASES_URL', CODEX_RELEASES_URL).strip()
    if not url:
        return None
    now = time.time() if now is None else now
    path = codex_release_file()
    try:
        known = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        known = {}
    known = known if isinstance(known, dict) else {}
    version = known.get('version') if _version_key(known.get('version')) else None
    checked = known.get('checked')
    if isinstance(checked, (int, float)) and 0 <= now - checked < CODEX_RELEASE_CHECK_SECONDS:
        return version
    try:
        data = Http(timeout=10, retries=0).json('GET', url, {'Accept': 'application/vnd.github+json'},
                                                cancel=cancel)
    except Cancelled:
        raise
    except ProviderError:
        data = None
    tag = data.get('tag_name') if isinstance(data, dict) else None
    found = re.fullmatch(r'rust-v(\d{1,6}\.\d{1,6}\.\d{1,6})', tag.strip()) if isinstance(tag, str) else None
    if found:
        version = found.group(1)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + '.tmp')
        temporary.write_text(json.dumps({'version': version, 'checked': now}), encoding='utf-8')
        os.replace(temporary, path)
    except OSError:
        pass  # then GitHub is asked again next time
    return version


def _codex_catalogue(items):
    """The usable entries of a ``/models`` reply, the account's default first, then by priority.

    Hidden models and those marked ``supported_in_api: false`` are left out. Models whose
    ``tool_mode`` is ``code_mode_only`` stay: every current model is one, and they take the
    ordinary function tools Summit sends (xibe and Codex's own catalogue list them).
    """
    found, seen = [], set()
    for item in items:
        if not isinstance(item, dict):
            continue
        slug = item.get('slug') or item.get('id')
        if not isinstance(slug, str) or not slug or slug in seen:
            continue
        if item.get('visibility') in ('hide', 'hidden') or item.get('supported_in_api') is False:
            continue
        seen.add(slug)
        found.append({**item, 'slug': slug})
    rank = lambda item: (not item.get('is_default'),
                         item['priority'] if isinstance(item.get('priority'), int) else 1_000_001)
    return sorted(found, key=rank)


class CodexProvider(Provider):
    """OpenAI's Responses API on ChatGPT's Codex backend, for a ChatGPT sign-in.

    The backend takes what the Codex CLI sends: ``instructions`` for the system prompt,
    ``input`` items, ``store: false`` (nothing is kept on OpenAI's side, so every
    request carries the whole conversation) and a streamed reply; it refuses
    ``max_output_tokens``. Models come from ``/models?client_version=``. Every request names
    itself as the Codex CLI of ``client_version()`` (``originator`` and User-Agent), as the
    backend serves and lists models by client.
    """
    adapter = 'codex'

    def __init__(self, *args, **options):
        super().__init__(*args, **options)
        self.conversation = secrets.token_hex(16)   # prompt caching across one run's requests
        self._catalogue = None
        self._new = set()
        self._version = None

    def client_version(self, cancel=None):
        """The Codex version this provider claims, settled on its first request."""
        if self._version is None:
            self._version = codex_client_version(None if _codex_override() else latest_codex_release(cancel=cancel))
        return self._version

    def _identity(self, version=None, cancel=None):
        version = version or self.client_version(cancel)
        return {**self._auth(), 'User-Agent': f'codex_cli_rs/{version}', **self.headers}

    def _headers(self, cancel=None):
        # Codex sends the conversation id under all of these; the backend keys routing and
        # prompt-cache stickiness on them.
        conversation = self.conversation
        return {**self._identity(cancel=cancel), 'OpenAI-Beta': 'responses=experimental', 'session_id': conversation,
                'session-id': conversation, 'thread-id': conversation, 'x-client-request-id': conversation,
                'Accept': 'text/event-stream'}

    @staticmethod
    def _content(parts, kind='input'):
        content = []
        for part in parts:
            if part.get('type') == 'image' and kind == 'input':
                content.append({'type': 'input_image', 'detail': 'auto',
                                'image_url': f'data:{part["mime"]};base64,{part["data"]}'})
            elif part.get('type') == 'text' and part.get('text'):
                content.append({'type': f'{kind}_text', 'text': part['text']})
        return content

    def _input(self, messages):
        items = []
        for message in messages:
            role = message['role']
            if role == 'assistant':
                said = self._content(message.get('content') or (), 'output')
                if said:
                    items.append({'type': 'message', 'role': 'assistant', 'content': said})
                for call in message.get('tool_calls') or ():
                    items.append({'type': 'function_call', 'call_id': call['id'], 'name': call['name'],
                                  'arguments': json.dumps(call['arguments'], ensure_ascii=False)})
            elif role == 'tool':
                pictures = []
                for result in message['results']:
                    items.append({'type': 'function_call_output', 'call_id': result['id'],
                                  'output': _joined(result.get('content', ())) or '(no output)'})
                    images = [part for part in result.get('content', ()) if part.get('type') == 'image']
                    if images:  # an output carries text only: the images follow as the user's
                        pictures += [text(f'Images from {result["name"]} ({result["id"]}):'), *images]
                if pictures:
                    items.append({'type': 'message', 'role': 'user', 'content': self._content(pictures)})
            else:
                content = self._content(message.get('content') or ())
                if content:
                    items.append({'type': 'message', 'role': 'user', 'content': content})
        return items

    def _body(self, system, messages, tools, _max_tokens):
        body = {'model': self.model, 'instructions': system or '', 'input': self._input(messages),
                'tools': [{'type': 'function', 'name': tool['name'], 'description': tool['description'],
                           'parameters': tool['parameters'], 'strict': False} for tool in tools],
                'tool_choice': 'auto', 'parallel_tool_calls': True, 'store': False, 'stream': True,
                'include': [], 'prompt_cache_key': self.conversation}
        return body

    def _complete(self, system, messages, tools, max_tokens, on_text, cancel):
        url = self._url('/responses')
        host = urlsplit(url).netloc
        response = self.http.open('POST', url, self._headers(cancel), self._body(system, messages, tools, max_tokens),
                                  cancel=cancel)
        try:
            if _is_json(response):  # the server did not stream
                return self._whole(_loads(response.read(), host))
            pieces, calls, stop, usage = [], [], '', Usage()
            for event, data in _sse(_lines(response, cancel, host)):
                if data.strip() == '[DONE]':
                    break
                chunk = _loads(data, host)
                kind = chunk.get('type') or event
                if kind == 'response.output_text.delta':
                    piece = chunk.get('delta')
                    if isinstance(piece, str) and piece:
                        pieces.append(piece)
                        on_text(piece)
                elif kind == 'response.output_item.done':
                    item = chunk.get('item') or {}
                    if item.get('type') == 'function_call':
                        calls.append(_codex_call(item))
                    elif item.get('type') == 'message' and not pieces:
                        said = _codex_text(item)    # a reply that came whole instead of in deltas
                        if said:
                            pieces.append(said)
                            on_text(said)
                elif kind in ('response.completed', 'response.done', 'response.incomplete'):
                    finished = chunk.get('response') or {}
                    usage = _codex_usage(finished.get('usage') or {})
                    stop = _codex_stop(finished)
                    break
                elif kind in ('response.failed', 'error'):
                    problem = (chunk.get('response') or {}).get('error') or chunk.get('error') or chunk
                    message = _error_message(json.dumps({'error': problem}))
                    raise ProviderError(self.http.scrub(f'{host} stopped: {message}'),
                                        kind='server' if 'overload' in message or 'server_error' in json.dumps(problem)
                                        else _classify(400, message))
        finally:
            self.http.release(response)
        found = _calls(calls)
        return Reply(''.join(pieces), found, _stop(stop, found), usage)

    def _whole(self, data):
        output = data.get('output') or ()
        found = _calls(_codex_call(item) for item in output if item.get('type') == 'function_call')
        said = ''.join(_codex_text(item) for item in output if item.get('type') == 'message')
        return Reply(said, found, _stop(_codex_stop(data), found), _codex_usage(data.get('usage') or {}))

    def _fetch_models(self, version, cancel=None):
        data = self.http.json('GET', self._url(f'/models?client_version={version}'),
                              {**self._identity(version), 'OpenAI-Beta': 'responses=experimental',
                               'Accept': 'application/json'}, cancel=cancel, timeout=30)
        items = data.get('models', ()) if isinstance(data, dict) else data if isinstance(data, list) else ()
        return _codex_catalogue(items)

    def _models(self, cancel=None):
        if self._catalogue is None:
            version = self.client_version(cancel)
            catalogue = self._fetch_models(version, cancel)
            bundled = _version_key(CODEX_CLIENT_VERSION)
            new = set()
            if _version_key(version) > bundled:
                # What the bundled client is shown is what this Summit was released against;
                # anything more is new. If that list cannot be had, a model's own
                # minimal_client_version still tells.
                try:
                    known = {item['slug'] for item in self._fetch_models(CODEX_CLIENT_VERSION, cancel)}
                except Cancelled:
                    raise
                except ProviderError:
                    known = None
                for item in catalogue:
                    minimal = _version_key(item.get('minimal_client_version'))
                    if (known is not None and item['slug'] not in known) or (minimal and minimal > bundled):
                        new.add(item['slug'])
            self._catalogue, self._new = catalogue, new
        return self._catalogue

    def list_models(self, cancel=None):
        """The models this plan offers, the account's default first."""
        return [str(item['slug']) for item in self._models(cancel)]

    def new_models(self, cancel=None):
        """Listed models only a Codex newer than the bundled one is shown (NEW_MODEL_NOTE)."""
        return [slug for slug in self.list_models(cancel) if slug in self._new]

    def capabilities(self, cancel=None):
        try:
            models = self._models(cancel)
        except ProviderError as error:
            if error.kind == 'cancelled':
                raise
            return {}
        chosen = next((item for item in models if item['slug'] == self.model), None)
        if chosen is None:
            return {}
        found = {'tools': True}
        if isinstance(chosen.get('input_modalities'), list):
            found['images'] = 'image' in chosen['input_modalities']
        if isinstance(chosen.get('context_window'), int):
            found['context'] = chosen['context_window']
        return found


def _codex_call(item):
    return {'id': item.get('call_id') or item.get('id'), 'name': item.get('name'), 'arguments': item.get('arguments')}


def _codex_text(item):
    return ''.join(part.get('text') or '' for part in item.get('content') or ()
                   if part.get('type') in ('output_text', 'text'))


def _codex_stop(response):
    reason = (response.get('incomplete_details') or {}).get('reason') or ''
    if response.get('status') == 'incomplete' or reason:
        return 'length' if reason == 'max_output_tokens' else 'refused' if reason == 'content_filter' else reason
    return 'stop'


def _codex_usage(usage):
    details = usage.get('input_tokens_details') or {}
    return Usage(int(usage.get('input_tokens') or 0), int(usage.get('output_tokens') or 0),
                 int(details.get('cached_tokens') or 0))


ADAPTERS = {'openai': OpenAIProvider, 'anthropic': AnthropicProvider, 'ollama': OllamaProvider,
            'codex': CodexProvider}


# -- json-text: tool calls for models without them --------------------------------------

JSON_TEXT_RULES = """\
You act by replying with exactly one JSON object and nothing else.
To call a tool: {"tool": "<tool name>", "arguments": {<its arguments>}}
When the task is done, or you need the person: {"answer": "<your answer to the person>"}
One action per reply. After each tool call you get its result; then choose the next action."""

REPAIR = ('Your last reply was not one JSON action: {problem}. Reply again with exactly one JSON object, '
          'either {{"tool": "<name>", "arguments": {{...}}}} or {{"answer": "..."}}, and nothing else.')


def _shape(schema):
    if not isinstance(schema, dict):
        return 'any'
    if 'enum' in schema:
        return '|'.join(json.dumps(value, ensure_ascii=False) for value in schema['enum'])
    kind = schema.get('type')
    if kind == 'object':
        required = set(schema.get('required') or ())
        return '{' + ', '.join(f'"{key}"{"" if key in required else "?"}: {_shape(value)}'
                               for key, value in (schema.get('properties') or {}).items()) + '}'
    if kind == 'array':
        return f'[{_shape(schema.get("items"))}, ...]'
    return kind if isinstance(kind, str) else 'any'


def describe_tools(tools):
    """The tools as a json-text model reads them: shape, description, each argument."""
    lines = ['Tools:']
    for tool in tools:
        lines.append(f'- {tool["name"]} {_shape(tool["parameters"])}')
        lines.append(f'  {tool["description"]}')
        for key, value in (tool['parameters'].get('properties') or {}).items():
            if value.get('description'):
                lines.append(f'  {key}: {value["description"]}')
    return '\n'.join(lines)


def _json_objects(value):
    """Every outermost {...} in ``value``, in order (string-aware)."""
    found, depth, start, quote, escaped = [], 0, None, None, False
    for index, char in enumerate(value):
        if quote:
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == quote:
                quote = None
            continue
        if char in '"\'' and depth:
            quote = char
        elif char == '{':
            if depth == 0:
                start = index
            depth += 1
        elif char == '}' and depth:
            depth -= 1
            if depth == 0:
                found.append(value[start:index + 1])
    return found


def lenient_json(raw):
    """(value, problem) for JSON as small models write it: trailing commas, single
    quotes, Python's True/False/None."""
    try:
        return json.loads(raw), ''
    except ValueError as error:
        problem = str(error)
    fixed = re.sub(r',\s*([}\]])', r'\1', raw)
    try:
        return json.loads(fixed), ''
    except ValueError:
        pass
    python = re.sub(r'\btrue\b', 'True', re.sub(r'\bfalse\b', 'False', re.sub(r'\bnull\b', 'None', fixed)))
    try:
        return ast.literal_eval(python), ''
    except (ValueError, SyntaxError, MemoryError, RecursionError, TypeError):
        return None, problem


_TOOL_KEYS = ('tool', 'tool_name', 'name', 'action', 'function')
_ARGUMENT_KEYS = ('arguments', 'args', 'parameters', 'params', 'input', 'action_input', 'tool_input')
_ANSWER_KEYS = ('answer', 'final_answer', 'final', 'response', 'reply')


def _action(value):
    """{'tool', 'arguments'} or {'answer'} from a parsed JSON object, or None."""
    if isinstance(value.get('function'), dict):  # {"function": {"name": ..., "arguments": ...}}
        value = {**value['function'], **{k: v for k, v in value.items() if k != 'function'}}
    name = next((value[key] for key in _TOOL_KEYS if isinstance(value.get(key), str) and value[key].strip()), None)
    arguments = next((value[key] for key in _ARGUMENT_KEYS if key in value), {})
    if name and name.strip().casefold() in ('final answer', 'final_answer', 'answer', 'finish', 'done'):
        return {'answer': arguments if isinstance(arguments, str) else json.dumps(arguments, ensure_ascii=False)}
    if name:
        if isinstance(arguments, str):
            parsed, _problem = lenient_json(arguments) if arguments.strip() else ({}, '')
            arguments = parsed if isinstance(parsed, dict) else {}
        return {'tool': name.strip(), 'arguments': arguments if isinstance(arguments, dict) else {}}
    answer = next((value[key] for key in _ANSWER_KEYS if isinstance(value.get(key), str)), None)
    return {'answer': answer} if answer is not None else None


def parse_action(reply_text, tool_names=()):
    """(action, problem) from a json-text reply: action is {'tool', 'arguments'} or {'answer'}."""
    body = re.sub(r'```(?:json|JSON)?', '', reply_text or '')
    objects = _json_objects(body)
    if not objects:
        return None, 'there was no JSON object in it'
    for raw in objects:
        value, _problem = lenient_json(raw)
        if isinstance(value, list) and value and isinstance(value[0], dict):
            value = value[0]
        if not isinstance(value, dict):
            continue
        action = _action(value)
        if action is None:
            continue
        if 'tool' in action and tool_names and action['tool'] not in tool_names:
            return None, f'there is no tool "{action["tool"]}" (tools: {", ".join(tool_names)})'
        return action, ''
    return None, 'its JSON was not an action ({"tool": ..., "arguments": ...} or {"answer": ...})'


def _as_text(messages):
    """The conversation without native tool calls: actions as JSON text, results as messages."""
    out = []
    for message in messages:
        if message['role'] == 'assistant':
            said = _joined(message.get('content') or ())
            for call in message.get('tool_calls') or ():
                said = json.dumps({'tool': call['name'], 'arguments': call['arguments']}, ensure_ascii=False)
                break  # one action a reply
            out.append({'role': 'assistant', 'content': [text(said or '{"answer": ""}')]})
        elif message['role'] == 'tool':
            parts = []
            for result in message['results']:
                label = f'Result of {result["name"]}' + (' (failed)' if result.get('error') else '') + ':'
                body = [part for part in result.get('content', ())]
                parts.append(text(label))
                parts.extend(body)
            out.append({'role': 'user', 'content': parts})
        else:
            out.append(message)
    return out


class JsonText:
    """Tools for a model that cannot call them: described in the system prompt, one JSON
    action a reply, parsed leniently, with one repair retry. Wraps a ``Provider``."""
    adapter = 'json-text'

    def __init__(self, inner):
        object.__setattr__(self, 'inner', inner)
        object.__setattr__(self, '_count', 0)

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def __setattr__(self, name, value):  # images, context, model…: the wrapped provider's
        if name == '_count':
            object.__setattr__(self, name, value)
        else:
            setattr(self.inner, name, value)

    @property
    def tool_calls(self):
        return 'json-text'

    def describe(self):
        return dict(self.inner.describe(), tool_calls='json-text')

    def complete(self, system, messages, tools=(), *, max_tokens=4096, on_text=None, cancel=None):
        tools = list(tools)
        names = [tool['name'] for tool in tools]
        prompt = '\n\n'.join(filter(None, (system, JSON_TEXT_RULES, describe_tools(tools) if tools else '')))
        history = _as_text(messages)
        reply = self.inner.complete(prompt, history, (), max_tokens=max_tokens, cancel=cancel)
        usage = Usage().add(reply.usage)
        action, problem = parse_action(reply.text, names)
        if problem:  # one repair retry
            retry = history + [{'role': 'assistant', 'content': [text(reply.text or '…')]},
                               user(REPAIR.format(problem=problem))]
            reply = self.inner.complete(prompt, retry, (), max_tokens=max_tokens, cancel=cancel)
            usage.add(reply.usage)
            action, problem = parse_action(reply.text, names)
        if action is None:  # still no action: what it wrote is its answer
            if on_text is not None and reply.text:
                on_text(reply.text)
            return Reply(reply.text, [], 'end', usage)
        if 'answer' in action:
            if on_text is not None and action['answer']:
                on_text(action['answer'])
            return Reply(action['answer'], [], 'end', usage)
        self._count += 1
        return Reply('', [ToolCall(f'json_{self._count}', action['tool'], action['arguments'])], 'tools', usage)


# -- making a provider, testing it, remembering what a model can do ----------------------

def models_file():
    """Where Summit remembers what each model can do (tool calls, images). Never keys."""
    override = os.environ.get('SUMMIT_AI_MODELS_FILE')
    if override:
        return Path(override)
    if os.name == 'nt':
        root = Path(os.environ.get('LOCALAPPDATA') or os.environ.get('APPDATA') or Path.home() / 'AppData' / 'Local')
    else:
        root = Path(os.environ.get('XDG_DATA_HOME') or Path.home() / '.local' / 'share')
    return root / 'Summit' / 'ai-models.json'


def _model_key(provider):
    return f'{provider.preset.id} {provider.base_url} {provider.model}'


def _read_models():
    try:
        data = json.loads(models_file().read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def remembered(provider):
    """What Summit learned about this model before: {'tools', 'images', 'context'}."""
    entry = _read_models().get(_model_key(getattr(provider, 'inner', provider)))
    return entry if isinstance(entry, dict) else {}


def remember(provider, **facts):
    """Remember ``tools`` ('native' or 'json-text'), ``images`` and ``context`` for this model."""
    path = models_file()
    data = _read_models()
    entry = data.setdefault(_model_key(getattr(provider, 'inner', provider)), {})
    entry.update({key: value for key, value in facts.items() if key in ('tools', 'images', 'context')})
    entry['checked'] = time.strftime('%Y-%m-%d')
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + '.tmp')
        temporary.write_text(json.dumps(data, indent=2, sort_keys=True), encoding='utf-8')
        os.replace(temporary, path)
    except OSError:
        pass  # remembering is a convenience


def make_provider(preset='ollama', model='', *, base_url=None, key=None, headers=None, context=None,
                  tool_calls='auto', images=None, timeout=300, retries=4, auth='auto'):
    """A provider for ``preset`` and ``model``. The key comes from ``key``, else the
    environment, the session or the keychain. ``tool_calls`` 'auto' uses what Test
    connection (or an earlier run) learned, else native tools; ``images`` None likewise.

    ``auth`` 'auto' uses the key when there is one and the sign-in otherwise; 'key' and
    'sign-in' say which to use and fail if it is missing."""
    if preset not in PRESETS:
        raise ProviderError(f'Unknown provider {preset!r}: use one of {", ".join(PRESETS)}.', kind='config')
    if tool_calls not in TOOL_CALLS:
        raise ProviderError(f'tool_calls must be one of {", ".join(TOOL_CALLS)}.', kind='config')
    if auth not in ('auto', 'key', 'sign-in'):
        raise ProviderError("auth must be auto, key or sign-in.", kind='config')
    chosen = PRESETS[preset]
    if key is None and auth != 'sign-in':
        key = find_key(preset)[0]
    token = '' if auth == 'key' else (find_tokens(preset)[0] or {}).get('access_token', '')
    if auth == 'sign-in' and not token:
        raise ProviderError(f'Nobody is signed in to {chosen.name}. Sign in first.', kind='auth')
    use_sign_in = bool(token) and (auth == 'sign-in' or not key)
    if use_sign_in and not signs_in(preset):
        raise ProviderError(OAUTH[preset].note if preset in OAUTH else
                            f'{chosen.name} cannot be used by signing in.', kind='config')
    if chosen.needs_key and not key and not use_sign_in:
        where = ' or '.join(f'${name}' for name in chosen.key_env)
        sign_in = f', or sign in ({OAUTH[preset].name})' if signs_in(preset) else ''
        raise ProviderError(f'{chosen.name} needs an API key: set {where}, keep one in the system '
                            f'keychain{sign_in}.',
                            kind='auth')
    oauth = OAUTH.get(preset)
    adapter = oauth.adapter if use_sign_in and oauth and oauth.adapter else chosen.adapter
    provider = ADAPTERS[adapter](chosen, model, base_url=base_url,
                                        key=None if use_sign_in else key, headers=headers,
                                        context=context, timeout=timeout, retries=retries,
                                        signed_in=use_sign_in)
    learned = remembered(provider)
    provider.images = learned.get('images', True) if images is None else bool(images)
    if not context and isinstance(learned.get('context'), int):
        provider.context = min(provider.context, learned['context'])
    mode = learned.get('tools', 'native') if tool_calls == 'auto' else tool_calls
    return JsonText(provider) if mode == 'json-text' else provider


PROBE_TOOL = {'name': 'record_number', 'description': 'Record a number.',
              'parameters': {'type': 'object', 'properties': {'number': {'type': 'integer', 'description': 'The number.'}},
                             'required': ['number'], 'additionalProperties': False}}
_REDDISH = ('red', 'crimson', 'scarlet', 'maroon', 'rouge', 'rojo', 'rot')


def probe_png(size=64, colour=(220, 30, 30)):
    """A small solid-colour PNG, made without any imaging library."""
    rows = (b'\x00' + bytes(colour) * size) * size

    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xffffffff)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', size, size, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(rows)) + chunk(b'IEND', b''))


def test_connection(provider, *, cancel=None):
    """Whether the server answers, whether the model calls tools ('native' or 'json-text')
    and whether it reads images; remembered for the model. Never raises a ProviderError
    except Cancelled: problems are in the report's ``error``."""
    inner = getattr(provider, 'inner', provider)
    started = time.monotonic()
    report = {'provider': inner.preset.id, 'model': inner.model, 'base_url': inner.base_url,
              'where': inner.where, 'reachable': False}

    def done(error=None):
        if error is not None:
            report['error'] = str(error)
        report['seconds'] = round(time.monotonic() - started, 1)
        facts = {key: report[key] for key in ('tools', 'images') if key in report}
        if facts:
            remember(inner, **facts)
        return report

    try:
        models = inner.list_models(cancel=cancel)
        report.update(reachable=True, models=models[:200])
        if inner.model and models and inner.model not in models and f'{inner.model}:latest' not in models:
            report['model_listed'] = False
        if inner.model in inner.new_models(cancel=cancel):
            report['model_note'] = f'{inner.model} is {NEW_MODEL_NOTE}.'
    except Cancelled:
        raise
    except ProviderError as error:
        report['models_error'] = str(error)
        if error.kind in ('auth', 'network', 'quota'):
            return done(error)
    if not inner.model:
        return done('Choose a model to test tool calls and images.')
    known = inner.capabilities(cancel=cancel)
    if known.get('context'):
        report['context'] = known['context']
    try:
        reply = inner.complete('You are testing a tool connection. Call tools when asked.',
                               [user('Call the tool record_number with the number 7. Do not answer in text.')],
                               [PROBE_TOOL], max_tokens=400, cancel=cancel)
        report['reachable'] = True
        called = next((call for call in reply.tool_calls if call.name == PROBE_TOOL['name']), None)
        native = called is not None and str(called.arguments.get('number')).strip() in ('7', '7.0')
        report['tools'] = 'native' if native else 'json-text'
        if not native:
            report['tools_note'] = ('The model answered without calling the test tool; Summit will describe the '
                                    'tools in text instead (json-text).')
    except Cancelled:
        raise
    except ProviderError as error:
        if error.kind == 'no_tools' or (known.get('tools') is False and error.kind == 'bad_request'):
            report.update(reachable=True, tools='json-text', tools_note=str(error))
        else:
            return done(error)
    if known.get('images') is False:
        report.update(images=False, images_note='The server says the model has no vision.')
        return done()
    try:
        reply = inner.complete('Answer with one word.', [user('What colour fills this picture? One word.',
                                                              image(probe_png(), 'image/png', width=64, height=64))],
                               (), max_tokens=200, cancel=cancel)
        seen = reply.text.strip().casefold()
        report['images'] = any(word in seen for word in _REDDISH)
        if not report['images']:
            report['images_note'] = f'Shown a red picture, the model answered {reply.text.strip()[:60]!r}.'
    except Cancelled:
        raise
    except ProviderError as error:
        if error.kind in ('no_images', 'bad_request'):
            report.update(images=False, images_note=str(error))
        else:
            return done(error)
    return done()
