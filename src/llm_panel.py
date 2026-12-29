"""The Assistant panel: a language model working in the window a person is using.

The panel is the third front end on the one tool layer (`automation_tools`), beside
the MCP server and the CLI. It talks to a model through `llm_providers`, runs the
loop in `llm_agent` on a worker thread, and marshals every call that touches the
window back to the GUI thread, so the window stays responsive while a model works.

Two modes, as the plan says:

* *Ask before changes*: the model reads and runs freely; each change arrives as a
  proposal card with its preview, evidence and reason. **Apply** makes it one undo step.
* *Autopilot*: the model just goes. Changes are applied, every written cell marked ✓
  with its provenance, and the whole run is one undo step (**Undo run**).

Nothing here changes a document except through the tools, so ✓ marks, provenance,
sources, row types and formulas behave exactly as they do for a person.
"""
from __future__ import annotations

from pathlib import Path
import html
import json
import threading
import time

from PyQt6.QtCore import Qt, QObject, QThread, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices, QFontMetrics, QKeySequence, QShortcut, QTextDocument
from PyQt6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout,
                             QFrame, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton,
                             QScrollArea, QSizePolicy, QSpinBox, QVBoxLayout, QWidget)

import chat_motion
import filetools
import guided
import llm_agent
import llm_providers as llm
import prompter
from automation_session import GuiSession
from workspace_widgets import TickBox

MODES = (('Ask before changes', 'propose'), ('Autopilot', 'autopilot'))
VIEWS = (('Every page as an image with its text', 'whole'),
         ('Pages only when the model asks', 'on-request'),
         ('Page text only, no images', 'text'))
STARTERS = ('Check the flagged cells against the PDF',
            "Why didn't my pack match?",
            'Make the Summit packing list and export it',
            'Find totals that don\'t reconcile')
# A model to start with once a person has signed in, so signing in is enough to begin.
FIRST_MODEL = {'anthropic': 'claude-sonnet-4-5', 'openai': 'gpt-5.5'}
# Settings live under ai/…; an API key never does (llm_providers keeps those).
DEFAULTS = {'provider': 'ollama', 'model': '', 'base_url': '', 'mode': 'propose', 'pdf_view': 'whole',
            'tools': 'auto', 'tool_calls': 'auto', 'max_steps': 0, 'max_minutes': 0, 'max_tokens': 0,
            'context': 0, 'output_folder': '', 'consented': '', 'advanced': ''}


# -- settings ------------------------------------------------------------------------------

def setting(settings, name, default=None):
    """One `ai/<name>` setting, typed like its default."""
    fallback = DEFAULTS.get(name, '') if default is None else default
    value = settings.value(f'ai/{name}', fallback)
    if isinstance(fallback, int) and not isinstance(fallback, bool):
        try:
            return int(value)
        except (TypeError, ValueError):
            return fallback
    return '' if value is None else str(value)


def save_setting(settings, name, value):
    settings.setValue(f'ai/{name}', value)


def configured(settings):
    """Whether a model has been chosen, so the panel can start a run."""
    preset = llm.PRESETS.get(setting(settings, 'provider'))
    return bool(preset and setting(settings, 'model'))


def consented(settings):
    """Provider ids the user has agreed may receive document content."""
    return [name for name in setting(settings, 'consented').split(',') if name]


def add_consent(settings, preset_id):
    names = consented(settings)
    if preset_id not in names:
        names.append(preset_id)
        save_setting(settings, 'consented', ','.join(names))


def make_provider(settings, *, key=None):
    """The provider the settings name; raises `llm.ProviderError` when something is missing."""
    return llm.make_provider(setting(settings, 'provider'), setting(settings, 'model'),
                             base_url=setting(settings, 'base_url') or None, key=key,
                             context=setting(settings, 'context') or None,
                             tool_calls=setting(settings, 'tool_calls') or 'auto')


def make_limits(settings, mode):
    limits = llm_agent.default_limits(mode)
    if setting(settings, 'max_steps'):
        limits.steps = setting(settings, 'max_steps')
    if setting(settings, 'max_minutes'):
        limits.seconds = setting(settings, 'max_minutes') * 60
    if setting(settings, 'max_tokens'):
        limits.tokens = setting(settings, 'max_tokens')
    return limits


# -- threads -------------------------------------------------------------------------------

class _Work:
    """One piece of work the agent thread hands to the GUI thread."""

    __slots__ = ('call', 'value', 'error', 'ready')

    def __init__(self, call):
        self.call, self.value, self.error = call, None, None
        self.ready = threading.Event()


class Bridge(QObject):
    """Runs the agent's window work on the GUI thread and gives back its result.

    The agent loop runs on a worker thread; everything that reads or changes the
    window goes through `Agent(in_window=bridge.in_window)`, which blocks the worker
    (never the GUI thread) until the queued call has run.
    """

    _posted = pyqtSignal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._posted.connect(self._do, Qt.ConnectionType.QueuedConnection)

    def in_window(self, call):
        if QThread.currentThread() is self.thread():
            return call()
        work = _Work(call)
        self._posted.emit(work)
        work.ready.wait()
        if work.error is not None:
            raise work.error
        return work.value

    def _do(self, work):
        try:
            work.value = work.call()
        except BaseException as error:  # handed back to the agent thread, which decides
            work.error = error
        finally:
            work.ready.set()


class RunThread(QThread):
    """One `agent.run(task)`, with its events as signals on the GUI thread."""

    event = pyqtSignal(dict)
    done = pyqtSignal(object, str)  # RunResult (or None) and the error that ended it

    def __init__(self, agent, task, parent=None):
        super().__init__(parent)
        self.agent, self.task = agent, task

    def run(self):
        result, error = None, ''
        try:
            result = self.agent.run(self.task)
        except BaseException as problem:  # a fault in Summit or the provider
            error = f'{type(problem).__name__}: {problem}'
        self.done.emit(result, error)


# -- bubbles -------------------------------------------------------------------------------

def _label(text, name='', wrap=True):
    label = QLabel(text)
    label.setWordWrap(wrap)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
    if name:
        label.setObjectName(name)
    return label


def rich_text(markdown):
    """``markdown`` as the rich text a bubble shows, in the window's own font."""
    document = QTextDocument()
    application = QApplication.instance()
    if application is not None:
        document.setDefaultFont(application.font())
    document.setMarkdown(str(markdown))
    return document.toHtml()


def plain_text(markdown):
    """``markdown`` with its marks taken off, for pasting into a plain box."""
    document = QTextDocument()
    document.setMarkdown(str(markdown))
    return document.toPlainText().strip()


def copy_text(text):
    """Put ``text`` on the clipboard, and give it back (so a test can see it)."""
    clipboard = QApplication.clipboard()
    if clipboard is not None:
        clipboard.setText(text)
    return text


# What the model writes is Markdown, so those bubbles render it; a person's own words,
# a tool's summary and a note are shown exactly as they are.
MARKDOWN_KINDS = ('assistant', 'summary')
# The mark in each line's gutter, and its colour (chat_motion.COLORS).
GLYPHS = {'user': ('prompt', 'user'), 'assistant': ('dot', 'text'), 'tool': ('check', 'ok'),
          'error': ('cross', 'bad'), 'note': ('ring', 'muted'), 'proposal': ('diamond', 'warn'),
          'file': ('check', 'ok'), 'summary': ('dot', 'ok'), 'checkpoint': ('diamond', 'warn')}
# Lines, not boxes: one row each, with Copy at the end of it rather than under it.
COMPACT_KINDS = ('tool', 'note')
# The titles a line does not need to show, because its mark already says who it is.
PLAIN_TITLES = {'user': 'You', 'assistant': 'Assistant'}
CARET = ' \u258d'


class Card(QFrame):
    """One bubble in the chat: the person, the model, a tool call or a summary.

    ``text`` is what was written, in Markdown. The bubble renders it, and the two
    buttons under it give it back either as plain text or as the Markdown itself,
    so an answer can be pasted into a note, an email or a document.
    """

    def __init__(self, title='', body='', kind='assistant', parent=None):
        super().__init__(parent)
        self.setObjectName('assistantCard')
        self.setProperty('cardKind', kind)
        self.kind = kind
        self.text = '' if body is None else str(body)
        self.streaming = False
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        compact = kind in COMPACT_KINDS
        outer = QHBoxLayout(self)
        outer.setContentsMargins(*((2, 1, 4, 1) if compact or kind == 'assistant' else (8, 8, 12, 6)))
        outer.setSpacing(6)
        self.glyph = chat_motion.Glyph(*GLYPHS.get(kind, ('dot', 'muted')))
        outer.addWidget(self.glyph, 0, Qt.AlignmentFlag.AlignTop)
        column = QVBoxLayout()
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(2 if compact else 4)
        outer.addLayout(column, 1)
        self.box = QVBoxLayout()   # the line's content; a subclass adds to it
        self.box.setContentsMargins(0, 0, 0, 0)
        self.box.setSpacing(3)
        column.addLayout(self.box)
        self.title = _label(title, 'cardTool' if compact else 'cardWho', wrap=False) if title else None
        self.detail = _label('', 'cardDetail', wrap=False)   # a tool's arguments, beside its name
        self.detail.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.detail.hide()
        self.head = QHBoxLayout()
        self.head.setContentsMargins(0, 0, 0, 0)
        self.head.setSpacing(6)
        if self.title is not None:
            if PLAIN_TITLES.get(kind) == title:
                self.title.hide()   # kept for the transcript, shown by the mark instead
            self.head.addWidget(self.title)
        self.head.addWidget(self.detail, 1)
        self.body = _label('', 'cardOut' if compact else '')
        self.body.setOpenExternalLinks(True)
        self.copy_button = self._action('Copy', 'Copy this message as plain text.', self.copy)
        self.markdown_button = self._action('Copy as Markdown',
                                            'Copy this message as Markdown, with its headings, lists '
                                            'and tables kept.', self.copy_markdown)
        self.actions = QHBoxLayout()
        self.actions.setContentsMargins(0, 0, 0, 0)
        self.actions.setSpacing(0)
        self.actions.addWidget(self.copy_button)
        self.actions.addWidget(self.markdown_button)
        if compact and self.title is None:     # a note: its words, then Copy, on one row
            self.head.addWidget(self.body, 1)
            self.head.addLayout(self.actions)
            self.box.addLayout(self.head)
        elif compact:                          # a tool: name, arguments, Copy; what it did below
            self.head.addLayout(self.actions)
            self.box.addLayout(self.head)
            self.box.addWidget(self.body)
        else:
            if self.title is not None and PLAIN_TITLES.get(kind) != title:
                self.box.addLayout(self.head)
            self.box.addWidget(self.body)
            self.actions.addStretch(1)
            column.addLayout(self.actions)
        self._hover(False)
        self._show()

    def _action(self, text, hint, call):
        button = QPushButton(text)
        button.setObjectName('cardAction')
        button.setToolTip(hint)
        button.setFlat(True)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.clicked.connect(lambda _checked=False: call())
        return button

    # -- hovering: Copy is faint until the pointer is on the line ------------------------

    def _hover(self, on):
        for button in (self.copy_button, self.markdown_button):
            button.setProperty('faint', not on)
            button.style().unpolish(button)
            button.style().polish(button)

    def enterEvent(self, event):
        super().enterEvent(event)
        self._hover(True)

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self._hover(False)

    def set_kind(self, kind):
        """Become another kind of line (a running tool that failed is an error)."""
        self.kind = kind
        self.setProperty('cardKind', kind)
        self.style().unpolish(self)
        self.style().polish(self)
        self.glyph.set(*GLYPHS.get(kind, ('dot', 'muted')))

    # -- what it shows -------------------------------------------------------------

    def append(self, text):
        """Another piece of a reply as it arrives; the marks are rendered at the end."""
        self.text += text
        self._show(streaming=True)

    def set_text(self, text):
        self.text = '' if text is None else str(text)
        self._show()

    def done(self):
        """The reply is whole: render its Markdown."""
        self._show()

    def _show(self, streaming=False):
        has_text = bool(self.text.strip())
        if self.kind == 'assistant' and streaming != self.streaming:
            self.glyph.set('pulse' if streaming else 'dot')   # the dot breathes while words arrive
        self.streaming = streaming
        if has_text and not streaming and self.kind in MARKDOWN_KINDS:
            self.body.setTextFormat(Qt.TextFormat.RichText)
            self.body.setText(rich_text(self.text))
        else:
            self.body.setTextFormat(Qt.TextFormat.PlainText)
            self.body.setText(self.text + (CARET if streaming else ''))
        self.body.setVisible(has_text)
        self.copy_button.setVisible(has_text)
        self.markdown_button.setVisible(has_text)

    def fit(self, width):
        """Keep a person's bubble narrower than the pane, as a chat does.

        A right-aligned bubble gets its size hint, and a word-wrapped label's hint is a
        guess one line tall, so a message that wrapped showed only its first line. The
        body is given the text's own width (up to the bubble's) and the height its
        lines need at that width.
        """
        if self.kind != 'user':
            self.setMaximumWidth(16_777_215)
            return
        limit = int(width)
        self.setMaximumWidth(16_777_215)
        self.body.ensurePolished()
        margins = self.layout().contentsMargins()
        inner = max(40, limit - margins.left() - margins.right() - self.glyph.sizeHint().width()
                    - self.layout().spacing())
        metrics = self.body.fontMetrics()
        natural = max((metrics.horizontalAdvance(line) for line in self.text.splitlines()), default=0) + 4
        body_width = min(natural, inner)
        self.body.setMinimumWidth(body_width)
        self.body.setMinimumHeight(self.body.heightForWidth(body_width) if self.text.strip() else 0)

    # -- copying -------------------------------------------------------------------

    def copy(self):
        copy_text(plain_text(self.text) if self.kind in MARKDOWN_KINDS else self.text)
        self._said(self.copy_button, 'Copy')
        return True

    def copy_markdown(self):
        copy_text(self.markdown())
        self._said(self.markdown_button, 'Copy as Markdown')
        return True

    def markdown(self):
        """This message as Markdown, exactly as it was written."""
        return self.text

    def transcript(self):
        """This message as a piece of a Markdown transcript, under who wrote it."""
        who = self.title.text() if self.title is not None else ''
        return (f'**{who}**\n\n' if who else '') + self.text

    def _said(self, button, text):
        """Say 'Copied' on the button for a moment, as a chat does."""
        button.setText('Copied')

        def restore():
            try:
                button.setText(text)
            except RuntimeError:   # a new chat took the bubble away; there is nothing to restore
                pass
        QTimer.singleShot(1200, restore)


class ProposalCard(Card):
    """A change waiting for the person: what it would do, why, and Apply / Reject."""

    def __init__(self, panel, proposal, parent=None):
        super().__init__(f'Proposal {proposal["id"]} · {proposal["tool"]}', proposal.get('summary', ''),
                         'proposal', parent)
        self.panel, self.proposal = panel, proposal
        if proposal.get('reason'):
            self.box.addWidget(_label(f'Reason: {proposal["reason"]}', 'muted'))
        written = (proposal.get('preview') or {}).get('written') or []
        for cell in written[:12]:
            was = cell.get('previous', '')
            self.box.addWidget(_label(f'{cell.get("cell", "")}: {was or "(blank)"} → {cell.get("value", "")}'))
        if len(written) > 12:
            self.box.addWidget(_label(f'… and {len(written) - 12} more cell(s)', 'muted'))
        buttons = QHBoxLayout()
        self.apply_button = QPushButton('Apply')
        self.apply_button.setDefault(False)
        self.apply_button.clicked.connect(self._apply)
        self.reject_button = QPushButton('Reject')
        self.reject_button.clicked.connect(self._reject)
        self.outcome = _label('', 'muted')
        buttons.addWidget(self.apply_button)
        buttons.addWidget(self.reject_button)
        buttons.addWidget(self.outcome, 1)
        self.box.addLayout(buttons)

    def _apply(self):
        self.panel.apply_proposal(self.proposal, self)

    def _reject(self):
        self.panel.reject_proposal(self.proposal, self)

    def settle(self, text):
        self.apply_button.setEnabled(False)
        self.reject_button.setEnabled(False)
        self.outcome.setText(text)


FILE_TITLES = {'export': 'Exported', 'save_project': 'Saved project'}


class FileCard(Card):
    """A file the assistant wrote outside Summit (an export, a project): where it is,
    and **Open** / **Show in folder** / **Copy path**, as a person gets after exporting."""

    def __init__(self, tool, path, summary='', parent=None):
        self.path = Path(path)
        super().__init__(f'{FILE_TITLES.get(tool, "Wrote a file")} · {self.path.name}',
                         summary or f'Wrote {self.path.name}.', 'file', parent)
        self.box.addWidget(_label(str(self.path.parent), 'muted'))
        buttons = QHBoxLayout()
        buttons.setSpacing(4)
        self.open_button = QPushButton('Open')
        self.open_button.setProperty('primary', True)
        self.open_button.setToolTip(f'Open {self.path.name} in the application this computer uses for it.')
        self.open_button.clicked.connect(lambda _checked=False: self.open())
        self.folder_button = QPushButton('Show in folder')
        self.folder_button.setToolTip(f'Open {self.path.parent} in the file manager.')
        self.folder_button.clicked.connect(lambda _checked=False: self.show_folder())
        self.path_button = QPushButton('Copy path')
        self.path_button.clicked.connect(lambda _checked=False: self.copy_path())
        self.outcome = _label('', 'muted')
        for widget in (self.open_button, self.folder_button, self.path_button):
            buttons.addWidget(widget)
        buttons.addWidget(self.outcome, 1)
        self.box.addLayout(buttons)

    def _missing(self, target):
        if target.exists():
            return False
        self.outcome.setText(f'{target} is not there any more.')
        return True

    def open(self):
        """The file in its own application; never under automation, which has no desktop."""
        if prompter.active() is not None or self._missing(self.path):
            return False
        try:
            filetools.open_file(str(self.path))
        except (OSError, RuntimeError) as error:
            self.outcome.setText(f'Could not open it: {error}')
            return False
        self.outcome.setText('')
        return True

    def show_folder(self):
        folder = self.path.parent
        if prompter.active() is not None or self._missing(folder):
            return False
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
            self.outcome.setText(f'Could not open {folder}.')
            return False
        return True

    def copy_path(self):
        copy_text(str(self.path))
        self._said(self.path_button, 'Copy path')
        return str(self.path)


def arguments_line(arguments):
    """A tool's arguments on one line, as a terminal shows a call: ``sheet: Data, cell: C2``."""
    if isinstance(arguments, str):
        return ' '.join(arguments.split())
    if not isinstance(arguments, dict):
        return ''
    parts = []
    for key, value in arguments.items():
        shown = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
        parts.append(f'{key}: {" ".join(str(shown).split())}')
    return ', '.join(parts)


class ToolCard(Card):
    """One tool call, as a terminal agent shows it: a spinner beside its name and
    arguments while it runs, then a tick (or a cross) and what it did."""

    def __init__(self, name, arguments=None, parent=None):
        super().__init__(name, '', 'tool', parent)
        self.name = name
        self.running = True
        line = arguments_line(arguments)
        self.detail.setText(line[:200] + ('…' if len(line) > 200 else ''))
        self.detail.setToolTip(line[:2000])
        self.detail.setVisible(bool(line))
        self.glyph.set('spin', 'accent')

    def finish(self, ok, summary='', proposed=False):
        """The call came back."""
        self.running = False
        state = 'proposed' if proposed else '' if ok else 'failed'
        self.title.setText(self.name + (f' · {state}' if state else ''))
        self.set_kind('tool' if ok else 'error')
        if proposed:
            self.glyph.set('diamond', 'warn')
        self.set_text(summary)
        return self

    def abandon(self):
        """The run ended before this call was made."""
        self.running = False
        self.title.setText(f'{self.name} · not run')
        self.glyph.set('ring', 'muted')


def count(number):
    """A token count as a terminal shows it: 812, 3.4k, 1.2M."""
    number = int(number or 0)
    if number < 1000:
        return str(number)
    if number < 1_000_000:
        return f'{number / 1000:.1f}k'.replace('.0k', 'k')
    return f'{number / 1_000_000:.1f}M'.replace('.0M', 'M')


class Activity(QFrame):
    """The line under the newest one while the model works: a spinner, what it is
    doing with a light running along it, the time so far, the tokens, and Esc."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('assistantActivity')
        row = QHBoxLayout(self)
        row.setContentsMargins(2, 4, 4, 2)
        row.setSpacing(6)
        self.glyph = chat_motion.Glyph('spin', 'accent')
        self.verb = chat_motion.Shimmer('Thinking…')
        self.meta = _label('', 'activityMeta', wrap=False)
        self.meta.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        row.addWidget(self.glyph, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.verb, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.meta, 1)
        self.started = None
        self.tokens = 0
        self.clock = QTimer(self)
        self.clock.setInterval(500)
        self.clock.timeout.connect(self._tick)
        self.hide()

    def start(self):
        self.started = time.monotonic()
        self.tokens = 0
        self.say('Thinking')
        self.show()
        self.clock.start()
        self._tick()

    def say(self, verb):
        self.verb.setText(f'{verb}…')

    def add_tokens(self, number):
        self.tokens += int(number or 0)
        self._tick()

    def stop(self):
        self.clock.stop()
        self.hide()

    def _tick(self):
        seconds = int(time.monotonic() - (self.started or time.monotonic()))
        parts = [f'{seconds // 60}m {seconds % 60:02d}s' if seconds >= 60 else f'{seconds}s']
        if self.tokens:
            parts.append(f'{count(self.tokens)} tokens')
        parts.append('Esc to stop')
        self.meta.setText('(' + ' · '.join(parts) + ')')


# -- guided conversion -----------------------------------------------------------------------

class Guide:
    """A guided conversion in this conversation: the files, whether to stop before each
    step, and the step the assistant is in."""

    def __init__(self, source, example, pause=True):
        self.source, self.example, self.pause = Path(source), Path(example), bool(pause)
        self.stage = None


class StepPill(QFrame):
    """One of Summit's five steps in the guide: a mark and its name; a click shows the step."""

    def __init__(self, index, show, parent=None):
        super().__init__(parent)
        self.setObjectName('guideStep')
        self.index, self._show_step = index, show
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(f'{guided.STAGE_TITLES[index]}: {guided.STAGE_WORK[index]}. Click to look at it.')
        row = QHBoxLayout(self)
        row.setContentsMargins(4, 2, 8, 2)
        row.setSpacing(2)
        self.glyph = chat_motion.Glyph('ring', 'muted')
        self.name = _label(guided.STAGES[index], 'guideStepName', wrap=False)
        row.addWidget(self.glyph, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.name, 0, Qt.AlignmentFlag.AlignVCenter)
        self.state = ''
        self.set_state('todo')

    def set_state(self, state):
        if state == self.state:
            return
        self.state = state
        self.glyph.set(*{'doing': ('spin', 'accent'), 'done': ('check', 'ok'),
                         'skipped': ('dot', 'muted')}.get(state, ('ring', 'muted')))
        self.setProperty('state', state)
        for widget in (self, self.name):
            widget.style().unpolish(widget)
            widget.style().polish(widget)

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        self._show_step(self.index)


class GuideBar(QFrame):
    """The guided conversion at the top of the pane: what is being made like what, and
    Summit's five steps with the one the assistant is in turning."""

    def __init__(self, panel, parent=None):
        super().__init__(parent)
        self.setObjectName('assistantGuide')
        self.panel = panel
        box = QVBoxLayout(self)
        box.setContentsMargins(10, 6, 10, 6)
        box.setSpacing(4)
        top = QHBoxLayout()
        top.setSpacing(4)
        self.heading = _label('', 'guideHeading')
        top.addWidget(self.heading, 1)
        self.example_button = QPushButton('Open example')
        self.example_button.setObjectName('cardAction')
        self.example_button.setFlat(True)
        self.example_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.example_button.clicked.connect(lambda _checked=False: self.open_example())
        top.addWidget(self.example_button)
        box.addLayout(top)
        steps = QHBoxLayout()
        steps.setSpacing(2)
        self.pills = [StepPill(index, panel.show_step) for index in range(len(guided.STAGES))]
        for pill in self.pills:
            steps.addWidget(pill)
        steps.addStretch(1)
        box.addLayout(steps)
        self.example = None
        self.stage = None
        self.done = set()
        self.hide()

    def start(self, source, example):
        self.example = Path(example)
        self.heading.setText(f'Guided · {Path(source).name} → like {self.example.name}')
        self.heading.setToolTip(f'Converting {source}\nto look like {example}')
        self.example_button.setToolTip(f'Open {self.example.name} in the application this computer uses for it.')
        self.stage, self.done = None, set()
        self._render()
        self.show()
        chat_motion.fade_in(self)

    def reach(self, stage):
        """The assistant is in ``stage`` now; the step it left is done."""
        if self.stage is not None and self.stage != stage:
            self.done.add(self.stage)
        self.stage = stage
        self.done.discard(stage)
        self._render()

    def finish(self, ok):
        if ok and self.stage is not None:
            self.done.add(self.stage)
        self.stage = None
        self._render()

    def _render(self):
        furthest = max([*self.done, self.stage if self.stage is not None else -1], default=-1)
        for pill in self.pills:
            index = pill.index
            pill.set_state('doing' if index == self.stage else 'done' if index in self.done
                           else 'skipped' if index < furthest else 'todo')

    def open_example(self):
        if self.example is None or prompter.active() is not None or not self.example.exists():
            return False
        try:
            filetools.open_file(str(self.example))
        except (OSError, RuntimeError):
            return False
        return True


class CheckpointCard(Card):
    """A guided run waiting before its next step: what is done, what comes, and Continue."""

    def __init__(self, panel, finished, coming, parent=None):
        body = (f'{guided.STAGE_TITLES[finished]} is done: look it over in the window. '
                if finished is not None else '') + f'Next the assistant will {guided.STAGE_WORK[coming]}.'
        super().__init__(f'Next: {guided.STAGE_TITLES[coming]}', body, 'checkpoint', parent)
        self.panel = panel
        self.glyph.set('pulse', 'warn')
        for button in (self.copy_button, self.markdown_button):   # a question, not a message to keep
            self.actions.removeWidget(button)
            button.hide()
        buttons = QHBoxLayout()
        buttons.setSpacing(4)
        self.continue_button = QPushButton('Continue')
        self.continue_button.setProperty('primary', True)
        self.continue_button.setToolTip('Go on to the next step.')
        self.continue_button.clicked.connect(lambda _checked=False: panel.guide_continue())
        self.through_button = QPushButton('Don\'t stop again')
        self.through_button.setToolTip('Go on, and run the remaining steps without stopping.')
        self.through_button.clicked.connect(lambda _checked=False: panel.guide_continue(always=True))
        self.outcome = _label('', 'muted')
        buttons.addWidget(self.continue_button)
        buttons.addWidget(self.through_button)
        buttons.addWidget(self.outcome, 1)
        self.box.addLayout(buttons)

    def settle(self, text):
        self.continue_button.setEnabled(False)
        self.through_button.setEnabled(False)
        self.outcome.setText(text)
        self.glyph.set('check', 'ok')


# -- the composer --------------------------------------------------------------------------

class Composer(QPlainTextEdit):
    """The message box at the bottom: Enter sends, Shift+Enter makes a new line.

    It grows with what is typed, up to a few lines, and then scrolls — so a long
    question never swallows the conversation above it.
    """

    sent = pyqtSignal()
    LINES = 8

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('assistantComposerText')
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setPlaceholderText('Message the assistant…')
        self.setTabChangesFocus(True)
        self.document().documentLayout().documentSizeChanged.connect(lambda _size: self.fit())
        self.fit()

    def keyPressEvent(self, event):
        quiet = Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.AltModifier
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not (event.modifiers() & quiet):
            self.sent.emit()
            return
        super().keyPressEvent(event)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self._light(True)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self._light(False)

    def _light(self, on):
        """The frame around the box takes the accent while you type, as a prompt does."""
        frame = self.parentWidget()
        if frame is not None:
            frame.setProperty('focused', bool(on))
            frame.style().unpolish(frame)
            frame.style().polish(frame)

    def fit(self):
        """One line to start with, more as the message grows, never past ``LINES``."""
        lines = max(1, min(self.LINES, int(self.document().size().height())))
        spacing = QFontMetrics(self.font()).lineSpacing()
        margins = self.contentsMargins()
        self.setFixedHeight(lines * spacing + int(self.document().documentMargin() * 2)
                            + margins.top() + margins.bottom() + 6)


# -- the panel -----------------------------------------------------------------------------

class AssistantPanel(QWidget):
    """The right-hand Assistant pane: a conversation with a model about this document.

    ``ask(task)`` starts a run (the Assistant automation policy uses it too); messages
    typed while a run is going are steering, and reach the model at its next step.
    ``provider_factory`` is replaced in tests by one that answers from a script.
    """

    provider_factory = staticmethod(make_provider)

    def __init__(self, window, parent=None):
        super().__init__(parent)
        self.setObjectName('assistantPanel')
        self.window = window
        self.settings = window.settings
        self.bridge = Bridge(self)
        self.session = None
        self.agent = None
        self.thread = None
        self.cards = []
        self._streaming = None     # the card the model's words are going into
        self._pending = []         # tool lines spinning until their call comes back
        self._greeted = False      # the starters have come in once
        self.guide = None          # a guided conversion in this conversation (Guide)
        self._go = threading.Event()   # Continue, for a guided run waiting before a step
        self._checkpoint = None    # the card it waits on
        self._key = None           # a key the person typed this session (never saved here)
        self._build()
        self.refresh_chip()
        self.show_pending_proposals()

    # -- building ------------------------------------------------------------------

    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        self.chip = _label('', 'muted')
        self.chip.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        top = QHBoxLayout()
        top.setSpacing(4)
        self.light = chat_motion.Glyph('dot', 'muted')   # ready, or breathing while it works
        top.addWidget(self.light, 0, Qt.AlignmentFlag.AlignVCenter)
        top.addWidget(self.chip, 1)
        self.mode_box = QComboBox()
        for title, value in MODES:
            self.mode_box.addItem(title, value)
        self.mode_box.setCurrentIndex(max(0, self.mode_box.findData(setting(self.settings, 'mode'))))
        self.mode_box.setToolTip('Ask before changes: every change arrives as a proposal.\n'
                                 'Autopilot: the model applies its changes, each marked ✓ to double-check.')
        self.mode_box.currentIndexChanged.connect(self._mode_chosen)
        top.addWidget(self.mode_box)
        layout.addLayout(top)

        actions = QHBoxLayout()
        actions.setSpacing(4)
        self.new_button = QPushButton('New chat')
        self.new_button.setObjectName('cardAction')
        self.new_button.setFlat(True)
        self.new_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.new_button.setToolTip('Start a new conversation. The document is not changed.')
        self.new_button.clicked.connect(self.new_chat)
        actions.addWidget(self.new_button)
        self.copy_button = QPushButton('Copy chat')
        self.copy_button.setObjectName('cardAction')
        self.copy_button.setFlat(True)
        self.copy_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_button.setToolTip('Copy the whole conversation as Markdown.')
        self.copy_button.clicked.connect(self.copy_chat)
        actions.addWidget(self.copy_button)
        self.guided_button = QPushButton('Guided…')
        self.guided_button.setObjectName('cardAction')
        self.guided_button.setFlat(True)
        self.guided_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.guided_button.setToolTip('Convert a PDF to look like an example you have, step by step in '
                                      'the window while you watch.')
        self.guided_button.clicked.connect(lambda _checked=False: self.guided_dialog())
        actions.addWidget(self.guided_button)
        actions.addStretch(1)
        self.pop_button = QPushButton('Pop out')
        self.pop_button.setObjectName('cardAction')
        self.pop_button.setFlat(True)
        self.pop_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pop_button.clicked.connect(self._pop)
        actions.addWidget(self.pop_button)
        self.placed(False)
        self.settings_button = QPushButton('AI settings…')
        self.settings_button.clicked.connect(self.open_settings)
        actions.addWidget(self.settings_button)
        layout.addLayout(actions)

        self.guide_bar = GuideBar(self)
        layout.addWidget(self.guide_bar)

        self.plan_box = QFrame()
        self.plan_box.setObjectName('assistantPlan')
        plan = QVBoxLayout(self.plan_box)
        plan.setContentsMargins(10, 6, 10, 6)
        self.plan_label = _label('', 'planText')
        self.plan_label.setTextFormat(Qt.TextFormat.RichText)
        plan.addWidget(self.plan_label)
        self.plan_box.hide()
        layout.addWidget(self.plan_box)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setObjectName('assistantTranscript')
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        holder = QWidget()
        self.transcript = QVBoxLayout(holder)
        self.transcript.setContentsMargins(0, 0, 0, 4)
        self.transcript.setSpacing(6)
        self.transcript.addWidget(self._build_empty())
        self.activity = Activity()
        self.transcript.addWidget(self.activity)
        self.transcript.addStretch(1)
        self.scroll.setWidget(holder)
        self.follow = chat_motion.Follow(self.scroll.verticalScrollBar(), self)
        layout.addWidget(self.scroll, 1)

        self.status = _label('', 'assistantStatus')
        layout.addWidget(self.status)

        box = QFrame()
        box.setObjectName('assistantComposer')
        inside = QVBoxLayout(box)
        inside.setContentsMargins(8, 8, 8, 6)
        inside.setSpacing(4)
        line = QHBoxLayout()
        line.setSpacing(4)
        self.prompt_mark = chat_motion.Glyph('prompt', 'accent')
        line.addWidget(self.prompt_mark, 0, Qt.AlignmentFlag.AlignTop)
        self.composer = Composer()
        self.composer.sent.connect(self.send)
        line.addWidget(self.composer, 1)
        inside.addLayout(line)
        buttons = QHBoxLayout()
        buttons.setSpacing(4)
        self.hint = _label('Enter sends · Shift+Enter for a new line', 'muted', wrap=False)
        self.hint.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        buttons.addWidget(self.hint, 1)
        self.stop_button = QPushButton('Stop')
        self.stop_button.setEnabled(False)
        self.stop_button.clicked.connect(self.stop)
        buttons.addWidget(self.stop_button)
        self.send_button = QPushButton('Send')
        self.send_button.setProperty('primary', True)
        self.send_button.clicked.connect(self.send)
        buttons.addWidget(self.send_button)
        inside.addLayout(buttons)
        layout.addWidget(box)
        stop = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        stop.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        stop.activated.connect(lambda: self.running() and self.stop())

    def _build_empty(self):
        """What the pane shows before the first message: what to do, and a way to start."""
        self.empty = QWidget()
        self.empty.setObjectName('assistantEmpty')
        box = QVBoxLayout(self.empty)
        box.setContentsMargins(0, 8, 0, 0)
        box.setSpacing(6)
        self.empty_title = _label('', 'aiTitle')
        box.addWidget(self.empty_title)
        self.empty_note = _label('', 'muted')
        box.addWidget(self.empty_note)
        self.sign_in_now = QPushButton('Sign in to the assistant…')
        self.sign_in_now.setProperty('primary', True)
        self.sign_in_now.clicked.connect(self.open_settings)
        box.addWidget(self.sign_in_now)
        self.guided_now = QPushButton('Convert a PDF to look like an example…')
        self.guided_now.setObjectName('assistantGuided')
        self.guided_now.setCursor(Qt.CursorShape.PointingHandCursor)
        self.guided_now.setToolTip('Guided conversion: give a PDF and an example of the result you want; '
                                   'the assistant works through each step in the window while you watch.')
        self.guided_now.clicked.connect(lambda _checked=False: self.guided_dialog())
        box.addWidget(self.guided_now)
        self.starters = QVBoxLayout()
        self.starters.setSpacing(4)
        for text in STARTERS:
            button = QPushButton(text)
            button.setObjectName('assistantStarter')
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _checked=False, task=text: self.ask(task))
            self.starters.addWidget(button)
        box.addLayout(self.starters)
        return self.empty

    def placed(self, popped):
        """Where the panel is now: beside the document, or in a window of its own."""
        self.popped = bool(popped)
        self.pop_button.setText('Dock' if popped else 'Pop out')
        self.pop_button.setToolTip('Put the assistant back beside the document.' if popped else
                                   'Move the assistant into a window of its own, to place anywhere.')

    def _pop(self):
        if self.popped:
            self.window.dock_assistant()
        else:
            self.window.pop_out_assistant()

    def _show_empty(self):
        """The empty state asks for a sign-in until there is a model, then suggests tasks."""
        ready = configured(self.settings)
        offers = llm.sign_ins()
        self.empty_title.setText('Ask about this document' if ready else 'Sign in to start')
        self.empty_note.setText(
            'The assistant reads this document, checks cells against the PDF and can export. '
            'Everything it writes is marked ✓ for you to check.' if ready else
            f'{offers[0].name} in AI settings… — your own subscription, no API key to paste. '
            'A key, another provider or a model on this computer are under Advanced there.'
            if offers else 'Choose a model in AI settings… to start.')
        self.sign_in_now.setVisible(not ready)
        self.guided_now.setVisible(ready)
        for index in range(self.starters.count()):
            widget = self.starters.itemAt(index).widget()
            if widget is not None:
                widget.setVisible(ready)
        self.empty.setVisible(not self.cards and not self.running())

    def refresh_chip(self):
        """The provider and model, with a Local or Cloud badge."""
        preset = llm.PRESETS.get(setting(self.settings, 'provider'))
        model = setting(self.settings, 'model')
        if preset is None or not model:
            self.chip.setText('No model yet — sign in or choose one in AI settings…')
            self._light()
            self._show_empty()
            return
        where = llm.locality(setting(self.settings, 'base_url') or llm._default_base(preset))
        badge = {'local': 'Local', 'network': 'Your network', 'cloud': 'Cloud'}.get(where, where)
        signed = llm.signed_in(preset.id)
        self.chip.setText(f'{preset.name} · {model} · {badge}'
                          + (' · signed in' if signed and not llm.find_key(preset.id)[0] else ''))
        self.chip.setToolTip('Local: nothing leaves this computer. Cloud: the pages and tables of this '
                            'document go to the provider you agreed to.')
        self._light()
        self._show_empty()

    def _light(self, busy=None):
        """The mark before the model's name: grey with no model, green when ready, breathing
        while it works."""
        if self.running() if busy is None else busy:
            self.light.set('pulse', 'accent')
        else:
            self.light.set('dot', 'ok' if configured(self.settings) else 'muted')

    def showEvent(self, event):
        super().showEvent(event)
        if not self._greeted and not self.empty.isHidden():
            self._greeted = True   # the suggestions come in one after another, once
            for index in range(self.starters.count()):
                widget = self.starters.itemAt(index).widget()
                if widget is not None and not widget.isHidden():
                    chat_motion.fade_in(widget, 260, 70 * index)

    # -- the transcript --------------------------------------------------------------

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_cards()

    def _fit_cards(self):
        width = max(220, self.scroll.viewport().width() - 4)
        for card in self.cards:
            card.fit(width)

    def add_card(self, card):
        at = self.transcript.indexOf(self.activity)   # the working line stays the last one
        self.transcript.insertWidget(at, card)
        self.cards.append(card)
        card.fit(max(220, self.scroll.viewport().width() - 4))
        self._show_empty()
        chat_motion.fade_in(card)
        self._to_bottom(force=card.kind == 'user')
        return card

    def _remove_card(self, card):
        if card in self.cards:
            self.cards.remove(card)
        card.setParent(None)
        card.deleteLater()

    def _to_bottom(self, force=False):
        """Glide to the newest line, unless the person scrolled up to read (``force``:
        their own message always brings them back)."""
        try:
            self.follow.to_end(force=force)
        except RuntimeError:   # the pane is gone
            pass

    def note(self, text, kind='note'):
        return self.add_card(Card('', '' if text is None else str(text), kind))

    def clear(self):
        """Start a new conversation: the cards go, the document does not change."""
        for card in self.cards:
            card.setParent(None)
            card.deleteLater()
        self.cards.clear()
        self._streaming = None
        self._pending = []
        self._checkpoint = None
        self._end_guide()
        self.agent = None
        self.plan_box.hide()
        self.status.setText('')
        self._show_empty()

    def new_chat(self):
        """The **New chat** button: clear the conversation, keeping what is waiting."""
        if self.running():
            self.note('The assistant is still working. Stop it first.', 'note')
            return False
        self.clear()
        self.show_pending_proposals()
        return True

    def copy_chat(self):
        """The whole conversation as Markdown, on the clipboard."""
        text = '\n\n'.join(card.transcript() for card in self.cards if card.text.strip())
        copy_text(text)
        self.status.setText('The conversation is on the clipboard as Markdown.' if text
                            else 'There is nothing to copy yet.')
        return text

    def show_pending_proposals(self):
        """Proposals saved with the project (from an earlier session or an unattended run)."""
        for proposal in llm_agent.pending_proposals(self.window):
            self.add_card(ProposalCard(self, proposal))

    # -- running -----------------------------------------------------------------------

    @property
    def mode(self):
        return self.mode_box.currentData() or 'propose'

    def running(self):
        return self.thread is not None and self.thread.isRunning()

    def send(self):
        task = self.composer.toPlainText().strip()
        if not task:
            return
        self.composer.clear()
        self.ask(task)

    def ask(self, task, *, mode=None, shown=None):
        """Start a run on ``task``, or steer the run that is going. ``shown``: what the
        chat shows of it, when the task itself is longer (a guided conversion's)."""
        task = str(task).strip()
        if not task:
            return False
        shown = str(shown).strip() if shown else task
        if mode is not None:
            index = self.mode_box.findData(mode)
            if index >= 0:
                self.mode_box.setCurrentIndex(index)
        if self.running():
            self.agent.steer(task)
            self.add_card(Card('You, while it works', shown, 'user'))
            return True
        provider = self._provider()
        if provider is None:
            return False
        self.add_card(Card('You', shown, 'user'))
        session = self._session()
        self.agent = llm_agent.Agent(
            session, provider, mode=self.mode, pdf_view=setting(self.settings, 'pdf_view'),
            limits=make_limits(self.settings, self.mode), output_folder=session.output_folder,
            approve=self._approve, on_event=None, tools=setting(self.settings, 'tools') or 'auto',
            tool_calls=setting(self.settings, 'tool_calls') or 'auto', in_window=self.bridge.in_window)
        if self.guide is not None:
            self.agent.before_call = self._before_call   # the window follows, and may stop
        self.thread = RunThread(self.agent, task, self)
        self.agent.on_event = self.thread.event.emit  # queued: cards are built on the GUI thread
        self.thread.event.connect(self._on_event)
        self.thread.done.connect(self._on_done)
        self._working(True)
        self.thread.start()
        return True

    def stop(self):
        if self.agent is not None:
            self.agent.stop()
            self._go.set()   # a guided run waiting for Continue wakes and sees the stop
            self.activity.say('Stopping')
            self.status.setText('Stopping…')

    def wait(self, seconds=120):
        """Wait for the run to end, keeping the window alive (tests and closing)."""
        from PyQt6.QtCore import QCoreApplication, QEventLoop
        deadline = time.monotonic() + seconds
        while self.running() and time.monotonic() < deadline:
            QCoreApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 20)
            time.sleep(0.005)
        return not self.running()

    def _working(self, busy):
        self.send_button.setToolTip('Your message reaches the model at its next step.' if busy else '')
        self.hint.setText('Enter steers the run · Esc stops' if busy
                          else 'Enter sends · Shift+Enter for a new line')
        self.stop_button.setEnabled(busy)
        self.settings_button.setEnabled(not busy)
        self.new_button.setEnabled(not busy)
        if busy:
            self.activity.start()
        else:
            self.activity.stop()
            for card in self._pending:   # calls the run never made
                card.abandon()
            self._pending = []
            if self._checkpoint is not None:
                self._checkpoint.settle('Stopped.')
                self._checkpoint = None
        self._light(busy)
        self._show_empty()
        self.status.setText('' if busy else self.status.text())   # the working line says it now

    def _mode_chosen(self):
        save_setting(self.settings, 'mode', self.mode)
        if self.running():
            self.agent.set_mode(self.mode)

    # -- guided conversion ---------------------------------------------------------------

    def show_step(self, index):
        """Show one of the window's five steps (a click on the guide's steps)."""
        self.window.navigation.setCurrentRow(index)

    def guided_dialog(self):
        """**Guided…**: ask for the PDF and the example, then start."""
        if self.running():
            self.note('The assistant is still working. Stop it first.', 'note')
            return False
        if not configured(self.settings):
            self.note('Sign in to the assistant in AI settings… first (or choose a model there).', 'error')
            self.open_settings()
            if not configured(self.settings):
                return False
        window = self.window
        source = next((str(path) for path in (window.source_pdf_path, window.current_pdf_path,
                                               window.organizer.staged_path())
                       if path and str(path).casefold().endswith('.pdf')), '')
        preset = llm.PRESETS.get(setting(self.settings, 'provider'))
        where = llm.locality(setting(self.settings, 'base_url') or llm._default_base(preset)) if preset else 'local'
        dialog = GuidedDialog(self, source=source, cloud=preset.name if preset and where != 'local' else '')
        if prompter.exec_dialog(dialog, key='guided_conversion') != int(QDialog.DialogCode.Accepted.value):
            return False
        return self.start_guided(*dialog.values())

    def start_guided(self, source, example, notes='', pause=True):
        """Convert ``source`` to look like ``example``, the window following each step."""
        if self.running():
            self.note('The assistant is still working. Stop it first.', 'note')
            return False
        problem = guided.example_problem(source, example)
        if problem:
            self.note(problem, 'error')
            return False
        source, example = Path(source).expanduser().resolve(), Path(example).expanduser().resolve()
        if self.cards:   # a guided conversion is a conversation of its own
            self.clear()
            self.show_pending_proposals()
        session = self._session()
        session.example = example
        session.extra_roots = list(dict.fromkeys([*session.extra_roots, source.parent, example.parent]))
        session.refresh_roots()
        session.readable(example)   # a protected input from now on: never written over
        self.guide = Guide(source, example, pause)
        self.guide_bar.start(source, example)
        if not self.ask(guided.task(source, example, notes), shown=guided.shown(source, example)):
            self._end_guide()
            return False
        return True

    def _end_guide(self):
        self.guide = None
        self.guide_bar.hide()
        if self.session is not None:
            self.session.example = None

    def _before_call(self, name, _arguments):
        """On the agent's thread before each call: show the step it works in, and wait
        for Continue first when the run is leaving a step and pauses are on."""
        stage = guided.stage_of(name)
        if stage is None:
            return
        if not self.bridge.in_window(lambda: self._guide_to(stage)):
            return
        agent = self.agent
        while not self._go.wait(0.1):
            if agent is None or agent._stop.is_set():
                return
        if agent is None or agent._stop.is_set():
            return
        self.bridge.in_window(lambda: self._guide_enter(stage))

    def _guide_to(self, stage):
        """True when the run must wait for the person before ``stage``."""
        guide = self.guide
        if guide is None or stage == guide.stage:
            return False
        if guide.pause and guide.stage is not None:
            self._go.clear()
            self._checkpoint = self.add_card(CheckpointCard(self, guide.stage, stage))
            self.activity.say('Waiting for you')
            self.window.statusBar().showMessage(
                f'The assistant finished {guided.STAGE_TITLES[guide.stage]}. Look it over, then press '
                'Continue in the assistant.', 15000)
            return True
        self._guide_enter(stage)
        return False

    def _guide_enter(self, stage):
        guide = self.guide
        if guide is None:
            return
        guide.stage = stage
        self.guide_bar.reach(stage)
        self.show_step(stage)
        self.window.statusBar().showMessage(
            f'Assistant · {guided.STAGE_TITLES[stage]}: {guided.STAGE_WORK[stage]}.', 15000)
        self._say_next()

    def guide_continue(self, always=False):
        """Continue (and, ``always``, do not stop again in this conversion)."""
        if always and self.guide is not None:
            self.guide.pause = False
        if self._checkpoint is not None:
            self._checkpoint.settle('Continued; no more stops.' if always else 'Continued.')
            self._checkpoint = None
        self._go.set()

    # -- the session and the provider -----------------------------------------------

    def _session(self):
        """The window's assistant session, with its folders brought up to date."""
        if self.session is None:
            self.session = GuiSession(self.window, output_folder=setting(self.settings, 'output_folder') or None)
            self.session.confirm = self._confirm
        else:
            self.session.refresh_roots()
        self.session.prepare_output()
        return self.session

    def _provider(self):
        """The provider for a run, after the cloud consent; None when it cannot be made."""
        if not configured(self.settings):
            self.note('Sign in to the assistant in AI settings… first (or choose a model there).', 'error')
            self.open_settings()
            return None
        try:
            provider = self.provider_factory(self.settings, key=self._key)
        except llm.ProviderError as error:
            self.note(str(error), 'error')
            return None
        if provider.where != 'local' and not self._agree_to_send(provider):
            return None
        return provider

    def _agree_to_send(self, provider):
        """Ask once per provider before any document content leaves this computer."""
        preset_id = provider.preset.id
        if preset_id in consented(self.settings):
            return True
        where = 'on your network' if provider.where == 'network' else 'in the cloud'
        answer = prompter.question(
            self, 'Send this document to the model?',
            f'{provider.label} runs {where} ({provider.base_url}). For this document Summit would send it:\n\n'
            + '\n'.join(f'  • {item}' for item in llm.CLOUD_SENDS)
            + '\n\nThe PDF file itself is never uploaded, and OCR and extraction stay on this computer. '
              'You can lower what it sees in AI settings… (What the assistant sees).\n\nSend it?',
            key='ai_cloud_consent')
        if answer != prompter.Button.Yes:
            self.note('Nothing was sent. Choose a model on this computer, or agree in AI settings…', 'note')
            return False
        add_consent(self.settings, preset_id)
        return True

    def _confirm(self, text):
        """The session's yes/no hook (replacing a file), asked on the GUI thread."""
        return self.bridge.in_window(
            lambda: prompter.question(self, 'Summit assistant', text, key='ai_confirm') == prompter.Button.Yes)

    def _approve(self, kind, question):
        """The agent's gate: what asks in every mode, and writing a file when proposing."""
        titles = {'write': 'Write a file?', 'overwrite': 'Replace the file?',
                  'discard': 'Replace the open document?'}

        def ask():
            return prompter.question(self, titles.get(kind, 'Summit assistant'), question,
                                     key=f'ai_approve_{kind}') == prompter.Button.Yes
        return self.bridge.in_window(ask)

    # -- events ------------------------------------------------------------------------

    def _on_event(self, entry):
        kind = entry.get('type')
        if kind == 'text':
            if self._streaming is None:
                self._streaming = self.add_card(Card('Assistant', '', 'assistant'))
                self.activity.say('Writing')
            self._streaming.append(entry.get('text', ''))
            return
        if kind != 'assistant' and self._streaming is not None:
            self._streaming.done()   # the reply is whole: render its Markdown
            self._streaming = None
        if kind == 'user':
            pages = entry.get('pages') or {}
            if pages.get('parts'):
                images = pages.get('images', 0)
                self.note(f'The model was given {pages["parts"]} page part(s)'
                          + (f', {images} as images.' if images else ', as text.'))
        elif kind == 'assistant':
            if self._streaming is not None:
                if entry.get('text'):
                    self._streaming.set_text(entry['text'])
                else:
                    self._streaming.done()
            elif entry.get('text'):
                self.add_card(Card('Assistant', entry['text'], 'assistant'))
            self._streaming = None
            for call in entry.get('tool_calls') or []:   # each spins until it comes back
                self._pending.append(self.add_card(ToolCard(call.get('name', ''), call.get('arguments'))))
            self._show_status(entry)
        elif kind == 'tool':
            card = next((item for item in self._pending if item.name == entry.get('name')), None)
            if card is not None:
                self._pending.remove(card)
            if entry.get('file'):
                if card is not None:
                    self._remove_card(card)   # the file line says it, with Open and Show in folder
                self.add_card(FileCard(entry['name'], entry['file'], entry.get('summary', '')))
            else:
                if card is None:
                    card = self.add_card(ToolCard(entry.get('name', '')))
                card.finish(entry.get('ok'), entry.get('summary', ''), bool(entry.get('proposed')))
            self._say_next()
        elif kind == 'file' and entry.get('path'):
            self.add_card(FileCard(entry.get('tool', ''), entry['path'], entry.get('summary', '')))
        elif kind == 'proposal':
            proposal = next((item for item in self.window.ai_proposals if item['id'] == entry.get('id')), None)
            if proposal is not None:
                self.add_card(ProposalCard(self, proposal))
        elif kind in ('fallback', 'compacted', 'pages'):
            self.note(entry.get('detail') or entry.get('note') or entry.get('text') or '', 'note')
        elif kind == 'mode':
            self.note(f'Mode: {dict((value, title) for title, value in MODES).get(entry["mode"], entry["mode"])}.')
        elif kind == 'stop' and entry.get('status') != 'done':
            self.note(f'Stopped: {entry.get("reason", "")}.', 'note')
        self._show_plan()

    def _say_next(self):
        """What the working line says: the tool that is running, or that the model thinks."""
        running = [card.name for card in self._pending]
        self.activity.say(f'Running {running[0]}' if running else 'Thinking')

    def _show_plan(self):
        """The model's own checklist (update_plan), at the top of the panel, as a to-do list."""
        steps = (self.session.plan if self.session is not None else []) or []
        if not steps:
            self.plan_box.hide()
            return
        tint = chat_motion.COLORS[chat_motion.dark(self)]
        rows = []
        for step in steps:
            status, words = step.get('status'), html.escape(str(step.get('step', '')))
            if status == 'done':
                rows.append(f'<span style="color:{tint["ok"]}">✔</span>&nbsp; '
                            f'<span style="color:{tint["muted"]}"><s>{words}</s></span>')
            elif status == 'doing':
                rows.append(f'<span style="color:{tint["accent"]}">◼</span>&nbsp; '
                            f'<b style="color:{tint["accent"]}">{words}</b>')
            elif status == 'skipped':
                rows.append(f'<span style="color:{tint["muted"]}">—&nbsp; <s>{words}</s></span>')
            else:
                rows.append(f'<span style="color:{tint["muted"]}">☐</span>&nbsp; {words}')
        done = sum(1 for step in steps if step.get('status') in ('done', 'skipped'))
        self.plan_label.setText(f'<b>Plan</b> <span style="color:{tint["muted"]}">{done}/{len(steps)}</span>'
                                '<br>' + '<br>'.join(rows))
        self.plan_box.show()

    def _show_status(self, entry):
        usage = entry.get('usage') or {}
        self.activity.add_tokens(usage.get('input', 0) + usage.get('output', 0))
        self._say_next()

    def _on_done(self, result, error):
        self._working(False)
        self.thread = None
        if self.guide is not None:
            self.guide.stage = None
            self.guide_bar.finish(not error and result is not None and result.status == 'done')
        if error:
            self.note(error, 'error')
            self.status.setText('The run failed.')
            return
        self.add_card(self._summary(result))
        self.status.setText(f'{result.status}: {result.reason} · {result.steps} step(s) · '
                            f'{result.usage.total} token(s) · {round(result.seconds)} s')
        self.window.statusBar().showMessage('The assistant finished. Every cell it wrote is marked ✓ '
                                            'for you to check.', 8000)

    def _summary(self, result):
        """What the run did, what it wrote, and what still needs a person."""
        lines = []
        replies = [card for card in self.cards if card.kind == 'assistant']
        shown = replies and replies[-1].text.strip() == (result.answer or '').strip()
        if result.answer and not shown:   # the reply bubble above already says it
            lines.append(result.answer)
        if result.changes:
            lines.append(f'{len(result.changes)} change(s): '
                         + '; '.join(change['summary'] for change in result.changes[:6]))
        if result.proposals:
            lines.append(f'{len(result.proposals)} proposal(s) above, waiting for you.')
        for path in result.files:
            lines.append(f'Wrote {path}')
        needs = llm_agent.needs_person(self.session) if self.session is not None else {}
        if needs.get('marked_cells'):
            lines.append(f'{needs["marked_cells"]} cell(s) are marked ✓ for you to double-check.')
        if needs.get('totals_not_reconciled'):
            lines.append(f'{len(needs["totals_not_reconciled"])} total(s) do not reconcile.')
        card = Card('Run summary', '\n\n'.join(lines) or 'Nothing changed.', 'summary')
        if result.undo_run:
            undo = QPushButton('Undo run')
            undo.setToolTip('Put the document back to what it was before this run (one undo step).')
            undo.clicked.connect(lambda _checked=False, button=undo: self._undo_run(button))
            card.box.addWidget(undo)
        return card

    def _undo_run(self, button):
        self.window.undo()
        button.setEnabled(False)
        button.setText('Run undone')

    # -- proposals ---------------------------------------------------------------------

    def apply_proposal(self, proposal, card):
        """Apply one proposal as a person would: one undo step, the cell marked ✓."""
        try:
            result = llm_agent.apply_proposal(self._session(), proposal)
        except Exception as error:
            card.settle(f'Could not apply it: {error}')
            return False
        card.settle('Applied.' if result.get('ok') else f'Could not apply it: {result.get("error", "")}')
        if result.get('ok') and self.running():
            self.agent.steer(f'The person applied proposal {proposal["id"]}.')
        return bool(result.get('ok'))

    def reject_proposal(self, proposal, card):
        try:
            llm_agent.reject_proposal(self._session(), proposal)
        except Exception as error:
            card.settle(f'Could not reject it: {error}')
            return False
        card.settle('Rejected.')
        if self.running():
            self.agent.steer(f'The person rejected proposal {proposal["id"]}. Do not propose it again.')
        return True

    # -- settings ------------------------------------------------------------------------

    def open_settings(self):
        dialog = AiSettingsDialog(self.window, self.settings, key=self._key)
        if prompter.exec_dialog(dialog, key='ai_settings') == int(QDialog.DialogCode.Accepted.value):
            self._key = dialog.session_key or self._key
            if self.session is not None:
                self.session.set_output_folder(setting(self.settings, 'output_folder') or None)
            index = self.mode_box.findData(setting(self.settings, 'mode'))
            if index >= 0:
                self.mode_box.setCurrentIndex(index)
        self.refresh_chip()
        return dialog


class AssistantWindow(QWidget):
    """The popped-out Assistant: the same panel in a window of its own.

    It is a child window of Summit's, so it shares the theme, stays above it and goes
    away with it. Closing it hides the assistant (``closed``); the header toggle opens
    it again in its window, and **Dock** puts it back beside the document.
    """

    closed = pyqtSignal()

    def __init__(self, parent):
        super().__init__(parent, Qt.WindowType.Window)
        self.setObjectName('assistantWindow')
        self.setWindowTitle('Summit assistant')
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

    def hold(self, panel):
        self.layout().addWidget(panel)
        panel.show()

    def closeEvent(self, event):
        super().closeEvent(event)
        self.closed.emit()


class GuidedDialog(QDialog):
    """**Guided conversion**: the PDF to convert, an example of the result, a few words,
    and whether to stop before each step."""

    def __init__(self, parent, *, source='', example='', cloud=''):
        super().__init__(parent)
        self.setWindowTitle('Guided conversion')
        self.setMinimumWidth(560)
        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        layout.addWidget(_label('Make a PDF come out like an example', 'aiTitle'))
        layout.addWidget(_label(
            'The assistant works through Summit’s steps in this window while you watch: it opens the '
            'PDF, picks the pack, extracts, shapes the tables like your example and exports in its '
            'format. Every cell it writes is marked ✓ for you to check.', 'muted'))
        form = QFormLayout()
        form.setSpacing(8)
        self.source_edit = QLineEdit(str(source or ''))
        self.source_edit.setPlaceholderText('The PDF to convert')
        form.addRow('Convert:', self._with_browse(self.source_edit, self._browse_source))
        self.example_edit = QLineEdit(str(example or ''))
        self.example_edit.setPlaceholderText('A PDF, Excel workbook or CSV that looks the way you want')
        form.addRow('Like this:', self._with_browse(self.example_edit, self._browse_example))
        self.notes = QPlainTextEdit()
        self.notes.setPlaceholderText('Anything else? For example: one row per bundle, totals at the bottom, '
                                      'only the packing list.')
        self.notes.setFixedHeight(QFontMetrics(self.notes.font()).lineSpacing() * 4 + 16)
        form.addRow('Notes:', self.notes)
        layout.addLayout(form)
        self.pause = TickBox('Stop before each step so I can look it over')
        self.pause.setChecked(True)
        layout.addWidget(self.pause)
        if cloud:
            layout.addWidget(_label(f'The example’s pages and text go to {cloud} too, with the PDF’s.', 'muted'))
        self.problem = _label('', 'muted')
        layout.addWidget(self.problem)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.start_button = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.start_button.setText('Start')
        self.start_button.setProperty('primary', True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        for edit in (self.source_edit, self.example_edit):
            edit.textChanged.connect(self._check)
        self._check()

    def _with_browse(self, edit, browse):
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        row.addWidget(edit, 1)
        button = QPushButton('Browse…')
        button.clicked.connect(lambda _checked=False: browse())
        row.addWidget(button)
        return holder

    def _start_folder(self, edit):
        text = edit.text().strip() or self.source_edit.text().strip()
        return str(Path(text).expanduser().parent) if text else str(Path.home())

    def _browse_source(self):
        path, _chosen = prompter.open_file_name(self, 'PDF to convert', self._start_folder(self.source_edit),
                                                'PDF files (*.pdf)', key='guided_source')
        if path:
            self.source_edit.setText(path)

    def _browse_example(self):
        path, _chosen = prompter.open_file_name(
            self, 'An example of the result', self._start_folder(self.example_edit),
            'Examples (*.pdf *.xlsx *.xlsm *.csv);;PDF files (*.pdf);;Excel workbooks (*.xlsx *.xlsm);;'
            'CSV files (*.csv)', key='guided_example')
        if path:
            self.example_edit.setText(path)

    def _check(self):
        source, example = self.source_edit.text().strip(), self.example_edit.text().strip()
        problem = guided.example_problem(source, example)
        self.start_button.setEnabled(not problem)
        self.problem.setText(problem if source and example else '')
        return problem

    def values(self):
        """(source, example, notes, pause)."""
        return (self.source_edit.text().strip(), self.example_edit.text().strip(),
                self.notes.toPlainText().strip(), self.pause.isChecked())


# -- settings dialog -----------------------------------------------------------------------

class SignInCodeDialog(QDialog):
    """Takes the code a provider shows instead of calling Summit back.

    The link lives in its own box with **Copy link** beside it, so a long sign-in URL
    cannot stretch the window across the screen — and so it can be carried to another
    browser when the one that opened is not the one a person is signed in to.
    """

    def __init__(self, parent, offers, url):
        super().__init__(parent)
        self.setWindowTitle('Sign in')
        self.setMinimumWidth(460)
        self.setMaximumWidth(620)
        box = QVBoxLayout(self)
        box.setSpacing(8)
        box.addWidget(_label(offers.name, 'noticeTitle'))
        box.addWidget(_label('1. Approve the sign-in in your browser. If it did not open, '
                             'copy this link into it:', 'muted'))
        link_row = QHBoxLayout()
        link_row.setSpacing(6)
        self.link = QLineEdit(url)
        self.link.setReadOnly(True)
        self.link.setCursorPosition(0)
        link_row.addWidget(self.link, 1)
        self.copy_link = QPushButton('Copy link')
        self.copy_link.clicked.connect(self._copy_link)
        link_row.addWidget(self.copy_link)
        box.addLayout(link_row)
        box.addWidget(_label('2. The page then shows you a code. Paste the whole of it here:', 'muted'))
        self.code = QLineEdit()
        self.code.setPlaceholderText('the code from the page, including the part after #')
        self.code.returnPressed.connect(self.accept)
        box.addWidget(self.code)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText('Sign in')
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        box.addWidget(buttons)
        self.code.setFocus()

    def _copy_link(self):
        copy_text(self.link.text())
        self.copy_link.setText('Copied')
        QTimer.singleShot(1200, lambda: self.copy_link.setText('Copy link'))

    def pasted(self):
        return self.code.text().strip()


def ask_for_code(parent, offers, url):
    """The code a person pastes back, or '' when they stopped. Answers automation too."""
    if prompter.active() is not None:
        return str(prompter.decide('ai_sign_in_code', 'Sign in', url, default='') or '')
    dialog = SignInCodeDialog(parent, offers, url)
    if prompter.exec_dialog(dialog, key='ai_sign_in_code') != int(QDialog.DialogCode.Accepted.value):
        return ''
    return dialog.pasted()


class AiSettingsDialog(QDialog):
    """Preferences → AI assistant…: sign in, pick a model, and everything else under Advanced.

    Signing in is the plain path: one button, the person's own subscription, no key to
    paste and nothing to look up. API keys, other providers, addresses and run limits
    live under **Advanced**, closed until somebody asks for them.

    Neither a key nor a sign-in token is ever written to QSettings: **Stay signed in**
    and **Keep this key in the system keychain** hand them to `keyring`, and otherwise
    they are remembered for this session only.
    """

    def __init__(self, parent, settings, *, key=None):
        super().__init__(parent)
        self.setWindowTitle('AI assistant')
        self.settings = settings
        self.session_key = key or None
        self._models = []
        layout = QVBoxLayout(self)
        layout.setSpacing(8)
        self._build_sign_in(layout)
        self._build_basics(layout)
        self._build_advanced(layout)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._provider_chosen()
        self._follow_sign_in()
        self.sign_in_box.currentIndexChanged.connect(self._sign_in_picked)

    # -- building ----------------------------------------------------------------------

    def _build_sign_in(self, layout):
        """The sign-in box: what a person normally uses, and nothing else."""
        box = QFrame()
        box.setObjectName('notice')
        inside = QVBoxLayout(box)
        inside.setSpacing(6)
        inside.addWidget(_label('Sign in to use the assistant', 'noticeTitle'))
        inside.addWidget(_label('Summit opens your browser and signs in to your own subscription. '
                                'There is no API key to find, and your password never reaches Summit.',
                                'muted'))
        row = QHBoxLayout()
        row.setSpacing(6)
        self.sign_in_box = QComboBox()
        for offers in llm.OAUTH.values():
            name = llm.PRESETS[offers.preset].name if offers.preset in llm.PRESETS else offers.preset
            self.sign_in_box.addItem(name if offers.works else f'{name} — not yet', offers.preset)
        self.sign_in_box.currentIndexChanged.connect(self._show_sign_in)
        self.sign_in_box.setToolTip('Which subscription to sign in to.')
        row.addWidget(self.sign_in_box, 1)
        self.sign_in_button = QPushButton('Sign in')
        self.sign_in_button.setProperty('primary', True)
        self.sign_in_button.clicked.connect(lambda _checked=False: self._sign_in())
        row.addWidget(self.sign_in_button)
        self.sign_out_button = QPushButton('Sign out')
        self.sign_out_button.clicked.connect(lambda _checked=False: self._sign_out())
        row.addWidget(self.sign_out_button)
        inside.addLayout(row)
        self.sign_in_state = _label('', 'signedIn')
        inside.addWidget(self.sign_in_state)
        self.sign_in_note = _label('', 'muted')
        inside.addWidget(self.sign_in_note)
        self.remember = QCheckBox('Stay signed in on this computer')
        self.remember.setToolTip('On: the sign-in is kept in the system keychain, or in a file only '
                                 'you can read when this computer has no keychain — never in Summit\u2019s '
                                 'settings or your project.\nOff: you sign in again when Summit starts.')
        self.remember.setChecked(llm.signed_in_where() != 'this session')
        inside.addWidget(self.remember)
        layout.addWidget(box)

    @property
    def sign_in_offers(self):
        """The sign-in the drop-down is showing."""
        return llm.OAUTH.get(self.sign_in_box.currentData())

    def _build_basics(self, layout):
        """The few things a person chooses: the model, how it works and where it writes."""
        form = QFormLayout()
        form.setSpacing(6)
        model_row = QHBoxLayout()
        self.model_box = QComboBox()
        self.model_box.setEditable(True)
        self.model_box.setCurrentText(setting(self.settings, 'model'))
        model_row.addWidget(self.model_box, 1)
        self.list_button = QPushButton('List models')
        self.list_button.clicked.connect(self._list_models)
        model_row.addWidget(self.list_button)
        self.test_button = QPushButton('Test connection')
        self.test_button.clicked.connect(self._test)
        model_row.addWidget(self.test_button)
        form.addRow('Model:', model_row)
        self.result = _label('', 'muted')
        form.addRow('', self.result)

        self.mode_box = QComboBox()
        for title, value in MODES:
            self.mode_box.addItem(title, value)
        self.mode_box.setCurrentIndex(max(0, self.mode_box.findData(setting(self.settings, 'mode'))))
        form.addRow('Mode:', self.mode_box)

        self.view_box = QComboBox()
        for title, value in VIEWS:
            self.view_box.addItem(title, value)
        self.view_box.setCurrentIndex(max(0, self.view_box.findData(setting(self.settings, 'pdf_view'))))
        form.addRow('What it sees:', self.view_box)

        folder_row = QHBoxLayout()
        self.folder = QLineEdit(setting(self.settings, 'output_folder'))
        self.folder.setPlaceholderText('Summit output, beside the document')
        folder_row.addWidget(self.folder, 1)
        choose = QPushButton('Choose…')
        choose.clicked.connect(self._choose_folder)
        folder_row.addWidget(choose)
        form.addRow('Autopilot writes to:', folder_row)
        layout.addLayout(form)

    def _build_advanced(self, layout):
        """Everything a regular user never needs: keys, other providers and the limits."""
        self.advanced_button = QPushButton()
        self.advanced_button.setObjectName('disclosure')
        self.advanced_button.setCheckable(True)
        self.advanced_button.setFlat(True)
        self.advanced_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.advanced_button.toggled.connect(self._show_advanced)
        layout.addWidget(self.advanced_button)

        self.advanced = QWidget()
        form = QFormLayout(self.advanced)
        form.setContentsMargins(12, 0, 0, 0)
        form.setSpacing(6)

        self.provider_box = QComboBox()
        for preset in llm.PRESETS.values():
            where = llm.locality(llm._default_base(preset)) if preset.base_url else 'cloud'
            self.provider_box.addItem(
                f'{preset.name} ({"on this computer" if where == "local" else where})', preset.id)
        self.provider_box.setCurrentIndex(max(0, self.provider_box.findData(setting(self.settings, 'provider'))))
        self.provider_box.currentIndexChanged.connect(self._provider_chosen)
        form.addRow('Provider:', self.provider_box)

        self.base_url = QLineEdit(setting(self.settings, 'base_url'))
        form.addRow('Address:', self.base_url)

        self.key_edit = QLineEdit(self.session_key or '')
        self.key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_edit.setPlaceholderText('From the environment or the keychain when left empty')
        form.addRow('API key:', self.key_edit)
        self.keychain = QCheckBox('Keep this key in the system keychain')
        form.addRow('', self.keychain)
        self.advanced_note = _label('', 'muted')
        form.addRow('', self.advanced_note)

        self.steps = self._number(form, 'Most replies a run:', 'max_steps', 2000,
                                  '0: 200 on autopilot, 20 when proposing')
        self.minutes = self._number(form, 'Most minutes a run:', 'max_minutes', 600, '0: 30 minutes')
        self.tokens = self._number(form, 'Token budget a run:', 'max_tokens', 100_000_000, '0: 2,000,000')
        self.context = self._number(form, 'Context window:', 'context', 10_000_000,
                                    "0: the provider's usual one")

        connect = QPushButton('Connect an agent app…')
        connect.setToolTip('Show the settings Claude Code, Claude Desktop, Codex, Cursor, VS Code or '
                           'LM Studio need to drive Summit themselves.')
        connect.clicked.connect(self._connect_an_app)
        form.addRow('', connect)
        layout.addWidget(self.advanced)
        self.advanced_button.setChecked(bool(setting(self.settings, 'advanced')))
        self._show_advanced(self.advanced_button.isChecked())

    def _show_advanced(self, open_now):
        self.advanced_button.setText(('▾ ' if open_now else '▸ ')
                                     + 'Advanced: API keys, other providers and limits')
        self.advanced.setVisible(bool(open_now))
        save_setting(self.settings, 'advanced', '1' if open_now else '')
        self.adjustSize()

    def _number(self, form, title, name, maximum, hint):
        box = QSpinBox()
        box.setRange(0, maximum)
        box.setValue(setting(self.settings, name))
        box.setSpecialValueText(hint)
        form.addRow(title, box)
        return box

    # -- the provider --------------------------------------------------------------------

    @property
    def preset(self):
        return llm.PRESETS[self.provider_box.currentData()]

    def _provider_chosen(self):
        preset = self.preset
        self.base_url.setPlaceholderText(llm._default_base(preset))
        self.key_edit.setEnabled(preset.needs_key or bool(preset.key_env))
        self.keychain.setEnabled(self.key_edit.isEnabled())
        found, where = llm.find_key(preset.id)
        offers = llm.oauth_for(preset.id)
        self.advanced_note.setText(
            f'A key is already there ({where}).' if found and not self.key_edit.text()
            else offers.note if offers is not None and not offers.works
            else '' if preset.needs_key else 'This provider needs no key.')
        self._show_sign_in()

    def _usable(self, preset_id):
        """Whether a provider can run as it stands: no key needed, a key, or a sign-in."""
        preset = llm.PRESETS[preset_id]
        return (not preset.needs_key or bool(self.key_edit.text().strip()) or bool(llm.find_key(preset_id)[0])
                or bool(llm.signed_in(preset_id)))

    def _follow_sign_in(self):
        """A kept sign-in is used when nothing else has been set up.

        Signing in chooses the provider, but a sign-in kept from an earlier session never
        did, so the dialog stayed on Ollama (with no model) beside a ✓ Signed in to
        Claude, and List models asked localhost:11434. A provider with a model chosen
        and a way to run is left alone.
        """
        chosen = self.provider_box.currentData()
        if chosen in llm.OAUTH:
            self.sign_in_box.setCurrentIndex(self.sign_in_box.findData(chosen))
        if self.model_box.currentText().strip() and self._usable(chosen):
            return
        for offers in llm.sign_ins():
            if offers.preset != chosen and llm.signed_in(offers.preset):
                self.sign_in_box.setCurrentIndex(self.sign_in_box.findData(offers.preset))
                self._signed_in_with(offers)
                return

    def _sign_in_picked(self):
        """Choosing a subscription that is already signed in means: use it."""
        offers = self.sign_in_offers
        if offers is not None and offers.works and llm.signed_in(offers.preset):
            self._signed_in_with(offers)

    def _show_sign_in(self):
        """Who is signed in, where it is kept and how long is left — or what to do."""
        offers = self.sign_in_offers
        if offers is None:
            return
        who = llm.signed_in(offers.preset)
        name = llm.PRESETS[offers.preset].name if offers.preset in llm.PRESETS else offers.preset
        self.sign_out_button.setEnabled(bool(who))
        self.sign_in_button.setEnabled(offers.works and not who)
        self.sign_in_button.setText('Signed in' if who else offers.name if offers.works else 'Sign in')
        if who:
            minutes = f", about {who['expires_in'] // 60} min left" if who.get('expires_in') else ''
            self.sign_in_state.setText(
                f"✓ Signed in to {name}" + (f" as {who['account']}" if who.get('account') else '')
                + f" · kept in {who['where']}{minutes}")
            self.sign_in_note.setText('Summit will use this subscription; no API key is needed.'
                                      if who['where'] != 'this session' else
                                      'This sign-in ends when Summit closes — tick Stay signed in to keep it.')
        else:
            self.sign_in_state.setText(f'Not signed in to {name}.')
            self.sign_in_note.setText(offers.note)
        self.sign_in_state.setProperty('on', 'yes' if who else 'no')
        self.sign_in_state.style().unpolish(self.sign_in_state)
        self.sign_in_state.style().polish(self.sign_in_state)
        self.sign_in_state.setToolTip(offers.note)

    def _sign_in(self, offers=None):
        """Open the provider's page and take the sign-in back from the browser."""
        offers = offers or self.sign_in_offers
        if offers is None:
            return
        answer = prompter.question(
            self, 'Sign in', f'{offers.name}?\n\n{offers.note}\n\nSummit will open your browser. '
            'The sign-in is kept ' + ('on this computer, so you stay signed in.'
                                      if self.remember.isChecked()
                                      else 'for this session only (tick Stay signed in to keep it).'),
            key='ai_sign_in')
        if answer != prompter.Button.Yes:
            return
        try:
            attempt = llm.start_sign_in(offers.preset, keychain=self.remember.isChecked())
        except llm.ProviderError as error:
            prompter.warning(self, 'Sign in', str(error))
            return
        self.sign_in_button.setEnabled(False)
        try:
            who = self._paste_code(attempt, offers) if not attempt.listens else self._await_code(attempt)
        except llm.ProviderError as error:
            attempt.cancel()
            self.result.setText(str(error))
            prompter.warning(self, 'The sign-in did not finish', str(error))
            return
        finally:
            self.sign_in_button.setEnabled(True)
            self._show_sign_in()
        if who is None:
            return
        self._signed_in_with(offers)
        self.result.setText(f"Signed in{' as ' + who['account'] if who.get('account') else ''}.")
        return who

    def _paste_code(self, attempt, offers):
        """Claude shows a code on its own page; the person pastes it back here."""
        code = ask_for_code(self, offers, attempt.url)
        if not code:
            attempt.cancel()
            self.result.setText('The sign-in was stopped; nothing was kept.')
            return None
        return attempt.finish(code)

    def _await_code(self, attempt):
        """A provider that sends the code back to Summit itself: wait for the browser."""
        from PyQt6.QtCore import QCoreApplication, QEventLoop, QTimer
        self.sign_in_state.setText('Waiting for your browser…')
        deadline = QTimer()
        deadline.setSingleShot(True)
        deadline.start(300_000)
        try:
            while deadline.isActive() and attempt.answer() is None:
                QCoreApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 50)
            if attempt.answer() is None:
                attempt.cancel()
                self.result.setText('The sign-in timed out.')
                return None
            return attempt.wait(0.1)
        finally:
            deadline.stop()

    def _signed_in_with(self, offers):
        """A sign-in chooses the provider, and a model to start with when there is none."""
        switched = self.provider_box.currentData() != offers.preset
        index = self.provider_box.findData(offers.preset)
        if index >= 0:
            self.provider_box.setCurrentIndex(index)
        if switched or not self.model_box.currentText().strip():
            # Another provider's model name means nothing here.
            self.model_box.clear()
            self.model_box.setCurrentText(FIRST_MODEL.get(offers.preset, ''))
            self.result.setText('')
        self._show_sign_in()

    def _sign_out(self, offers=None):
        offers = offers or self.sign_in_offers
        if offers is None:
            return
        llm.forget_tokens(offers.preset)
        name = llm.PRESETS[offers.preset].name if offers.preset in llm.PRESETS else offers.preset
        self.result.setText(f'Signed out of {name}.')
        self._show_sign_in()

    def _provider(self):
        """A provider from what the dialog shows now, for listing models or testing."""
        return llm.make_provider(self.preset.id, self.model_box.currentText().strip(),
                                 base_url=self.base_url.text().strip() or None,
                                 key=self.key_edit.text().strip() or None,
                                 context=self.context.value() or None)

    def _list_models(self):
        try:
            provider = self._provider()
            self._models = provider.list_models()
            new = provider.new_models()
        except llm.ProviderError as error:
            self.result.setText(str(error))
            return
        chosen = self.model_box.currentText().strip()
        self.model_box.clear()
        self.model_box.addItems(self._models)
        for index, slug in enumerate(self._models):
            if slug in new:
                self.model_box.setItemData(index, f'{slug} is {llm.NEW_MODEL_NOTE}.', Qt.ItemDataRole.ToolTipRole)
        self.model_box.setCurrentText(chosen or (self._models[0] if self._models else ''))
        found = f'{len(self._models)} model(s).' if self._models else 'The provider listed none.'
        if new:
            found += f' New since this Summit was released, so they may not integrate fully: {", ".join(new)}.'
        self.result.setText(found)

    def _test(self):
        try:
            report = llm.test_connection(self._provider())
        except llm.ProviderError as error:
            self.result.setText(str(error))
            return
        if report.get('error'):
            self.result.setText(report['error'])
            return
        self.result.setText(f'Reachable. Tool calls: {report.get("tools", "?")}; '
                            f'images: {"yes" if report.get("images") else "no"}.'
                            + (f' {report["model_note"]}' if report.get('model_note') else ''))

    def _choose_folder(self):
        folder = prompter.existing_directory(self, 'Folder for the assistant\'s files',
                                             self.folder.text() or str(Path.home()), key='ai_output_folder')
        if folder:
            self.folder.setText(folder)

    def _connect_an_app(self):
        import appinfo
        command = appinfo.cli_command() if hasattr(appinfo, 'cli_command') else 'summit-form-converter'
        folder = self.folder.text().strip() or str(Path.home() / 'Documents')
        config = ('{\n  "mcpServers": {\n    "summit": {\n      "command": "' + str(command).replace('\\', '\\\\')
                  + '",\n      "args": ["mcp", "--root", "' + folder.replace('\\', '\\\\') + '"]\n    }\n  }\n}')
        prompter.information(self, 'Connect an agent app',
                             'An agent app (Claude Code, Claude Desktop, Codex, Cursor, VS Code, LM Studio) '
                             'starts Summit itself and drives it with the same tools. Put this in the app\'s '
                             'MCP settings:\n\n' + config
                             + '\n\nAUTOMATION.md has the file each app expects, and the options '
                               '(--window, --read-only, --overwrite).')

    def accept(self):
        save_setting(self.settings, 'provider', self.preset.id)
        save_setting(self.settings, 'model', self.model_box.currentText().strip())
        save_setting(self.settings, 'base_url', self.base_url.text().strip())
        save_setting(self.settings, 'mode', self.mode_box.currentData())
        save_setting(self.settings, 'pdf_view', self.view_box.currentData())
        for name, box in (('max_steps', self.steps), ('max_minutes', self.minutes),
                          ('max_tokens', self.tokens), ('context', self.context)):
            save_setting(self.settings, name, box.value())
        save_setting(self.settings, 'output_folder', self.folder.text().strip())
        typed = self.key_edit.text().strip()
        if typed:
            self.session_key = typed
            if self.keychain.isChecked():
                try:
                    llm.store_key(self.preset.id, typed, keychain=True)
                except llm.ProviderError as error:
                    prompter.warning(self, 'The key was not kept', str(error))
            else:
                llm.store_key(self.preset.id, typed)  # this session only
        super().accept()

