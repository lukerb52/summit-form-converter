"""Signing in to a provider instead of pasting a key (``llm_providers`` OAuth).

Every test here stays on this machine: the authorize page is never opened, the
loopback callback is reached with a plain HTTP connection to 127.0.0.1, and the
token endpoint is ``llmfakes.FakeServer``, so the real PKCE, HTTP, store and
refresh code runs without a provider. No test leaves a token behind.
"""
import base64
import hashlib
import http.client
import json
import os
from pathlib import Path
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import llm_providers as llm
from llmfakes import FakeServer

TOKEN = 'oauth-access-token-abcdef123456'


def jwt(claims):
    """An unsigned JWT carrying ``claims``, as OpenAI's id token carries them."""
    def part(value):
        return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip('=')
    return f'{part({"alg": "none"})}.{part(claims)}.signature'


class _FakeKeyring:
    """A system keychain, for the machines that have one."""

    def __init__(self):
        self.kept = {}

    def get_password(self, service, name):
        return self.kept.get((service, name))

    def set_password(self, service, name, value):
        self.kept[(service, name)] = value

    def delete_password(self, service, name):
        self.kept.pop((service, name), None)


class SignInTestCase(unittest.TestCase):
    """A fake token endpoint, no keychain, no keys in the environment and no tokens
    left over. One server serves a whole class and is emptied before each test."""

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
        blank = {name: '' for preset in llm.PRESETS.values() for name in preset.key_env}
        # The token file too: a sign-in outlives a run now, so without this a signed-in
        # developer would be testing against their own credentials.
        self.enterContext(patch.dict(os.environ, {**blank, 'SUMMIT_AI_MODELS_FILE': str(self.models_file),
                                                  'SUMMIT_AI_TOKENS_FILE':
                                                      str(Path(folder.name) / 'ai-sign-in.json')}))
        self.enterContext(patch.object(llm, '_keyring', lambda: None))
        llm._session_keys.clear()
        llm._session_tokens.clear()
        self.addCleanup(llm._session_keys.clear)
        self.addCleanup(llm._session_tokens.clear)

    # -- the pieces a test needs ------------------------------------------------------

    def oauth(self, **extra):
        """A sign-in like Claude's, with this machine's fake server as its token endpoint."""
        settings = {'client_id': 'test-client-id', 'authorize_url': 'https://example.invalid/authorize',
                    'token_url': self.server.url + '/token',
                    'scopes': ('user:profile', 'user:inference'), 'json_body': True}
        return llm.OAuth('anthropic', 'Sign in with Claude (test)', **{**settings, **extra})

    def start(self, oauth=None, **options):
        """A sign-in on a free port, stopped again however the test ends."""
        sign_in = llm.SignIn(oauth or self.oauth(), **{'open_browser': False, 'port': 0, **options})
        self.addCleanup(sign_in.cancel)
        return sign_in

    def callback(self, sign_in, query):
        """Visit the loopback address the provider would be sent to, as the browser does.

        A plain connection, not urllib: the sandbox's proxy must not see this.
        """
        port = urlsplit(sign_in.redirect).port
        connection = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
        try:
            connection.request('GET', f'{sign_in.oauth.path}?{query}')
            answer = connection.getresponse()
            return answer.status, answer.read().decode('utf-8')
        finally:
            connection.close()

    def token_answer(self, **extra):
        """Queue what the token endpoint says when the swap works."""
        self.server.add_json({'access_token': TOKEN, 'refresh_token': 'refresh-me', 'expires_in': 3600,
                              'account': {'email_address': 'person@example.com'}, **extra})

    @property
    def sent(self):
        """The one request the token endpoint received."""
        self.assertEqual(len(self.server.requests), 1)
        return self.server.requests[0]

    def free(self, port):
        """True when nothing is listening on ``port`` any more."""
        with socket.socket() as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind(('127.0.0.1', port))
            except OSError:
                return False
        return True

    def wait_free(self, port):
        """Wait for a stopped sign-in to let go of its port (its thread polls every 0.2s)."""
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if self.free(port):
                return
            time.sleep(0.02)
        self.fail(f'localhost:{port} is still held after the sign-in stopped.')


class AuthorizeUrlTests(SignInTestCase):
    def test_the_page_asks_for_a_code_with_a_pkce_challenge_of_the_verifier(self):
        sign_in = self.start()
        parts = urlsplit(sign_in.url)
        self.assertEqual(f'{parts.scheme}://{parts.netloc}{parts.path}', 'https://example.invalid/authorize')
        query = {key: value[0] for key, value in parse_qs(parts.query).items()}
        self.assertEqual(query['response_type'], 'code')
        self.assertEqual(query['client_id'], 'test-client-id')
        self.assertEqual(query['code_challenge_method'], 'S256')
        self.assertEqual(query['scope'], 'user:profile user:inference')
        digest = hashlib.sha256(sign_in.verifier.encode()).digest()
        self.assertEqual(query['code_challenge'], base64.urlsafe_b64encode(digest).decode().rstrip('='))
        self.assertEqual(len(query['code_challenge']), 43)
        self.assertNotIn('=', query['code_challenge'])
        self.assertEqual(query['state'], sign_in.state)
        self.assertGreaterEqual(len(sign_in.state), 16)

    def test_the_redirect_carries_the_port_actually_being_listened_on(self):
        sign_in = self.start()
        port = urlsplit(sign_in.redirect).port
        self.assertNotEqual(port, 0)
        self.assertEqual(sign_in.redirect, f'http://localhost:{port}/callback')
        query = parse_qs(urlsplit(sign_in.url).query)
        self.assertEqual(query['redirect_uri'][0], sign_in.redirect)
        self.assertFalse(self.free(port))  # it really is listening there

    def test_every_sign_in_gets_its_own_verifier_and_state(self):
        first, second = self.start(), self.start()
        self.assertNotEqual(first.verifier, second.verifier)
        self.assertNotEqual(first.state, second.state)

    def test_a_provider_that_shows_a_code_is_asked_to(self):
        pasteable = parse_qs(urlsplit(self.start(self.oauth(paste=True)).url).query)
        self.assertEqual(pasteable['code'][0], 'true')
        self.assertNotIn('code', parse_qs(urlsplit(self.start().url).query))

    def test_the_browser_is_opened_only_when_it_is_asked_for(self):
        with patch.object(llm.webbrowser, 'open', return_value=True) as opened:
            self.start(open_browser=False)
            opened.assert_not_called()
            sign_in = self.start(open_browser=True)
            opened.assert_called_once_with(sign_in.url)

    def test_a_machine_without_a_browser_says_so_instead_of_failing(self):
        sign_in = self.start()
        with patch.object(llm.webbrowser, 'open', side_effect=OSError('no browser')):
            self.assertIs(sign_in.open(), False)
        with patch.object(llm.webbrowser, 'open', return_value=True):
            self.assertIs(sign_in.open(), True)


class CallbackTests(SignInTestCase):
    def test_a_code_on_the_loopback_address_becomes_a_kept_sign_in(self):
        self.token_answer()
        sign_in = self.start()
        status, page = self.callback(sign_in, f'code=the-code&state={sign_in.state}')
        self.assertEqual(status, 200)
        self.assertIn('Summit is signed in', page)
        self.assertIn('close this tab', page)
        kept = sign_in.wait()
        self.assertEqual(kept, llm.signed_in('anthropic'))
        self.assertEqual(kept['provider'], 'anthropic')
        self.assertEqual(kept['where'], 'this session')
        self.assertEqual(kept['account'], 'person@example.com')
        self.assertEqual(kept['scopes'], 'user:profile user:inference')
        self.assertIs(kept['refreshes'], True)
        self.assertGreater(kept['expires_in'], 3500)
        self.addCleanup(llm.forget_tokens, 'anthropic')

    def test_the_token_endpoint_is_given_the_code_the_verifier_and_no_secret(self):
        self.token_answer()
        sign_in = self.start()
        self.callback(sign_in, f'code=the-code&state={sign_in.state}')
        sign_in.wait()
        self.addCleanup(llm.forget_tokens, 'anthropic')
        request = self.sent
        self.assertEqual(request['method'], 'POST')
        self.assertEqual(request['headers']['content-type'], 'application/json')
        body = request['body']
        self.assertEqual(body['grant_type'], 'authorization_code')
        self.assertEqual(body['code'], 'the-code')
        self.assertEqual(body['code_verifier'], sign_in.verifier)
        self.assertEqual(body['redirect_uri'], sign_in.redirect)
        self.assertEqual(body['client_id'], 'test-client-id')
        self.assertNotIn('client_secret', body)
        self.assertNotIn('secret', json.dumps(body).casefold())

    def test_a_provider_that_wants_a_form_gets_a_form(self):
        self.token_answer()
        sign_in = self.start(self.oauth(json_body=False))
        self.callback(sign_in, f'code=the-code&state={sign_in.state}')
        sign_in.wait()
        self.addCleanup(llm.forget_tokens, 'anthropic')
        request = self.sent
        self.assertEqual(request['headers']['content-type'], 'application/x-www-form-urlencoded')
        self.assertIsNone(request['body'])  # not JSON at all
        form = {key: value[0] for key, value in parse_qs(request['raw']).items()}
        self.assertEqual(form['grant_type'], 'authorization_code')
        self.assertEqual(form['code'], 'the-code')
        self.assertEqual(form['code_verifier'], sign_in.verifier)
        self.assertEqual(form['redirect_uri'], sign_in.redirect)
        self.assertEqual(form['client_id'], 'test-client-id')
        self.assertNotIn('client_secret', form)


class RefusalTests(SignInTestCase):
    """Nothing is kept unless the whole swap worked."""

    def nothing_kept(self):
        self.assertEqual(llm.find_tokens('anthropic'), (None, ''))
        self.assertEqual(llm.signed_in('anthropic'), {})

    def test_a_person_who_says_no_is_reported_and_nothing_is_kept(self):
        sign_in = self.start()
        status, page = self.callback(sign_in, 'error=access_denied&error_description=You+said+no')
        self.assertEqual(status, 400)
        self.assertIn('was not signed in', page)
        self.assertIn('You said no', page)
        with self.assertRaises(llm.ProviderError) as caught:
            sign_in.wait()
        self.assertEqual(caught.exception.kind, 'auth')
        self.assertIn('You said no', str(caught.exception))
        self.assertEqual(self.server.requests, [])  # no code was ever swapped
        self.nothing_kept()

    def test_a_code_for_somebody_elses_request_is_refused(self):
        sign_in = self.start()
        self.callback(sign_in, 'code=not-mine&state=somebody-elses-state')
        with self.assertRaises(llm.ProviderError) as caught:
            sign_in.wait()
        self.assertEqual(caught.exception.kind, 'auth')
        self.assertIn('different request', str(caught.exception))
        self.assertEqual(self.server.requests, [])
        self.nothing_kept()

    def test_a_callback_without_a_code_is_refused(self):
        sign_in = self.start()
        self.callback(sign_in, f'state={sign_in.state}')
        with self.assertRaises(llm.ProviderError) as caught:
            sign_in.wait()
        self.assertIn('no code', str(caught.exception))
        self.assertEqual(self.server.requests, [])
        self.nothing_kept()

    def test_a_token_endpoint_that_refuses_the_code_keeps_nothing(self):
        self.server.add_json({'error': 'invalid_grant', 'error_description': 'That code is spent.'}, status=400)
        sign_in = self.start()
        self.callback(sign_in, f'code=spent&state={sign_in.state}')
        with self.assertRaises(llm.ProviderError) as caught:
            sign_in.wait()
        self.assertEqual(caught.exception.status, 400)
        self.assertEqual(caught.exception.kind, 'bad_request')
        # OAuth puts the code in `error` and the sentence for the person in
        # `error_description`; the message carries both.
        self.assertIn('invalid_grant', str(caught.exception))
        self.assertIn('That code is spent.', str(caught.exception))
        self.nothing_kept()

    def test_a_token_answer_without_a_token_keeps_nothing(self):
        self.server.add_json({'token_type': 'Bearer', 'expires_in': 3600})
        sign_in = self.start()
        self.callback(sign_in, f'code=the-code&state={sign_in.state}')
        with self.assertRaises(llm.ProviderError) as caught:
            sign_in.wait()
        self.assertEqual(caught.exception.kind, 'auth')
        self.assertIn('access token', str(caught.exception))
        self.nothing_kept()


class PasteTests(SignInTestCase):
    def test_a_pasted_code_and_state_signs_in_without_listening(self):
        self.token_answer()
        sign_in = self.start(self.oauth(paste=True), listen=False)
        self.assertEqual(sign_in.redirect, 'http://localhost:0/callback')  # nothing was bound
        self.assertIsNone(sign_in.answer())
        kept = sign_in.finish(f'pasted-code#{sign_in.state}')
        self.addCleanup(llm.forget_tokens, 'anthropic')
        self.assertEqual(kept['provider'], 'anthropic')
        self.assertEqual(kept['where'], 'this session')
        self.assertEqual(self.sent['body']['code'], 'pasted-code')

    def test_a_pasted_code_without_its_state_is_refused(self):
        # Claude's page shows `code#state`; the state half is what proves the code
        # belongs to this sign-in, so half a paste is refused, not exchanged.
        self.token_answer()
        sign_in = self.start(self.oauth(paste=True), listen=False)
        with self.assertRaises(llm.ProviderError) as caught:
            sign_in.finish('  pasted-code  ')
        self.assertIn('#state', str(caught.exception))
        self.assertEqual(self.server.requests, [])
        self.assertEqual(llm.find_tokens('anthropic'), (None, ''))

    def test_a_pasted_code_for_another_request_is_refused(self):
        sign_in = self.start(self.oauth(paste=True), listen=False)
        with self.assertRaises(llm.ProviderError) as caught:
            sign_in.finish('pasted-code#somebody-elses-state')
        self.assertIn('different request', str(caught.exception))
        self.assertEqual(self.server.requests, [])
        self.assertEqual(llm.find_tokens('anthropic'), (None, ''))

    def test_an_empty_paste_asks_for_the_code(self):
        sign_in = self.start(self.oauth(paste=True), listen=False)
        for pasted in ('', '   ', None):
            with self.subTest(pasted=pasted), self.assertRaises(llm.ProviderError) as caught:
                sign_in.finish(pasted)
            self.assertEqual(caught.exception.kind, 'auth')
            self.assertIn('Paste the code', str(caught.exception))
        self.assertEqual(self.server.requests, [])


class WaitingTests(SignInTestCase):
    def test_a_browser_that_never_comes_back_times_out_and_frees_the_port(self):
        sign_in = self.start(timeout=1)
        port = urlsplit(sign_in.redirect).port
        started = time.monotonic()
        with self.assertRaises(llm.ProviderError) as caught:
            sign_in.wait()
        self.assertEqual(caught.exception.kind, 'auth')
        self.assertIn('timed out', str(caught.exception))
        self.assertLess(time.monotonic() - started, 3)
        self.wait_free(port)
        self.assertEqual(llm.find_tokens('anthropic'), (None, ''))

    def test_the_timeout_can_be_given_to_wait_itself(self):
        sign_in = self.start(timeout=300)
        with self.assertRaises(llm.ProviderError):
            sign_in.wait(timeout=0.2)

    def test_cancelling_while_waiting_raises_cancelled_and_frees_the_port(self):
        sign_in = self.start(timeout=30)
        port = urlsplit(sign_in.redirect).port
        threading.Timer(0.1, sign_in.cancel).start()
        with self.assertRaises(llm.Cancelled) as caught:
            sign_in.wait()
        self.assertEqual(caught.exception.kind, 'cancelled')
        self.assertIn('stopped', str(caught.exception))
        self.wait_free(port)

    def test_the_port_is_free_for_the_next_attempt(self):
        first = self.start(timeout=1)
        port = urlsplit(first.redirect).port
        first.cancel()
        self.wait_free(port)
        second = self.start(port=port)
        self.assertEqual(urlsplit(second.redirect).port, port)

    def test_a_port_somebody_else_holds_is_explained(self):
        held = self.start()
        port = urlsplit(held.redirect).port
        with self.assertRaises(llm.ProviderError) as caught:
            llm.SignIn(self.oauth(), open_browser=False, port=port)
        self.assertEqual(caught.exception.kind, 'config')
        self.assertIn(str(port), str(caught.exception))
        self.assertIn('pasted code', str(caught.exception))


class StoreTests(SignInTestCase):
    def test_a_sign_in_is_kept_found_described_and_forgotten(self):
        self.assertEqual(llm.find_tokens('anthropic'), (None, ''))
        self.assertEqual(llm.signed_in('anthropic'), {})
        tokens = {'access_token': TOKEN, 'refresh_token': 'refresh-me', 'scope': 'user:inference',
                  'account': 'person@example.com', 'expires_at': time.time() + 3600}
        self.assertEqual(llm.store_tokens('anthropic', tokens), 'this session')
        found, where = llm.find_tokens('anthropic')
        self.assertEqual(found['access_token'], TOKEN)
        self.assertEqual(where, 'this session')
        self.assertEqual(llm.signed_in('anthropic'),
                         {'provider': 'anthropic', 'where': 'this session', 'account': 'person@example.com',
                          'scopes': 'user:inference', 'expires_in': 3599, 'refreshes': True})
        llm.forget_tokens('anthropic')
        self.assertEqual(llm.find_tokens('anthropic'), (None, ''))
        self.assertEqual(llm.signed_in('anthropic'), {})

    def test_what_a_person_is_told_never_holds_the_token(self):
        llm.store_tokens('anthropic', {'access_token': TOKEN, 'refresh_token': 'refresh-me'})
        self.addCleanup(llm.forget_tokens, 'anthropic')
        told = llm.signed_in('anthropic')
        self.assertNotIn(TOKEN, json.dumps(told))
        self.assertNotIn('refresh-me', json.dumps(told))
        self.assertNotIn('access_token', told)
        self.assertIsNone(told['expires_in'])  # a token with no end date
        self.assertIs(told['refreshes'], True)

    def test_one_provider_never_sees_anothers_sign_in(self):
        llm.store_tokens('anthropic', {'access_token': TOKEN})
        self.addCleanup(llm.forget_tokens, 'anthropic')
        self.assertEqual(llm.find_tokens('openai'), (None, ''))
        self.assertEqual(llm.access_token('openai'), '')

    def test_staying_signed_in_without_a_keychain_keeps_a_private_file(self):
        # `keyring` is optional and usually missing; losing the sign-in at every restart
        # is what made a signed-in person meet “needs an API key” again.
        kept = {'access_token': TOKEN, 'refresh_token': 'refresh-me', 'account': 'april@example.com'}
        self.assertEqual(llm.store_tokens('anthropic', kept, keychain=True), llm.KEPT_IN_FILE)
        self.addCleanup(llm.forget_tokens, 'anthropic')
        self.assertTrue(llm.tokens_file().exists())
        if os.name != 'nt':
            self.assertEqual(llm.tokens_file().stat().st_mode & 0o777, 0o600, 'nobody else may read it')

        llm._session_tokens.clear()          # as if Summit had been closed and opened again
        found, where = llm.find_tokens('anthropic')
        self.assertEqual(found['access_token'], TOKEN)
        self.assertEqual(where, llm.KEPT_IN_FILE)
        self.assertEqual(llm.signed_in('anthropic')['where'], llm.KEPT_IN_FILE)
        self.assertEqual(llm.signed_in_where(), llm.KEPT_IN_FILE)

        llm.forget_tokens('anthropic')
        self.assertEqual(llm.find_tokens('anthropic'), (None, ''))
        self.assertEqual(json.loads(llm.tokens_file().read_text()), {})

    def test_one_providers_file_sign_in_leaves_anothers_alone(self):
        llm.store_tokens('anthropic', {'access_token': TOKEN}, keychain=True)
        llm.store_tokens('openai', {'access_token': 'other-token'}, keychain=True)
        self.addCleanup(llm.forget_tokens, 'openai')
        llm._session_tokens.clear()
        llm.forget_tokens('anthropic')
        self.assertEqual(llm.find_tokens('anthropic'), (None, ''))
        self.assertEqual(llm.find_tokens('openai')[0]['access_token'], 'other-token')

    def test_not_staying_signed_in_writes_no_file_at_all(self):
        llm.store_tokens('anthropic', {'access_token': TOKEN})
        self.addCleanup(llm.forget_tokens, 'anthropic')
        self.assertFalse(llm.tokens_file().exists(), 'this session only means memory only')
        llm._session_tokens.clear()
        self.assertEqual(llm.find_tokens('anthropic'), (None, ''))

    def test_a_keychain_is_used_when_this_machine_has_one(self):
        ring = _FakeKeyring()
        with patch.object(llm, '_keyring', lambda: ring):
            self.assertEqual(llm.store_tokens('anthropic', {'access_token': TOKEN}, keychain=True),
                             'the system keychain')
            self.assertFalse(llm.tokens_file().exists(), 'the keychain is enough')
            llm._session_tokens.clear()
            self.assertEqual(llm.find_tokens('anthropic')[1], 'the system keychain')
            llm.forget_tokens('anthropic')
            self.assertEqual(llm.find_tokens('anthropic'), (None, ''))

    def test_a_sign_in_with_no_token_is_refused(self):
        for empty in ({}, None, {'refresh_token': 'refresh-me'}, {'access_token': ''}):
            with self.subTest(empty=empty), self.assertRaises(llm.ProviderError) as caught:
                llm.store_tokens('anthropic', empty)
            self.assertEqual(caught.exception.kind, 'auth')
            self.assertIn('no token', str(caught.exception))
        self.assertEqual(llm.find_tokens('anthropic'), (None, ''))

    def test_summit_offers_claudes_and_chatgpts_sign_ins(self):
        self.assertIs(llm.signs_in('anthropic'), True)
        self.assertIs(llm.signs_in('openai'), True)
        self.assertEqual([offer.preset for offer in llm.sign_ins()], ['anthropic', 'openai'])
        self.assertIs(llm.signs_in('ollama'), False)
        self.assertIsNone(llm.oauth_for('ollama'))
        # Claude's own numbers, as a working client sends them: the code comes back on
        # Claude's own page (so Summit never listens on a port), the token endpoint is
        # platform.claude.com and takes a form, and the scopes are Claude Code's.
        claude = llm.oauth_for('anthropic')
        self.assertEqual(claude.authorize_url, 'https://claude.ai/oauth/authorize')
        self.assertEqual(claude.token_url, 'https://platform.claude.com/v1/oauth/token')
        self.assertEqual(claude.redirect, 'https://platform.claude.com/oauth/code/callback')
        self.assertIs(claude.listens, False)
        self.assertIs(claude.paste, True)
        self.assertIs(claude.json_body, False)
        self.assertEqual(claude.scopes, ('user:profile', 'user:inference', 'user:sessions:claude_code',
                                         'user:mcp_servers', 'user:file_upload'))
        self.assertEqual(claude.headers['anthropic-beta'], 'oauth-2025-04-20')
        self.assertIn('Claude Code', claude.system_prefix)
        # ChatGPT's, as the Codex CLI sends them: the browser comes back to localhost:1455.
        chatgpt = llm.oauth_for('openai')
        self.assertEqual(chatgpt.client_id, 'app_EMoamEEZ73f0CkXaXp7hrann')
        self.assertEqual(chatgpt.redirect, 'http://localhost:1455/auth/callback')
        self.assertIs(chatgpt.listens, True)
        self.assertEqual(chatgpt.base_url, 'https://chatgpt.com/backend-api/codex')
        self.assertEqual(chatgpt.adapter, 'codex')
        self.assertEqual(chatgpt.headers, {'originator': 'codex_cli_rs'})

    def test_chatgpts_authorize_url_carries_what_codex_sends(self):
        attempt = llm.start_sign_in('openai', open_browser=False, port=0)
        self.addCleanup(attempt.cancel)
        self.assertIs(attempt.listens, True, 'the browser comes back to Summit itself')
        query = parse_qs(urlsplit(attempt.url).query)
        self.assertEqual(query['client_id'], ['app_EMoamEEZ73f0CkXaXp7hrann'])
        self.assertEqual(query['scope'], ['openid profile email offline_access'])
        self.assertEqual(query['id_token_add_organizations'], ['true'])
        self.assertEqual(query['codex_cli_simplified_flow'], ['true'])
        self.assertEqual(query['originator'], ['codex_cli_rs'])
        self.assertNotIn('code', query, 'no code to paste: the callback carries it')
        self.assertEqual(query['redirect_uri'], [attempt.redirect])

    def test_claudes_authorize_url_carries_what_the_provider_expects(self):
        attempt = llm.start_sign_in('anthropic', open_browser=False)
        self.addCleanup(attempt.cancel)
        self.assertIs(attempt.listens, False, 'no loopback server for a pasted code')
        query = parse_qs(urlsplit(attempt.url).query)
        self.assertEqual(query['client_id'], ['9d1c250a-e61b-44d9-88ed-5944d1962f5e'])
        self.assertEqual(query['redirect_uri'], ['https://platform.claude.com/oauth/code/callback'])
        self.assertEqual(query['response_type'], ['code'])
        self.assertEqual(query['code'], ['true'], 'ask Claude to show the code to paste')
        self.assertEqual(query['code_challenge_method'], ['S256'])
        self.assertEqual(query['scope'], ['user:profile user:inference user:sessions:claude_code '
                                          'user:mcp_servers user:file_upload'])
        self.assertEqual(query['state'], [attempt.state])

    def test_a_provider_with_no_sign_in_says_which_ones_have_one(self):
        with self.assertRaises(llm.ProviderError) as caught:
            llm.start_sign_in('ollama')
        self.assertEqual(caught.exception.kind, 'config')
        message = str(caught.exception)
        self.assertIn('Ollama', message)
        self.assertIn('use an API key', message)
        self.assertIn('anthropic', message)
        self.assertIn('openai', message)

    def test_chatgpts_tokens_say_which_account_a_request_must_name(self):
        claims = {'email': 'casey@example.com',
                  'https://api.openai.com/auth': {'chatgpt_account_id': 'acct-123', 'chatgpt_plan_type': 'plus'}}
        self.server.add_json({'access_token': TOKEN, 'refresh_token': 'refresh-me', 'expires_in': 3600,
                              'id_token': jwt(claims)})
        sign_in = self.start(llm.OAuth('openai', 'Sign in with ChatGPT (test)', client_id='app_test',
                                       authorize_url='https://example.invalid/authorize',
                                       token_url=self.server.url + '/token', account_header='chatgpt-account-id'))
        self.callback(sign_in, f'code=the-code&state={sign_in.state}')
        who = sign_in.wait(5)
        self.assertEqual(who['account'], 'casey@example.com')
        tokens, _where = llm.find_tokens('openai')
        self.addCleanup(llm.forget_tokens, 'openai')
        self.assertEqual(tokens['account_id'], 'acct-123')

    def test_a_token_that_is_not_a_jwt_has_no_claims(self):
        for token in (None, '', 'opaque', 'a.!!!.c', 'a.' + jwt(['not', 'a', 'dict']).split('.')[1] + '.c'):
            with self.subTest(token=token):
                self.assertEqual(llm._jwt_claims(token), {})

    def test_a_sign_in_summit_cannot_use_yet_is_refused_with_its_note(self):
        unusable = llm.OAuth('openai', 'Sign in (test)', client_id='x', authorize_url='https://example.invalid/a',
                             token_url='https://example.invalid/t', works=False, note='Not yet: use a key.')
        with patch.dict(llm.OAUTH, {'openai': unusable}), self.assertRaises(llm.ProviderError) as caught:
            llm.start_sign_in('openai')
        self.assertEqual(caught.exception.kind, 'config')
        self.assertEqual(str(caught.exception), 'Not yet: use a key.')
        self.assertEqual(llm.find_tokens('openai'), (None, ''))


class RefreshTests(SignInTestCase):
    """``access_token`` hands out the token and renews it just before it runs out."""

    def keep(self, **extra):
        tokens = {'access_token': TOKEN, 'refresh_token': 'refresh-me',
                  'account': 'person@example.com', **extra}
        llm.store_tokens('anthropic', tokens)
        self.addCleanup(llm.forget_tokens, 'anthropic')
        return tokens

    def pointing_here(self):
        """Claude's sign-in, but with the fake server as its token endpoint."""
        return patch.dict(llm.OAUTH, {'anthropic': self.oauth()})

    def test_nobody_signed_in_gives_an_empty_token_so_a_key_can_be_used(self):
        self.assertEqual(llm.access_token('anthropic'), '')
        self.assertEqual(llm.access_token('ollama'), '')

    def test_a_fresh_token_is_handed_over_as_it_is(self):
        self.keep(expires_at=time.time() + 3600)
        self.assertEqual(llm.access_token('anthropic'), TOKEN)
        self.assertEqual(self.server.requests, [])  # nothing was renewed

    def test_a_token_with_no_end_date_is_handed_over_as_it_is(self):
        self.keep()
        self.assertEqual(llm.access_token('anthropic'), TOKEN)
        self.assertEqual(self.server.requests, [])

    def test_a_token_about_to_run_out_is_renewed_and_the_new_one_kept(self):
        self.keep(expires_at=time.time() + 30)  # inside the last minute
        self.server.add_json({'access_token': 'the-next-token', 'refresh_token': 'refresh-again',
                              'expires_in': 3600})
        with self.pointing_here():
            self.assertEqual(llm.access_token('anthropic'), 'the-next-token')
        body = self.sent['body']
        self.assertEqual(body['grant_type'], 'refresh_token')
        self.assertEqual(body['refresh_token'], 'refresh-me')
        self.assertEqual(body['client_id'], 'test-client-id')
        self.assertNotIn('client_secret', body)
        kept, _ = llm.find_tokens('anthropic')
        self.assertEqual(kept['access_token'], 'the-next-token')
        self.assertEqual(kept['refresh_token'], 'refresh-again')
        self.assertEqual(kept['account'], 'person@example.com')  # whose it is does not change
        self.assertGreater(llm.signed_in('anthropic')['expires_in'], 3500)

    def test_a_token_can_be_asked_for_without_renewing_it(self):
        self.keep(expires_at=time.time() + 30)
        with self.pointing_here():
            self.assertEqual(llm.access_token('anthropic', refresh=False), TOKEN)
        self.assertEqual(self.server.requests, [])

    def test_an_expired_token_with_nothing_to_renew_it_says_to_sign_in_again(self):
        self.keep(expires_at=time.time() - 10, refresh_token='')
        with self.pointing_here(), self.assertRaises(llm.ProviderError) as caught:
            llm.access_token('anthropic')
        self.assertEqual(caught.exception.kind, 'auth')
        self.assertIn('run out', str(caught.exception))
        self.assertIn('Sign in again', str(caught.exception))
        self.assertEqual(self.server.requests, [])

    def test_a_provider_with_no_sign_in_at_all_cannot_renew(self):
        llm.store_tokens('ollama', {'access_token': TOKEN, 'refresh_token': 'refresh-me',
                                    'expires_at': time.time() + 10})
        self.addCleanup(llm.forget_tokens, 'ollama')
        with self.assertRaises(llm.ProviderError) as caught:
            llm.access_token('ollama')
        self.assertIn('run out', str(caught.exception))


class SignedInProviderTests(SignInTestCase):
    """A provider driven by a sign-in instead of a key."""

    def keep(self, preset='anthropic', **extra):
        llm.store_tokens(preset, {'access_token': TOKEN, 'expires_at': time.time() + 3600, **extra})
        self.addCleanup(llm.forget_tokens, preset)

    def claude(self, **extra):
        return llm.make_provider('anthropic', 'claude-x', base_url=self.server.url, **extra)

    def test_a_signed_in_provider_sends_the_token_and_the_oauth_headers(self):
        self.keep()
        provider = self.claude()
        self.assertIs(provider.signed_in, True)
        self.assertIsNone(provider.key)
        self.assertEqual(provider.describe()['auth'], 'sign-in')
        headers = provider._auth()
        self.assertEqual(headers['Authorization'], f'Bearer {TOKEN}')
        self.assertEqual(headers['anthropic-beta'], 'oauth-2025-04-20')
        self.assertNotIn('x-api-key', headers)
        self.assertIn(TOKEN, provider.http.secrets)

    def test_a_key_describes_itself_as_a_key(self):
        provider = self.claude(key='k')
        self.assertIs(provider.signed_in, False)
        self.assertEqual(provider.describe()['auth'], 'key')
        self.assertEqual(provider._auth(), {'x-api-key': 'k'})

    def test_with_both_a_key_and_a_sign_in_auto_uses_the_key(self):
        self.keep()
        llm.store_key('anthropic', 'the-key')
        self.assertEqual(self.claude().describe()['auth'], 'key')
        self.assertEqual(self.claude()._auth(), {'x-api-key': 'the-key'})
        self.assertEqual(self.claude(auth='key')._auth(), {'x-api-key': 'the-key'})
        signed = self.claude(auth='sign-in')
        self.assertEqual(signed.describe()['auth'], 'sign-in')
        self.assertEqual(signed._auth()['Authorization'], f'Bearer {TOKEN}')

    def test_a_sign_in_is_used_when_there_is_no_key(self):
        self.keep()
        self.assertEqual(self.claude().describe()['auth'], 'sign-in')

    def test_asking_for_a_sign_in_nobody_made_is_refused(self):
        with self.assertRaises(llm.ProviderError) as caught:
            self.claude(auth='sign-in')
        self.assertEqual(caught.exception.kind, 'auth')
        self.assertIn('Nobody is signed in', str(caught.exception))

    def test_a_provider_with_no_key_is_told_it_can_sign_in_instead(self):
        with self.assertRaises(llm.ProviderError) as caught:
            self.claude()
        self.assertEqual(caught.exception.kind, 'auth')
        self.assertIn('Sign in with Claude', str(caught.exception))

    def test_a_chatgpt_sign_in_speaks_codex_and_names_the_account(self):
        self.keep('openai', account='casey@example.com', account_id='acct-123')
        provider = llm.make_provider('openai', 'gpt-5.5', auth='sign-in')
        self.assertIsInstance(provider, llm.CodexProvider)
        self.assertEqual(provider.base_url, 'https://chatgpt.com/backend-api/codex')
        self.assertEqual(provider.describe()['auth'], 'sign-in')
        headers = provider._headers()
        self.assertEqual(headers['Authorization'], f'Bearer {TOKEN}')
        self.assertEqual(headers['chatgpt-account-id'], 'acct-123', 'the id, never the e-mail')
        self.assertEqual(headers['originator'], 'codex_cli_rs')
        # A key still speaks Chat Completions to the API.
        self.assertIsInstance(llm.make_provider('openai', 'gpt-5.5', key='k'), llm.OpenAIProvider)

    def test_auth_must_be_one_of_the_three_ways(self):
        with self.assertRaises(llm.ProviderError) as caught:
            self.claude(key='k', auth='telepathy')
        self.assertEqual(caught.exception.kind, 'config')
        self.assertIn('auto, key or sign-in', str(caught.exception))

    def test_a_signed_in_request_identifies_itself_as_the_client_claude_expects(self):
        # Claude's edge refuses a subscription request whose system prompt does not open
        # with Claude Code's own line, so Summit's instructions come after it.
        self.keep()
        self.server.add_json({'content': [{'type': 'text', 'text': 'Hello.'}],
                              'usage': {'input_tokens': 1, 'output_tokens': 1}})
        provider = self.claude()
        self.assertEqual(provider.complete('Check the totals.', [llm.user('Hi.')]).text, 'Hello.')

        system = self.sent['body']['system']
        self.assertEqual(system[0]['text'], llm.CLAUDE_CODE_LINE)
        self.assertEqual(system[1]['text'], 'Check the totals.')
        self.assertNotIn('cache_control', system[0], 'Claude allows four breakpoints; this is not one')
        self.assertIn('cache_control', system[1])
        self.assertIn('beta=true', self.sent['path'])
        self.assertEqual(self.sent['headers']['anthropic-beta'], 'oauth-2025-04-20')

    def test_a_key_sends_only_summits_own_system_prompt(self):
        self.server.add_json({'content': [{'type': 'text', 'text': 'Hello.'}],
                              'usage': {'input_tokens': 1, 'output_tokens': 1}})
        self.claude(key='k').complete('Check the totals.', [llm.user('Hi.')])
        self.assertEqual([block['text'] for block in self.sent['body']['system']], ['Check the totals.'])
        self.assertNotIn('beta=true', self.sent['path'])

    def test_the_token_is_scrubbed_from_what_the_server_says_about_it(self):
        self.keep()
        self.server.add_json({'error': {'message': f'This token is no good: {TOKEN}.'}}, status=401)
        provider = self.claude()
        with self.assertRaises(llm.ProviderError) as caught:
            provider.complete('', [llm.user('Hello.')])
        message = str(caught.exception)
        self.assertEqual(caught.exception.kind, 'auth')
        self.assertNotIn(TOKEN, message)
        self.assertIn('[key]', message)
        self.assertEqual(self.sent['headers']['authorization'], f'Bearer {TOKEN}')
        self.assertNotIn('x-api-key', self.sent['headers'])


if __name__ == '__main__':
    unittest.main()
