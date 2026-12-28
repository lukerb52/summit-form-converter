"""Update in the menu bar: version, install type and the latest GitHub release (no network)."""
import io
import json
import os
import time
import unittest
import urllib.error
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PyQt6.QtWidgets import QApplication

import appinfo
import updates

RELEASE = {
    'tag_name': 'v9.2.0', 'name': 'Summit Form Converter 9.2.0',
    'html_url': 'https://github.com/lukerb52/summit-form-converter/releases/tag/v9.2.0',
    'body': '## Added\n\n- Something new', 'published_at': '2027-01-05T08:51:50Z',
    'assets': [
        {'name': 'summit-form-converter-9.2.0.tar.gz', 'browser_download_url': 'https://x/src.tar.gz'},
        {'name': 'SummitFormConverter-9.2.0-linux-x86_64-glibc2.35.tar.xz',
         'browser_download_url': 'https://x/linux.tar.xz'},
        {'name': 'SummitFormConverter-9.2.0-setup.exe', 'browser_download_url': 'https://x/setup.exe'},
        {'name': 'summit_form_converter-9.2.0-py3-none-any.whl', 'browser_download_url': 'https://x/w.whl'},
    ]}


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class _Opener:
    def __init__(self, answer):
        self.answer, self.requests = answer, []

    def open(self, request, timeout=None):
        self.requests.append(request)
        if isinstance(self.answer, Exception):
            raise self.answer
        return _Response(json.dumps(self.answer).encode())


class VersionTests(unittest.TestCase):
    def test_versions_compare_as_numbers(self):
        self.assertEqual(updates.version_key('v1.2.10'), (1, 2, 10))
        self.assertEqual(updates.version_key('1.0'), updates.version_key('1.0.0'))
        self.assertTrue(updates.is_newer('1.0.10', '1.0.9'))
        self.assertFalse(updates.is_newer('v1.0.1', '1.0.1'))
        self.assertFalse(updates.is_newer('1.0.0', '1.0.1'))
        with self.assertRaises(ValueError):
            updates.version_key('latest')

    def test_install_methods_and_their_files(self):
        release = updates.parse_release(RELEASE)
        cases = {('frozen', True, False): ('windows', 'https://x/setup.exe'),
                 ('frozen', False, False): ('portable', 'https://x/linux.tar.xz'),
                 ('system-package', False, False): ('package', None),
                 ('source', False, True): ('checkout', None),
                 ('source', False, False): ('pip', 'https://x/w.whl')}
        for (kind, nt, checkout), (method, url) in cases.items():
            with self.subTest(kind=kind, nt=nt, checkout=checkout):
                found = updates.install_method(kind, nt=nt, checkout=checkout)
                self.assertEqual(found, method)
                self.assertIn(found, updates.METHOD_LABELS)
                self.assertIn(found, updates.HOW_TO_UPDATE)
                asset = updates.asset_for(release, found)
                self.assertEqual(asset and asset['url'], url)

    def test_this_checkout_is_a_source_checkout(self):
        self.assertEqual(updates.install_method(), 'checkout')


class FetchTests(unittest.TestCase):
    def fetch(self, answer):
        opener = _Opener(answer)
        with patch('updates.urllib.request.build_opener', return_value=opener):
            result = updates.fetch_latest()
        return result, opener.requests

    def test_reads_the_latest_release(self):
        release, requests = self.fetch(RELEASE)
        self.assertEqual(release['version'], '9.2.0')
        self.assertEqual(release['published'], '2027-01-05')
        self.assertEqual(len(release['assets']), 4)
        self.assertEqual(requests[0].full_url, updates.LATEST_API)
        self.assertIn(appinfo.__version__, requests[0].get_header('User-agent'))

    def test_failures_say_why(self):
        for error, words in (
                (urllib.error.HTTPError(updates.LATEST_API, 404, 'Not Found', {}, None), 'No release'),
                (urllib.error.HTTPError(updates.LATEST_API, 403, 'Forbidden', {}, None), 'limiting'),
                (urllib.error.URLError('no route'), 'Could not reach GitHub'),
                (TimeoutError('timed out'), 'Could not reach GitHub')):
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, words):
                self.fetch(error)
        with self.assertRaisesRegex(ValueError, 'without a release'):
            self.fetch({'message': 'odd'})


class DialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def dialog(self, fetch):
        dialog = updates.UpdateDialog(fetch=fetch)
        self.addCleanup(dialog.deleteLater)
        deadline = time.monotonic() + 5
        while not dialog.check_button.isEnabled() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.01)
        self.assertTrue(dialog.check_button.isEnabled())
        return dialog

    def test_shows_version_and_install_method(self):
        dialog = self.dialog(lambda: updates.parse_release(dict(RELEASE, tag_name=appinfo.__version__)))
        self.assertEqual(dialog.version_label.text(), appinfo.__version__)
        self.assertEqual(dialog.method_label.text(), updates.METHOD_LABELS['checkout'])
        self.assertIn('up to date', dialog.status.text())
        self.assertTrue(dialog.download_button.isHidden())

    def test_a_newer_release_shows_its_notes_and_how_to_update(self):
        dialog = self.dialog(lambda: updates.parse_release(RELEASE))
        self.assertTrue(dialog.newer)
        self.assertIn('9.2.0', dialog.status.text())
        self.assertIn('Something new', dialog.notes.toPlainText())
        self.assertEqual(dialog.how.text(), updates.HOW_TO_UPDATE['checkout'])
        self.assertTrue(dialog.download_button.isHidden())     # a checkout updates with git
        with patch('bugreport.open_url') as opened:
            dialog.open_page()
        opened.assert_called_once_with(RELEASE['html_url'])

    def test_the_windows_installer_offers_its_setup(self):
        with patch('updates.install_method', return_value='windows'):
            dialog = self.dialog(lambda: updates.parse_release(RELEASE))
        self.assertFalse(dialog.download_button.isHidden())
        with patch('bugreport.open_url') as opened:
            dialog.download()
        opened.assert_called_once_with('https://x/setup.exe')

    def test_a_failed_check_says_why(self):
        def fail():
            raise ValueError('Could not reach GitHub (no route).')
        dialog = self.dialog(fail)
        self.assertIn('no route', dialog.status.text())
        self.assertEqual(dialog.latest_label.text(), 'unknown')
        with patch('bugreport.open_url') as opened:
            dialog.open_page()
        opened.assert_called_once_with(updates.RELEASES_URL)


if __name__ == '__main__':
    unittest.main()
