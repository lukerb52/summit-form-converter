"""Report a problem, or ask for a feature, without leaving Summit.

A person who hits a bug rarely knows what a developer needs: which version, which
install, which step, what the document looked like. **Help → Report a problem or
request a feature…** collects all of it, shows it in full before anything leaves the
computer, and then opens either a new GitHub issue or the person's own email client
with the text already written. A picture of the window is saved beside the report so
it can be dragged into the issue or attached to the mail.

Nothing is sent by Summit itself: no network call, no telemetry, no background
report. The person presses the button, their browser or mail client opens, and they
decide whether to send it.

What goes in is deliberately narrow — the application's own facts (version, install
kind, operating system, which OCR tools are present, which step is open, how many
tables and open checks there are). Cell values never do, the document is named only
when the person leaves **Include the document's name** ticked, and no key, token or
sign-in is ever collected (`llm_providers` keeps those, and nothing here reads them).
"""
from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
import platform
import sys
import tempfile
from urllib.parse import quote, urlencode

from PyQt6.QtCore import QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                             QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QTextEdit,
                             QVBoxLayout)

import appinfo
import prompter

PROJECT_URL = 'https://github.com/lukerb52/summit-form-converter'
ISSUES_URL = f'{PROJECT_URL}/issues/new'
SUPPORT_EMAIL = 'luke@coldmail.xyz'

# A mailto: a desktop mail client will actually accept. Windows cuts the command line
# at about 2 000 characters, so the long form goes in the saved file instead.
MAILTO_LIMIT = 1800
# GitHub takes a far longer query, but an issue nobody can read helps nobody.
ISSUE_LIMIT = 6000

KINDS = (('Something went wrong', 'bug'), ('I would like a feature', 'feature'))
PROMPTS = {
    'bug': ('What went wrong?\n\nWhat were you doing, what did you expect, and what happened '
            'instead? Anything you can add about the document helps.'),
    'feature': ('What would you like Summit to do?\n\nWhat are you trying to get done, and how '
                'would you want it to work?'),
}


# -- what Summit knows about itself --------------------------------------------------------

def _qt_version():
    try:
        from PyQt6.QtCore import QT_VERSION_STR
        return QT_VERSION_STR
    except Exception:
        return 'unknown'


def _tools():
    """Which OCR tools this install can actually run, without starting any of them."""
    try:
        import dependency_manager as manager
    except Exception:
        return {}
    found = {}
    for name in ('tesseract', 'gs'):
        try:
            path = manager.tool_path(name) if hasattr(manager, 'tool_path') else None
        except Exception:
            path = None
        if path is None and hasattr(manager, '_bundled_tool_path'):
            try:
                path = manager._bundled_tool_path(name)
            except Exception:
                path = None
        found[name] = 'bundled with Summit' if path and 'ocr-tools' in str(path) else \
            'found' if path else 'not found'
    return found


def _document(window, include_name):
    """What the open document looks like, with its name only if that was agreed."""
    facts = {}
    bundle = getattr(window, 'bundle', None) or {}
    sheets = bundle.get('sheets') or {}
    if sheets:
        facts['tables'] = len(sheets)
        facts['rows'] = sum(max(0, len(rows) - 1) for rows in sheets.values())
    for key, label in (('pack', 'pack'), ('profile_id', 'profile')):
        value = bundle.get(key)
        if isinstance(value, dict):
            value = value.get('name') or value.get('id')
        if value:
            facts[label] = str(value)
    for attribute, label in (('current_pdf_path', 'document'), ('source_pdf_path', 'document')):
        path = getattr(window, attribute, None)
        if path and label not in facts:
            facts[label] = Path(path).name if include_name else '(not included)'
    checks = getattr(window, '_open_review_count', None)
    if callable(checks):
        try:
            facts['open checks'] = checks()
        except Exception:
            pass
    step = getattr(window, 'current_step_name', None)
    if callable(step):
        try:
            facts['step'] = step()
        except Exception:
            pass
    return facts


def collect(window=None, *, include_document=True):
    """The facts a report carries: this install, this machine, this document."""
    details = {
        'Summit': appinfo.__version__,
        'install': appinfo.install_kind(),
        'system': f'{platform.system()} {platform.release()}'.strip(),
        'machine': platform.machine(),
        'Python': platform.python_version(),
        'Qt': _qt_version(),
    }
    if sys.platform.startswith('linux'):
        details['desktop'] = os.environ.get('XDG_CURRENT_DESKTOP', '') or 'unknown'
    tools = _tools()
    if tools:
        details['OCR tools'] = ', '.join(f'{name}: {state}' for name, state in tools.items())
    if window is not None:
        details.update(_document(window, include_document))
    return details


# -- the report ----------------------------------------------------------------------------

def report_text(description, details, *, kind='bug', screenshot=None):
    """The whole report: what the person wrote first, then what Summit knows."""
    said = (description or '').strip() or '(nothing written yet)'
    lines = ['## What happened' if kind == 'bug' else '## What I would like', '', said, '',
             '## Summit', '']
    lines += [f'- {name}: {value}' for name, value in details.items()]
    if screenshot:
        lines += ['', f'A picture of the window is saved as `{Path(screenshot).name}`; '
                      'attach it to this report.']
    return '\n'.join(lines) + '\n'


def summary_line(description, kind='bug'):
    """The subject line: the person's first sentence, kept short."""
    first = ' '.join((description or '').strip().split())
    if not first:
        return 'Summit: a problem' if kind == 'bug' else 'Summit: a feature request'
    for stop in '.!?\n':
        head, mark, _rest = first.partition(stop)
        if mark:
            first = head
            break
    return (first[:72] + '…') if len(first) > 73 else first


def save_report(text, *, window=None, folder=None, screenshot=True):
    """Write the report (and a picture of the window) somewhere the person can find.

    Returns (folder, report path, screenshot path or None).
    """
    folder = Path(folder) if folder is not None else Path(tempfile.mkdtemp(prefix='summit-report-'))
    folder.mkdir(parents=True, exist_ok=True)
    report = folder / 'summit-report.md'
    report.write_text(text, encoding='utf-8')
    picture = None
    if screenshot and window is not None:
        picture = folder / 'summit-window.png'
        try:
            if not window.grab().save(str(picture), 'PNG'):
                picture = None
        except Exception:
            picture = None
    return folder, report, picture


# -- where it goes -------------------------------------------------------------------------

def issue_url(title, body, kind='bug'):
    """A new GitHub issue with the title and body already written."""
    query = urlencode({'title': title, 'body': body[:ISSUE_LIMIT],
                       'labels': 'bug' if kind == 'bug' else 'enhancement'}, quote_via=quote)
    return f'{ISSUES_URL}?{query}'


def mail_url(title, body, address=SUPPORT_EMAIL):
    """A mailto: the person's own mail client opens, with the report written in."""
    if len(body) > MAILTO_LIMIT:
        body = body[:MAILTO_LIMIT].rstrip() + '\n\n(The rest is in the saved report file.)\n'
    return f'mailto:{address}?' + urlencode({'subject': title, 'body': body}, quote_via=quote)


def open_url(url):
    """Hand a URL to the desktop; never under automation, which has no browser."""
    if prompter.active() is not None:
        return False
    return bool(QDesktopServices.openUrl(QUrl(url, QUrl.ParsingMode.TolerantMode)))


def show_folder(folder):
    if prompter.active() is not None:
        return False
    return bool(QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))))


# -- the dialog ----------------------------------------------------------------------------

class ReportDialog(QDialog):
    """Write what went wrong, see exactly what will be sent, then choose where."""

    def __init__(self, parent=None, window=None):
        super().__init__(parent)
        self.window = window if window is not None else parent
        self.setWindowTitle('Report a problem or request a feature')
        self.setMinimumWidth(620)
        self.sent_to = None          # 'github', 'email' or 'clipboard', for the caller
        self.folder = None
        layout = QVBoxLayout(self)
        layout.setSpacing(8)

        row = QHBoxLayout()
        self.kind_box = QComboBox()
        for label, value in KINDS:
            self.kind_box.addItem(label, value)
        self.kind_box.currentIndexChanged.connect(self._kind_chosen)
        row.addWidget(QLabel('This is:'))
        row.addWidget(self.kind_box, 1)
        layout.addLayout(row)

        self.description = QPlainTextEdit()
        self.description.setPlaceholderText(PROMPTS['bug'])
        self.description.setMinimumHeight(120)
        self.description.textChanged.connect(self._refresh)
        layout.addWidget(self.description)

        self.screenshot_box = QCheckBox('Include a picture of the Summit window')
        self.screenshot_box.setChecked(True)
        self.screenshot_box.toggled.connect(self._refresh)
        layout.addWidget(self.screenshot_box)
        self.document_box = QCheckBox('Include the document\u2019s file name')
        self.document_box.setChecked(True)
        self.document_box.setToolTip('The name only. Summit never sends the document, its pages '
                                     'or any cell value.')
        self.document_box.toggled.connect(self._refresh)
        layout.addWidget(self.document_box)

        layout.addWidget(QLabel('Everything that will be sent:'))
        self.preview = QTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setMinimumHeight(170)
        layout.addWidget(self.preview, 1)

        self.note = QLabel()
        self.note.setObjectName('muted')
        self.note.setWordWrap(True)
        layout.addWidget(self.note)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        self.github_button = QPushButton('Open a GitHub issue')
        self.github_button.setProperty('primary', True)
        self.github_button.clicked.connect(self.to_github)
        self.email_button = QPushButton('Send by email')
        self.email_button.clicked.connect(self.to_email)
        self.copy_button = QPushButton('Copy report')
        self.copy_button.clicked.connect(self.to_clipboard)
        for button in (self.github_button, self.email_button, self.copy_button):
            buttons.addButton(button, QDialogButtonBox.ButtonRole.ActionRole)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._refresh()

    # -- what it shows -----------------------------------------------------------------

    @property
    def kind(self):
        return self.kind_box.currentData() or 'bug'

    def _kind_chosen(self):
        self.description.setPlaceholderText(PROMPTS[self.kind])
        self._refresh()

    def details(self):
        return collect(self.window, include_document=self.document_box.isChecked())

    def text(self):
        return report_text(self.description.toPlainText(), self.details(), kind=self.kind,
                           screenshot='summit-window.png' if self.screenshot_box.isChecked() else None)

    def title(self):
        return summary_line(self.description.toPlainText(), self.kind)

    def _refresh(self):
        self.preview.setPlainText(self.text())
        written = bool(self.description.toPlainText().strip())
        self.note.setText('Write a line or two above first \u2014 without it nobody can act on the report.'
                          if not written else
                          'Nothing is sent until you press a button, and Summit never sends anything '
                          'by itself.')
        for button in (self.github_button, self.email_button):
            button.setEnabled(written)

    # -- where it goes -----------------------------------------------------------------

    def save(self):
        """Write the report and the picture, and remember where they went."""
        folder, report, picture = save_report(
            self.text(), window=self.window, screenshot=self.screenshot_box.isChecked())
        self.folder = folder
        return folder, report, picture

    def to_github(self):
        folder, _report, picture = self.save()
        open_url(issue_url(self.title(), self.text(), self.kind))
        self.sent_to = 'github'
        self._done('Your browser is opening a new issue with the report filled in.', folder, picture)
        return self.sent_to

    def to_email(self):
        folder, _report, picture = self.save()
        open_url(mail_url(self.title(), self.text()))
        self.sent_to = 'email'
        self._done(f'Your email program is opening a message to {SUPPORT_EMAIL}.', folder, picture)
        return self.sent_to

    def to_clipboard(self):
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self.text())
        self.sent_to = 'clipboard'
        self.note.setText('The report is on the clipboard; paste it wherever you like.')
        return self.sent_to

    def _done(self, message, folder, picture):
        """Say what happened, and show the saved files so a picture can be attached."""
        attach = (f'\n\nAttach {picture.name} from the folder that just opened.' if picture else '')
        show_folder(folder)
        prompter.information(self, 'Report', f'{message}{attach}\n\nThe report is also saved in '
                                             f'{folder}.')
        self.accept()


def report(parent, window=None):
    """Help \u2192 Report a problem or request a feature\u2026"""
    dialog = ReportDialog(parent, window if window is not None else parent)
    prompter.exec_dialog(dialog, key='report_problem')
    return dialog
