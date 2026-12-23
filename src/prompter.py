"""One place for every question Summit asks a person.

The window's dialog calls go through these functions. For a person they open
the usual Qt dialog with exactly the arguments given. Under automation (a
headless session, the CLI, or a tool call; see ``automated``) no dialog ever
opens: a question gets the answer the automation holds for its key, or else
the answer Esc would give, and is recorded; information, warnings and errors
are recorded instead of shown. Automation thus removes the questions, never
the checks behind them: a refused question leaves things as a person's Cancel
would, and the caller reports why.
"""
from __future__ import annotations

from contextlib import contextmanager

from PyQt6.QtWidgets import QDialog, QFileDialog, QInputDialog, QMessageBox

Button = QMessageBox.StandardButton
# What Esc picks among a question's buttons, most cautious first.
_ESCAPE_ORDER = (Button.Cancel, Button.No, Button.Abort, Button.Close, Button.Ignore, Button.NoToAll)
_AFFIRMATIVE = (Button.Yes, Button.Ok, Button.Save, Button.Apply, Button.Open)


class Automation:
    """Answers given in advance, and a record of what was asked and shown.

    ``answers`` maps a prompt key to its answer: a ``QMessageBox.StandardButton``,
    a button name ('yes', 'discard', 'yes_to_all'), True (the affirmative button)
    or False (Esc) for questions; a path or list of paths for file choosers; a
    string or number for input boxes; any value for ``decide``.
    """

    def __init__(self, answers=None):
        self.answers = dict(answers or {})
        self.questions = []   # {'key', 'title', 'text', 'answer', 'by': 'answer' | 'escape'}
        self.messages = []    # {'level', 'title', 'text'}

    def mark(self):
        """A position to read new records from (see ``since``)."""
        return len(self.questions), len(self.messages)

    def since(self, mark):
        """(questions, messages) recorded after ``mark``."""
        return self.questions[mark[0]:], self.messages[mark[1]:]

    def refused(self, mark=(0, 0)):
        """Questions after ``mark`` that had no answer and were answered as Esc would."""
        return [question for question in self.since(mark)[0] if question['by'] == 'escape']

    def _record(self, key, title, text, answer, by):
        self.questions.append({'key': key, 'title': str(title), 'text': str(text),
                               'answer': answer, 'by': by})

    def _message(self, level, title, text):
        self.messages.append({'level': level, 'title': str(title), 'text': str(text)})


_active: list[Automation] = []


@contextmanager
def automated(answers=None, *, automation=None):
    """Answer every prompt inside the block from ``automation`` (or a new one)."""
    automation = automation if automation is not None else Automation(answers)
    hold(automation)
    try:
        yield automation
    finally:
        release(automation)


def hold(automation):
    """Answer prompts from ``automation`` until ``release``: for work that outlives the
    call that started it, such as an extraction an agent waits for across calls."""
    _active.append(automation)


def release(automation, *, every=False):
    """Undo the latest ``hold`` (or ``automated``) of ``automation``; all of them with ``every``."""
    for index in range(len(_active) - 1, -1, -1):
        if _active[index] is automation:
            del _active[index]
            if not every:
                return


def active():
    """The automation answering prompts now, or None when a person does."""
    return _active[-1] if _active else None


def _name(button):
    return getattr(button, 'name', str(button))


def _escape(buttons, default):
    for button in _ESCAPE_ORDER:
        if buttons & button:
            return button
    if default not in (None, Button.NoButton):
        return default
    for button in Button:
        if button != Button.NoButton and buttons & button:
            return button
    return Button.NoButton


def _button(answer, buttons, escape):
    if isinstance(answer, Button):
        button = answer
    elif isinstance(answer, bool):
        button = next((b for b in _AFFIRMATIVE if buttons & b), escape) if answer else escape
    elif isinstance(answer, str):
        button = getattr(Button, ''.join(part.capitalize() for part in answer.split('_')), None)
        if button is None:
            raise ValueError(f'{answer!r} is not a dialog button')
    else:
        raise ValueError(f'{answer!r} is not an answer to a question')
    if not buttons & button:
        raise ValueError(f'{_name(button)} is not one of this question\'s buttons')
    return button


def question(parent, title, text, *rest, key):
    """``QMessageBox.question(parent, title, text, buttons=Yes|No, default=NoButton)``."""
    automation = active()
    if automation is None:
        return QMessageBox.question(parent, title, text, *rest)
    buttons = rest[0] if rest else Button.Yes | Button.No
    default = rest[1] if len(rest) > 1 else Button.NoButton
    escape = _escape(buttons, default)
    if key in automation.answers:
        button = _button(automation.answers[key], buttons, escape)
        automation._record(key, title, text, _name(button), 'answer')
    else:
        button = escape
        automation._record(key, title, text, _name(button), 'escape')
    return button


def _show(level, parent, title, text, rest):
    automation = active()
    if automation is None:
        return getattr(QMessageBox, level)(parent, title, text, *rest)
    automation._message(level, title, text)
    return Button.Ok


def information(parent, title, text, *rest):
    return _show('information', parent, title, text, rest)


def warning(parent, title, text, *rest):
    return _show('warning', parent, title, text, rest)


def critical(parent, title, text, *rest):
    return _show('critical', parent, title, text, rest)


def decide(key, title, text, *, default=None):
    """For a custom question dialog: under automation, its answer for ``key`` (or
    ``default``, recorded as refused). Callers ask ``active()`` first and show
    their own dialog to a person."""
    automation = active()
    if key in automation.answers:
        answer = automation.answers[key]
        automation._record(key, title, text, answer, 'answer')
        return answer
    automation._record(key, title, text, default, 'escape')
    return default


def _chosen(key, title, refused):
    automation = active()
    if key in automation.answers:
        answer = automation.answers[key]
        automation._record(key, title, '', answer, 'answer')
        return answer
    automation._record(key, title, '', refused, 'escape')
    return refused


def open_file_name(parent, *args, key):
    if active() is None:
        return QFileDialog.getOpenFileName(parent, *args)
    return str(_chosen(key, args[0] if args else 'Open', '') or ''), ''


def open_file_names(parent, *args, key):
    if active() is None:
        return QFileDialog.getOpenFileNames(parent, *args)
    paths = _chosen(key, args[0] if args else 'Open', [])
    return [str(path) for path in ([paths] if isinstance(paths, str) else paths or [])], ''


def save_file_name(parent, *args, key):
    if active() is None:
        return QFileDialog.getSaveFileName(parent, *args)
    return str(_chosen(key, args[0] if args else 'Save', '') or ''), ''


def existing_directory(parent, *args, key):
    if active() is None:
        return QFileDialog.getExistingDirectory(parent, *args)
    return str(_chosen(key, args[0] if args else 'Choose folder', '') or '')


def get_text(parent, *args, key, **options):
    if active() is None:
        return QInputDialog.getText(parent, *args, **options)
    automation = active()
    title = args[0] if args else ''
    if key in automation.answers:
        return str(_chosen(key, title, '')), True
    _chosen(key, title, '')
    return '', False


def get_int(parent, *args, key, **options):
    if active() is None:
        return QInputDialog.getInt(parent, *args, **options)
    automation = active()
    title = args[0] if args else ''
    if key in automation.answers:
        return int(_chosen(key, title, 0)), True
    _chosen(key, title, 0)
    return 0, False


def exec_dialog(dialog, *, key):
    """``dialog.exec()`` for a person; under automation the dialog is never shown
    and the result is the answer for ``key``, else Rejected."""
    if active() is None:
        return dialog.exec()
    title = dialog.windowTitle() if hasattr(dialog, 'windowTitle') else key
    return _chosen(key, title, int(QDialog.DialogCode.Rejected.value))
