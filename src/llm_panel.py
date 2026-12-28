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
import threading

from PyQt6.QtCore import Qt, QObject, QThread, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices, QFontMetrics, QTextDocument
from PyQt6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout,
                             QFrame, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton,
                             QScrollArea, QSizePolicy, QSpinBox, QVBoxLayout, QWidget)

import filetools
import llm_agent
import llm_providers as llm
import prompter
from automation_session import GuiSession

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
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 9, 12, 6)
        outer.setSpacing(4)
        self.box = QVBoxLayout()   # the bubble's content; a subclass adds to it
        self.box.setContentsMargins(0, 0, 0, 0)
        self.box.setSpacing(3)
        outer.addLayout(self.box)
        self.title = _label(title, 'cardWho', wrap=False) if title else None
        if self.title is not None:
            self.box.addWidget(self.title)
        self.body = _label('')
        self.body.setOpenExternalLinks(True)
        self.box.addWidget(self.body)
        self.copy_button = self._action('Copy', 'Copy this message as plain text.', self.copy)
        self.markdown_button = self._action('Copy as Markdown',
                                            'Copy this message as Markdown, with its headings, lists '
                                            'and tables kept.', self.copy_markdown)
        self.actions = QHBoxLayout()
        self.actions.setContentsMargins(0, 0, 0, 0)
        self.actions.setSpacing(0)
        self.actions.addWidget(self.copy_button)
        self.actions.addWidget(self.markdown_button)
        self.actions.addStretch(1)
        outer.addLayout(self.actions)
        self._show()

    def _action(self, text, hint, call):
        button = QPushButton(text)
        button.setObjectName('cardAction')
        button.setToolTip(hint)
        button.setFlat(True)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.clicked.connect(lambda _checked=False: call())
        return button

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
        if has_text and not streaming and self.kind in MARKDOWN_KINDS:
            self.body.setTextFormat(Qt.TextFormat.RichText)
            self.body.setText(rich_text(self.text))
        else:
            self.body.setTextFormat(Qt.TextFormat.PlainText)
            self.body.setText(self.text)
        self.body.setVisible(has_text)
        self.copy_button.setVisible(has_text)
        self.markdown_button.setVisible(has_text)

    def fit(self, width):
        """Keep a person's bubble narrower than the pane, as a chat does."""
        self.setMaximumWidth(int(width * 0.82) if self.kind == 'user' else 16_777_215)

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
        top.setSpacing(6)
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

        self.plan_label = _label('', 'muted')
        self.plan_label.hide()
        layout.addWidget(self.plan_label)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setObjectName('assistantTranscript')
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        holder = QWidget()
        self.transcript = QVBoxLayout(holder)
        self.transcript.setContentsMargins(0, 0, 0, 0)
        self.transcript.setSpacing(8)
        self.transcript.addWidget(self._build_empty())
        self.transcript.addStretch(1)
        self.scroll.setWidget(holder)
        layout.addWidget(self.scroll, 1)

        self.status = _label('', 'muted')
        layout.addWidget(self.status)

        box = QFrame()
        box.setObjectName('assistantComposer')
        inside = QVBoxLayout(box)
        inside.setContentsMargins(10, 8, 8, 6)
        inside.setSpacing(4)
        self.composer = Composer()
        self.composer.sent.connect(self.send)
        inside.addWidget(self.composer)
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
            self._show_empty()
            return
        where = llm.locality(setting(self.settings, 'base_url') or llm._default_base(preset))
        badge = {'local': 'Local', 'network': 'Your network', 'cloud': 'Cloud'}.get(where, where)
        signed = llm.signed_in(preset.id)
        self.chip.setText(f'{preset.name} · {model} · {badge}'
                          + (' · signed in' if signed and not llm.find_key(preset.id)[0] else ''))
        self.chip.setToolTip('Local: nothing leaves this computer. Cloud: the pages and tables of this '
                            'document go to the provider you agreed to.')
        self._show_empty()

    # -- the transcript --------------------------------------------------------------

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_cards()

    def _fit_cards(self):
        width = max(220, self.scroll.viewport().width() - 4)
        for card in self.cards:
            card.fit(width)

    def add_card(self, card):
        at = self.transcript.count() - 1
        if card.kind == 'user':   # the person's words hug their bubble, on the right
            self.transcript.insertWidget(at, card, 0, Qt.AlignmentFlag.AlignRight)
        else:                     # the model's and the tools' fill the pane
            self.transcript.insertWidget(at, card)
        self.cards.append(card)
        card.fit(max(220, self.scroll.viewport().width() - 4))
        self._show_empty()
        self._to_bottom()
        return card

    def _to_bottom(self):
        """Show the newest bubble, now and again once the layout has settled."""
        def end():
            try:
                bar = self.scroll.verticalScrollBar()
            except RuntimeError:   # the pane is gone
                return
            bar.setValue(bar.maximum())
        end()
        QTimer.singleShot(0, end)

    def note(self, text, kind='note'):
        return self.add_card(Card('', '' if text is None else str(text), kind))

    def clear(self):
        """Start a new conversation: the cards go, the document does not change."""
        for card in self.cards:
            card.setParent(None)
            card.deleteLater()
        self.cards.clear()
        self._streaming = None
        self.agent = None
        self.plan_label.hide()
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

    def ask(self, task, *, mode=None):
        """Start a run on ``task``, or steer the run that is going."""
        task = str(task).strip()
        if not task:
            return False
        if mode is not None:
            index = self.mode_box.findData(mode)
            if index >= 0:
                self.mode_box.setCurrentIndex(index)
        if self.running():
            self.agent.steer(task)
            self.add_card(Card('You, while it works', task, 'user'))
            return True
        provider = self._provider()
        if provider is None:
            return False
        self.add_card(Card('You', task, 'user'))
        session = self._session()
        self.agent = llm_agent.Agent(
            session, provider, mode=self.mode, pdf_view=setting(self.settings, 'pdf_view'),
            limits=make_limits(self.settings, self.mode), output_folder=session.output_folder,
            approve=self._approve, on_event=None, tools=setting(self.settings, 'tools') or 'auto',
            tool_calls=setting(self.settings, 'tool_calls') or 'auto', in_window=self.bridge.in_window)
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
            self.status.setText('Stopping…')

    def wait(self, seconds=120):
        """Wait for the run to end, keeping the window alive (tests and closing)."""
        from PyQt6.QtCore import QCoreApplication, QEventLoop
        import time
        deadline = time.monotonic() + seconds
        while self.running() and time.monotonic() < deadline:
            QCoreApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 20)
            time.sleep(0.005)
        return not self.running()

    def _working(self, busy):
        self.send_button.setText('Send to the model' if busy else 'Send')
        self.stop_button.setEnabled(busy)
        self.settings_button.setEnabled(not busy)
        self.new_button.setEnabled(not busy)
        self._show_empty()
        self.status.setText('Working…' if busy else self.status.text())

    def _mode_chosen(self):
        save_setting(self.settings, 'mode', self.mode)
        if self.running():
            self.agent.set_mode(self.mode)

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
            self._show_status(entry)
        elif kind == 'tool' and entry.get('file'):
            self.add_card(FileCard(entry['name'], entry['file'], entry.get('summary', '')))
        elif kind == 'file' and entry.get('path'):
            self.add_card(FileCard(entry.get('tool', ''), entry['path'], entry.get('summary', '')))
        elif kind == 'tool':
            state = 'proposed' if entry.get('proposed') else '' if entry.get('ok') else 'failed: '
            title = f'{entry["name"]}' + (f' · {state.strip(": ")}' if state else '')
            self.add_card(Card(title, entry.get('summary', ''), 'tool' if entry.get('ok') else 'error'))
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

    def _show_plan(self):
        """The model's own checklist (update_plan), at the top of the panel."""
        steps = (self.session.plan if self.session is not None else []) or []
        if not steps:
            self.plan_label.hide()
            return
        marks = {'done': '✓', 'doing': '▶', 'todo': '·', 'skipped': '—'}
        lines = [f'{marks.get(step.get("status"), "·")} {step.get("step", "")}' for step in steps]
        self.plan_label.setText('Plan\n' + '\n'.join(lines))
        self.plan_label.show()

    def _show_status(self, entry):
        usage = entry.get('usage') or {}
        tokens = usage.get('input', 0) + usage.get('output', 0)
        step = entry.get('step', 0)
        self.status.setText(f'Step {step} · {tokens} token(s) this reply'
                            + (f' · {entry["seconds"]} s' if entry.get('seconds') else ''))

    def _on_done(self, result, error):
        self._working(False)
        self.thread = None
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
        if result.answer:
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
        card = Card('Run summary', '\n'.join(lines) or 'Nothing changed.', 'summary')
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
        index = self.provider_box.findData(offers.preset)
        if index >= 0:
            self.provider_box.setCurrentIndex(index)
        if not self.model_box.currentText().strip():
            self.model_box.setCurrentText(FIRST_MODEL.get(offers.preset, ''))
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
            self._models = self._provider().list_models()
        except llm.ProviderError as error:
            self.result.setText(str(error))
            return
        chosen = self.model_box.currentText().strip()
        self.model_box.clear()
        self.model_box.addItems(self._models)
        self.model_box.setCurrentText(chosen or (self._models[0] if self._models else ''))
        self.result.setText(f'{len(self._models)} model(s).' if self._models else 'The provider listed none.')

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
                            f'images: {"yes" if report.get("images") else "no"}.')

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

