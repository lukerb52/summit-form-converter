"""Update → is there a newer Summit on GitHub?

The window names the running version and how this copy was installed, and asks
GitHub's public releases API for the latest release only when the person opens it
or presses **Check again**. Summit never checks in the background. The request
carries no document data, account or key: it is one anonymous HTTPS GET.

Nothing is downloaded or installed here. A newer release opens in the browser,
pointing at the file that fits this install (the Windows Setup, the portable Linux
archive or the wheel). The package manager or ``git pull`` updates the other kinds.
"""
from __future__ import annotations

import json
import os
import re
import threading
import urllib.error
import urllib.request

from PyQt6.QtCore import QObject, Qt, pyqtSignal
from PyQt6.QtWidgets import (QDialog, QDialogButtonBox, QFormLayout, QLabel, QPushButton,
                             QTextBrowser, QVBoxLayout)

import appinfo
import prompter

REPOSITORY = 'lukerb52/summit-form-converter'
RELEASES_URL = f'https://github.com/{REPOSITORY}/releases'
LATEST_API = f'https://api.github.com/repos/{REPOSITORY}/releases/latest'
TIMEOUT = 15


# -- what is running -----------------------------------------------------------------------

def install_method(kind=None, *, nt=None, checkout=None):
    """How this copy was installed: 'windows', 'portable', 'package', 'checkout' or 'pip'."""
    kind = kind or appinfo.install_kind()
    nt = os.name == 'nt' if nt is None else nt
    if kind == 'frozen':
        return 'windows' if nt else 'portable'
    if kind == 'system-package':
        return 'package'
    if checkout is None:
        checkout = (appinfo.bundle_root() / 'pyproject.toml').is_file()
    return 'checkout' if checkout else 'pip'


METHOD_LABELS = {
    'windows': 'Windows installer',
    'portable': 'Portable Linux build',
    'package': 'System package (pacman / AUR)',
    'checkout': 'Source checkout',
    'pip': 'Python package (pip / pipx)',
}

HOW_TO_UPDATE = {
    'windows': 'Download the new Setup and run it. It upgrades this installation in place; '
               'your projects, settings and content packs stay.',
    'portable': 'Download the new archive, extract it and run its install.sh. It replaces this '
                'installation; your projects, settings and content packs stay.',
    'package': 'Update with your package manager or AUR helper (for example "yay -Syu").',
    'checkout': 'Pull the new release into this checkout ("git pull"), then restart Summit.',
    'pip': 'Install the new wheel with the same pip or pipx that installed this one '
           '(for example "pipx install --force <wheel>").',
}

# The release file that fits each method; the others update without one.
ASSET_PATTERNS = {
    'windows': re.compile(r'-setup\.exe$', re.I),
    'portable': re.compile(r'-linux-x86_64.*\.tar\.xz$', re.I),
    'pip': re.compile(r'\.whl$', re.I),
}


# -- what GitHub has -----------------------------------------------------------------------

def version_key(text):
    """'v1.2.10' → (1, 2, 10); trailing words after the numbers are ignored."""
    match = re.match(r'\s*v?(\d+(?:\.\d+)*)', str(text or ''))
    if not match:
        raise ValueError(f'"{text}" is not a version number.')
    parts = [int(part) for part in match.group(1).split('.')]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def is_newer(latest, current=appinfo.__version__):
    return version_key(latest) > version_key(current)


def parse_release(data):
    """The fields the window shows, from one GitHub release object."""
    if not isinstance(data, dict) or not data.get('tag_name'):
        raise ValueError('GitHub answered without a release.')
    return {
        'version': str(data['tag_name']).lstrip('vV'),
        'name': data.get('name') or data['tag_name'],
        'url': data.get('html_url') or RELEASES_URL,
        'notes': data.get('body') or '',
        'published': str(data.get('published_at') or '')[:10],
        'assets': [{'name': asset.get('name', ''), 'url': asset.get('browser_download_url', ''),
                    'size': asset.get('size') or 0}
                   for asset in data.get('assets') or [] if isinstance(asset, dict)],
    }


def fetch_latest(url=LATEST_API, timeout=TIMEOUT):
    """The latest published (non-draft, non-prerelease) release, or raise with a plain reason."""
    request = urllib.request.Request(url, headers={
        'Accept': 'application/vnd.github+json',
        'User-Agent': f'{appinfo.APP_ID}/{appinfo.__version__}',
        'X-GitHub-Api-Version': '2022-11-28'})
    from llm_providers import ssl_context      # certifi's CA file, for the portable build
    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ssl_context()))
    try:
        with opener.open(request, timeout=timeout) as response:
            return parse_release(json.loads(response.read().decode('utf-8')))
    except urllib.error.HTTPError as error:
        if error.code == 404:
            raise ValueError('No release has been published yet.') from error
        if error.code in (403, 429):
            raise ValueError('GitHub is limiting requests from this network; try again in a '
                             'few minutes.') from error
        raise ValueError(f'GitHub answered {error.code} {error.reason}.') from error
    except urllib.error.URLError as error:
        raise ValueError(f'Could not reach GitHub ({error.reason}).') from error
    except (TimeoutError, OSError) as error:
        raise ValueError(f'Could not reach GitHub ({error}).') from error
    except json.JSONDecodeError as error:
        raise ValueError('GitHub answered with something that is not a release.') from error


def asset_for(release, method):
    pattern = ASSET_PATTERNS.get(method)
    if pattern is None:
        return None
    return next((asset for asset in release['assets'] if pattern.search(asset['name'])), None)


# -- the window ----------------------------------------------------------------------------

class _Answer(QObject):
    """Carries the check's result from its thread back to the window's."""
    ready = pyqtSignal(object, str)


class UpdateDialog(QDialog):
    """The running version, how it was installed, and what GitHub has."""

    def __init__(self, parent=None, *, fetch=fetch_latest, check=True):
        super().__init__(parent)
        self.setWindowTitle('Update Summit Form Converter')
        self.setMinimumWidth(560)
        self.fetch = fetch
        self.method = install_method()
        self.release = None
        self.newer = False
        self._answer = _Answer(self)
        self._answer.ready.connect(self._show)

        layout = QVBoxLayout(self)
        facts = QFormLayout()
        self.version_label = QLabel(appinfo.__version__)
        self.method_label = QLabel(METHOD_LABELS[self.method])
        self.latest_label = QLabel('—')
        for label in (self.version_label, self.method_label, self.latest_label):
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        facts.addRow('This version:', self.version_label)
        facts.addRow('Installed as:', self.method_label)
        facts.addRow('Latest release:', self.latest_label)
        layout.addLayout(facts)

        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.notes = QTextBrowser()
        self.notes.setOpenExternalLinks(True)
        self.notes.setMinimumHeight(180)
        self.notes.hide()
        layout.addWidget(self.notes, 1)
        self.how = QLabel()
        self.how.setObjectName('muted')
        self.how.setWordWrap(True)
        self.how.hide()
        layout.addWidget(self.how)
        privacy = QLabel('Checking asks GitHub for the latest release; nothing about you or your '
                         'documents is sent, and Summit never checks by itself.')
        privacy.setObjectName('muted')
        privacy.setWordWrap(True)
        layout.addWidget(privacy)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        self.download_button = QPushButton('Download')
        self.download_button.setProperty('primary', True)
        self.download_button.clicked.connect(self.download)
        self.page_button = QPushButton('Open release page')
        self.page_button.clicked.connect(self.open_page)
        self.check_button = QPushButton('Check again')
        self.check_button.clicked.connect(self.check)
        for button in (self.download_button, self.page_button, self.check_button):
            buttons.addButton(button, QDialogButtonBox.ButtonRole.ActionRole)
        self.download_button.hide()
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        if check:
            self.check()
        else:
            self.status.setText('Press Check again to ask GitHub for the latest release.')

    def check(self):
        self.check_button.setEnabled(False)
        self.status.setText('Checking GitHub for the latest release…')
        self.latest_label.setText('…')

        fetch, answer = self.fetch, self._answer

        def work():
            try:
                result = (fetch(), '')
            except Exception as error:
                result = (None, str(error) or error.__class__.__name__)
            try:
                answer.ready.emit(*result)
            except RuntimeError:
                pass        # the window closed before GitHub answered

        threading.Thread(target=work, name='summit-update-check', daemon=True).start()

    def _show(self, release, error):
        self.check_button.setEnabled(True)
        self.release = release
        if release is None:
            self.newer = False
            self.latest_label.setText('unknown')
            self.status.setText(f'Could not check for updates: {error}')
            self.notes.hide()
            self.how.hide()
            self.download_button.hide()
            return
        try:
            self.newer = is_newer(release['version'])
        except ValueError:
            self.newer = False
        published = f' ({release["published"]})' if release['published'] else ''
        self.latest_label.setText(f'{release["version"]}{published}')
        if self.newer:
            self.status.setText(f'<b>{release["name"]} is available.</b> You have '
                                f'{appinfo.__version__}.')
            self.notes.setMarkdown(release['notes'] or 'No release notes.')
            self.notes.show()
            self.how.setText(HOW_TO_UPDATE[self.method])
            self.how.show()
            asset = asset_for(release, self.method)
            self.download_button.setVisible(asset is not None)
            if asset is not None:
                self.download_button.setToolTip(asset['name'])
            self.resize(self.width(), max(self.height(), self.sizeHint().height(), 480))
        else:
            self.status.setText('Summit is up to date.')
            self.notes.hide()
            self.how.hide()
            self.download_button.hide()

    def download(self):
        asset = asset_for(self.release, self.method) if self.release else None
        if asset is not None:
            _open(asset['url'])

    def open_page(self):
        _open(self.release['url'] if self.release else RELEASES_URL)


def _open(url):
    import bugreport
    return bugreport.open_url(url)


def show(parent):
    """Update in the menu bar."""
    dialog = UpdateDialog(parent, check=prompter.active() is None)
    prompter.exec_dialog(dialog, key='check_for_updates')
    return dialog
