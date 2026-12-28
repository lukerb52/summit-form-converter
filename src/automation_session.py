"""Document sessions that automation drives: the real Summit window, shown or not.

Tools (``automation_tools``) act on a ``Session``. A session wraps one
``MainWindow``, so a tool takes the code paths a person's clicks take: PDF
sources, ✓ marks, row types, formulas and undo behave exactly as they do for a
person. On top of the window a session adds what automation needs:

* prompts answered without dialogs (``prompter``), from policy answers;
* the folders files may be read from and written to, and a refusal to ever
  write over an input file;
* background work such as extraction as jobs: a call waits for its job up to the
  session's ``call_seconds`` (MCP clients time calls out) and otherwise returns
  the job, for ``wait_for_job``;
* one undo step per tool call, and ✓ marks with provenance on every cell a tool
  writes (a tool never verifies a value; only a person does).

``HeadlessSession`` makes its own window, offscreen unless asked to show it,
with a private copy of the user's settings so that automation never changes
saved preferences. ``GuiSession`` acts on a window a person is using: prompts
are answered automatically only while a tool call runs.

A front end may set three hooks: ``on_wait(interruptible)``, called while a call
waits (the MCP server reads its input there and raises ``Cancelled`` when the
client cancels); ``confirm(text)``, which asks a person a yes/no question and
returns True, False or None (nobody to ask); and ``call_seconds``.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import os
from pathlib import Path
import sys
import tempfile
import time

import prompter

# Answers to Summit's questions when nobody is there to ask (see prompter). A
# question without an answer gets the cautious one (what Esc would do) and the
# tool reports it, so the caller can ask again with an explicit choice.
DEFAULT_ANSWERS = {
    'export_unverified': True,    # exports are explicit calls; the tool reports open checks
    'open_exported_file': False,  # never open another application
    'ocr_policy': True,           # an extraction that needs whole-page OCR runs it
    'tally_policy': False,        # the supplier tally batch is a separate workflow
    'linked_fill': None,          # linked cells change only through their own edits
    'apply_rereads': False,       # re-reads are proposals, never applied by a dialog
}

# How long one call may wait for an extraction (OCR at every resolution is slow).
EXTRACTION_TIMEOUT = 3600


class SessionError(Exception):
    """A request the session refuses or cannot do; the message says how to fix it."""


class Cancelled(SessionError):
    """The caller cancelled the call (or went away) while it waited."""


def ensure_application(visible=False):
    """The QApplication, created offscreen unless a visible window is wanted."""
    global _application
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance()
    if app is None:
        if not visible:
            os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        os.environ.setdefault('MPLBACKEND', 'Agg')
        app = QApplication([sys.argv[0] if sys.argv else 'summit-form-converter'])
        app.setApplicationName('Summit Form Converter')
        app.setOrganizationName('Summit')
        _application = app  # Python must hold it, or it is deleted before the window exists
    return app


_application = None


def private_settings(path, seed=True):
    """A settings file of the session's own, seeded from the user's saved settings."""
    from PyQt6.QtCore import QSettings
    settings = QSettings(str(path), QSettings.Format.IniFormat)
    if seed:
        user = QSettings('Summit', 'FormConverter')
        for key in user.allKeys():
            settings.setValue(key, user.value(key))
    settings.sync()
    return settings


def _now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class Job:
    """Work a tool started that can outlive its call: an extraction or a re-read.

    ``done()`` says the work has stopped; ``finish()`` then gives the tool's result
    (or raises SessionError); ``cancel()`` asks the work to stop."""

    def __init__(self, number, tool, what, *, done, finish, cancel, timeout):
        self.id = f'job-{number}'
        self.tool, self.what = tool, what
        self.timeout = timeout
        self.started = time.monotonic()
        self.state = 'running'  # then done, failed or cancelled
        self.result = None      # the tool's result, or {'error': …}
        self._done, self._finish, self._cancel = done, finish, cancel
        self.stopping = None    # why it was asked to stop

    def seconds(self):
        return round(time.monotonic() - self.started)

    def describe(self):
        return {'id': self.id, 'tool': self.tool, 'state': self.state, 'seconds': self.seconds()}


class Session:
    """One document in one Summit window, for tools to act on."""

    def __init__(self, window, *, roots=(), automation=None, allow_overwrite=False, actor=None,
                 read_only=False):
        self.window = window
        self.roots = [Path(root).expanduser().resolve() for root in roots]
        self.automation = automation or prompter.Automation(DEFAULT_ANSWERS)
        self.allow_overwrite = bool(allow_overwrite)
        # Tool access classes allowed (automation_tools.ACCESS); read-only sessions look and run.
        self.access = {'read', 'run'} if read_only else {'read', 'run', 'edit', 'write'}
        # Who writes cells: recorded with every ✓ mark a tool sets (a model adds its name).
        self.actor = dict(actor or {'by': 'automation'})
        self.inputs: set[Path] = set()  # every file opened in this session: never written
        self.plan: list[dict] = []      # update_plan's checklist
        # A guided conversion's example of the result the person wants (view_example), or None.
        self.example: Path | None = None
        # What each undoable tool call changed, newest last: 'document' or 'pages'.
        self.undo_kinds: list[str] = []
        self.jobs: dict[str, Job] = {}
        self._job_count = 0
        self.call_seconds = None   # most a call waits for its job; None: until the job stops
        self.on_wait = None        # hooks a front end may set (see the module docstring)
        self.confirm = None
        # Which pages view_pages shows by default: 'staged' after a PDF is opened or its
        # pages arranged, 'extracted' once tables are read; None: decide from the window.
        self.pages_view = None
        window.extraction_finished.connect(self._extraction_finished)

    def _extraction_finished(self, ok, _message):
        if ok:
            self.pages_view = 'extracted'

    # -- prompts ------------------------------------------------------------------

    @contextmanager
    def automated(self, **answers):
        """Answer prompts inside the block from this session (plus ``answers``)."""
        saved = dict(self.automation.answers)
        self.automation.answers.update(answers)
        try:
            with prompter.automated(automation=self.automation):
                yield self.automation
        finally:
            self.automation.answers = saved

    # -- files ---------------------------------------------------------------------

    def _need_roots(self):
        if not self.roots:
            raise SessionError('No folder is open to this session, so it cannot read or write files. '
                               'Start it with --root DIR (or add a root folder in the client).')

    def _resolve(self, path):
        self._need_roots()
        target = Path(str(path)).expanduser()
        if not target.is_absolute():
            target = self.roots[0] / target
        target = target.resolve()
        if not any(target == root or root in target.parents for root in self.roots):
            raise SessionError(f'{target} is outside the folders open to this session: '
                               + ', '.join(str(root) for root in self.roots) + '.')
        return target

    def readable(self, path, suffixes=None):
        """A file inside the allowed folders that exists; it becomes a protected input."""
        target = self._resolve(path)
        if not target.is_file():
            raise SessionError(f'{target} does not exist.')
        if suffixes and target.suffix.casefold() not in suffixes:
            raise SessionError(f'{target.name} is not a {", ".join(sorted(suffixes))} file.')
        self.inputs.add(target)
        return target

    def protected(self):
        """Files no tool may write: everything this session or its window read from."""
        window = self.window
        paths = set(self.inputs)
        for path in (window.source_pdf_path, window.current_pdf_path, window.current_csv_path):
            if path:
                paths.add(Path(path).resolve())
        paths.update(Path(path).resolve() for path in getattr(window.organizer, '_sources', ()))
        return paths

    def writable(self, path, *, overwrite=False):
        """A file a tool may write: inside the allowed folders, never an input, and an
        existing file only when asked to and the session allows overwriting."""
        target = self._resolve(path)
        if target in self.protected():
            raise SessionError(f'{target.name} is an input of this session. Summit never writes over '
                               'its inputs: choose a new file name.')
        if target.is_dir():
            raise SessionError(f'{target} is a folder; give a file name.')
        if not target.parent.is_dir():
            raise SessionError(f'The folder {target.parent} does not exist.')
        if target.exists():
            if not overwrite:
                raise SessionError(f'{target} already exists. Choose a new name, or pass overwrite: true'
                                   + ('.' if self.allow_overwrite else
                                      ' (this session must also allow overwriting: --overwrite).'))
            if not self.allow_overwrite:
                answer = self.confirm(f'Summit: replace the existing file {target}?') if self.confirm else None
                if answer is None:
                    raise SessionError(f'{target} already exists and this session does not overwrite files '
                                       '(start it with --overwrite). Choose a new name.')
                if not answer:
                    raise SessionError(f'The person chose to keep {target.name}. Choose a new name.')
        return target

    def free_name(self, folder, name):
        """``folder/name``, or ``name (2)``, ``name (3)``… when that is taken."""
        folder = self._resolve(folder)
        if not folder.is_dir():
            raise SessionError(f'The folder {folder} does not exist.')
        stem, suffix = Path(name).stem, Path(name).suffix
        candidate, number = folder / name, 2
        while candidate.exists() or candidate in self.protected():
            candidate = folder / f'{stem} ({number}){suffix}'
            number += 1
        return candidate

    # -- waiting -------------------------------------------------------------------

    def wait_until(self, done, seconds, *, interruptible=True):
        """Run Qt's event loop until ``done()`` or ``seconds`` pass (None: no limit).
        Returns whether ``done()`` came true. Raises Cancelled when the ``on_wait``
        hook says the caller cancelled (unless ``interruptible`` is False)."""
        from PyQt6.QtCore import QCoreApplication, QEventLoop
        deadline = None if seconds is None else time.monotonic() + seconds
        while not done():
            if deadline is not None and time.monotonic() >= deadline:
                return False
            if self.on_wait is not None:
                self.on_wait(interruptible)
            self.poll_jobs()
            QCoreApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 50)
            time.sleep(0.01)
        return True

    def wait(self, done, *, timeout, what):
        """Run Qt's event loop until ``done()``; SessionError after ``timeout`` seconds."""
        if not self.wait_until(done, timeout):
            raise SessionError(f'{what} did not finish within {timeout:g} seconds.')

    def settle(self):
        """Let queued work (timers, posted events) run before reading the window."""
        from PyQt6.QtCore import QCoreApplication
        for _ in range(3):
            QCoreApplication.processEvents()

    def busy(self):
        """What the window is doing in the background, or '' when it is idle."""
        window = self.window
        job = next((job for job in self.jobs.values() if job.state == 'running'), None)
        if job is not None:
            return (f'{job.what} is running ({job.id}, {job.seconds()} s so far): call wait_for_job, '
                    'or cancel_job to stop it.')
        if hasattr(window, '_extraction_controls'):
            return 'An extraction is running.'
        if any(worker.isRunning() for worker in getattr(window, '_workers', ())):
            return 'A background task is running.'
        if window.guided_review.worker is not None:
            return 'A source check re-read is running.'
        return ''

    # -- jobs ----------------------------------------------------------------------

    def start_job(self, tool, what, *, done, finish, cancel, timeout):
        """Track work ``tool`` started; see ``Job``. Prompts it raises are answered
        from this session until it stops, even between calls."""
        self._job_count += 1
        job = Job(self._job_count, tool, what, done=done, finish=finish, cancel=cancel, timeout=timeout)
        for old in [old for old in self.jobs.values() if old.state != 'running'][:-20]:
            del self.jobs[old.id]
        self.jobs[job.id] = job
        prompter.hold(self.automation)
        return job

    def job(self, job_id):
        self.poll_jobs()
        if job_id not in self.jobs:
            raise SessionError(f'There is no job {job_id!r}'
                               + (f'; jobs: {", ".join(self.jobs)}.' if self.jobs else '.'))
        return self.jobs[job_id]

    def running_job(self):
        self.poll_jobs()
        return next((job for job in self.jobs.values() if job.state == 'running'), None)

    def poll_jobs(self):
        """Settle jobs whose work stopped; stop those past their time limit."""
        for job in list(self.jobs.values()):
            if job.state != 'running':
                continue
            if job._done():
                self._settle_job(job)
            elif job.stopping is None and time.monotonic() - job.started > job.timeout:
                job.stopping = f'{job.what} did not finish within {job.timeout:g} seconds, so it was stopped.'
                job._cancel()

    def _settle_job(self, job):
        job.state = 'settling'  # finish() may run the event loop, which polls jobs again
        try:
            with self.automated():
                result, state = dict(job._finish()), 'done'
        except SessionError as error:
            result, state = {'error': str(error)}, 'failed'
        except Exception as error:  # a fault in Summit: report it rather than end the session
            result, state = {'error': f'Summit failed: {type(error).__name__}: {error}'}, 'failed'
        if job.stopping is not None:
            result, state = {'error': job.stopping}, 'cancelled'
        job.result, job.state = result, state
        prompter.release(self.automation)
        self.log({'tool': job.tool, 'job': job.id, 'ok': state == 'done',
                  'summary': result.get('summary') or result.get('error', ''), 'seconds': job.seconds()})

    def run_job(self, job, wait=None, *, owner=True):
        """Wait for ``job`` for up to ``wait`` seconds (default and limit: ``call_seconds``).
        Returns its result once it has stopped, or a note naming the job while it runs.
        If the caller cancels, the work stops when this call started it (``owner``)."""
        limit = self.call_seconds
        seconds = limit if wait is None else (wait if limit is None else min(wait, limit))
        try:
            self.wait_until(lambda: job.state != 'running' or job._done(), seconds)
        except Cancelled:
            if owner:
                self.cancel_job(job, f'{job.what} was stopped: the call was cancelled.')
            raise
        self.poll_jobs()
        return self.job_outcome(job)

    def job_outcome(self, job):
        if job.state in ('running', 'settling'):
            return {'summary': f'{job.what} is still running ({job.id}, {job.seconds()} s so far). Call '
                               f'wait_for_job with job "{job.id}" to wait for it, or cancel_job to stop it.',
                    'job': job.describe()}
        if job.state == 'done':
            return dict(job.result, job=job.describe())
        raise SessionError(f'{job.id}: {job.result["error"]}')

    def cancel_job(self, job, reason):
        """Ask ``job`` to stop and wait up to a minute for it to stop."""
        if job.state != 'running':
            return
        job.stopping = reason
        job._cancel()
        self.wait_until(lambda: job.state != 'running' or job._done(), 60, interruptible=False)
        self.poll_jobs()

    # -- changes -------------------------------------------------------------------

    @contextmanager
    def change(self):
        """Everything inside becomes one undo step; on an error the document is put back.

        Yields a dict whose ``changed`` is set afterwards (False when nothing changed,
        in which case no undo step is added)."""
        window = self.window
        window.table.finish_editing()
        before = window.document_snapshot()
        undo, redo = list(window.undo_stack), list(window.redo_stack)
        dirty = window.unsaved_changes
        outcome = {'changed': False}
        try:
            yield outcome
        except BaseException:
            window.install_document_snapshot(before)
            window.undo_stack, window.redo_stack = undo, redo
            window.unsaved_changes = dirty
            raise
        after = window.document_snapshot()
        if after == before:
            window.undo_stack, window.redo_stack = undo, redo
            window.unsaved_changes = dirty
            return
        window.undo_stack = (undo + [before])[-100:]
        window.redo_stack = []
        window.unsaved_changes = True
        outcome['changed'] = True

    def ensure_bundle(self):
        """Give a plain table (an imported CSV) a document bundle, as making a packing
        list does, so cells written by automation can carry ✓ marks."""
        window = self.window
        if window.extraction_bundle is not None:
            return window.extraction_bundle
        if not window.rows:
            raise SessionError('No table is open. Open a document first (open_document).')
        stacks = (list(window.undo_stack), list(window.redo_stack))
        bundle = {'version': 1, 'kind': 'generic', 'summary': 'Imported table.', 'primary_sheet': 'Data',
                  'sheets': {'Data': [row[:] for row in window.rows]}, 'sources': {}, 'warnings': []}
        window._set_extraction(bundle, active='Data')
        window.undo_stack, window.redo_stack = stacks
        return bundle

    def show_sheet(self, name):
        """Show sheet ``name`` in Edit (as a person picks it), keeping undo history."""
        window = self.window
        bundle = window.extraction_bundle
        if bundle is None:
            if name not in ('Data', None):
                raise SessionError(f'There is no table {name!r}; this document has one table, Data.')
            return
        if name not in bundle['sheets']:
            raise SessionError(f'There is no table {name!r}. Tables: ' + ', '.join(bundle['sheets']) + '.')
        if name != window.active_sheet:
            stacks = (list(window.undo_stack), list(window.redo_stack))
            index = window.sheet_selector.findData(name)
            if index >= 0:
                window.sheet_selector.setCurrentIndex(index)
            if window.active_sheet != name:
                window._switch_sheet(name)
            window.undo_stack, window.redo_stack = stacks

    def mark_written(self, sheet, cells, *, tool, reason, previous, evidence=None):
        """✓-mark the body cells ``cells`` [(row, column)] of ``sheet`` that a tool wrote
        and record who wrote each one, why, and the value it replaced."""
        window = self.window
        bundle = window.extraction_bundle
        rows = bundle['sheets'][sheet]
        body, width = max(0, len(rows) - 1), len(rows[0]) if rows else 0

        def grid(key, default):
            store = bundle.setdefault(key, {}).setdefault(sheet, [])
            del store[body:]
            store.extend([] for _ in range(body - len(store)))
            for line in store:
                del line[width:]
                line.extend(default for _ in range(width - len(line)))
            return store

        marks, provenance = grid('sheet_rechecks', False), grid('sheet_provenance', None)
        stamp = _now()
        for row, column in cells:
            marks[row][column] = True
            record = dict(self.actor, tool=tool, at=stamp, previous=previous.get((row, column), ''))
            if reason:
                record['reason'] = reason
            if evidence:
                record['evidence'] = evidence
            provenance[row][column] = record
        if sheet == window.active_sheet:
            window._reload_active_sheet()

    def log(self, entry):
        """Add a tool call to the document's log (saved with the project)."""
        self.window.ai_log.append(dict(entry, at=_now()))
        del self.window.ai_log[:-1000]

    def call(self, name, arguments=None):
        """Run one tool (see automation_tools.call)."""
        import automation_tools
        return automation_tools.call(self, name, arguments)

    def close(self):
        """Release the session (a GuiSession leaves its window to the person)."""


class GuiSession(Session):
    """Tools acting on a window a person is using (the Assistant panel).

    Prompts are answered from the session only while a tool call runs, so the person's
    own clicks still open normal dialogs. The folders follow the open document: the
    assistant may read the folder the document came from, and writes into its output
    folder (``Summit output`` beside the document unless told otherwise). Tool calls
    run on the GUI thread; the panel marshals them there (``Agent(in_window=…)``).
    """

    def __init__(self, window, *, output_folder=None, extra_roots=(), actor=None, read_only=False,
                 allow_overwrite=False):
        super().__init__(window, roots=(), actor=actor or {'by': 'assistant'}, read_only=read_only,
                         allow_overwrite=allow_overwrite)
        self.extra_roots = [Path(root).expanduser().resolve() for root in extra_roots]
        self.output_folder = None
        self.set_output_folder(output_folder)

    # -- folders -------------------------------------------------------------------

    def document_folder(self):
        """Where the open document came from, or None."""
        window = self.window
        for path in (window.current_savefile, window.source_pdf_path, window.current_pdf_path,
                     window.current_csv_path):
            if path:
                parent = Path(path).expanduser().resolve().parent
                if parent.is_dir():
                    return parent
        return None

    def default_output_folder(self):
        """``Summit output`` beside the open document, or beside the user's documents."""
        home = self.document_folder() or Path.home() / 'Documents'
        return (home if home.is_dir() else Path.home()) / 'Summit output'

    def set_output_folder(self, folder=None):
        """Where the assistant writes. Created when a file tool first needs it."""
        self.output_folder = (Path(folder).expanduser().resolve() if folder
                              else self.default_output_folder())
        self.refresh_roots()
        return self.output_folder

    def refresh_roots(self):
        """Recompute the folders open to the assistant; call it when a document opens."""
        roots, seen = [], set()
        for root in [self.output_folder, self.document_folder(), *self.extra_roots]:
            if root is not None and root not in seen:
                seen.add(root)
                roots.append(root)
        self.roots = roots
        return roots

    def prepare_output(self):
        """Make the output folder, so a write tool has somewhere to put its file."""
        if self.output_folder is not None:
            self.output_folder.mkdir(parents=True, exist_ok=True)
            self.refresh_roots()
        return self.output_folder

    def readable(self, path, suffixes=None):
        """As ``Session.readable``; a person may also point the assistant at another file,
        so the folder a document is opened from joins the session's folders."""
        try:
            return super().readable(path, suffixes)
        except SessionError:
            self.refresh_roots()
            return super().readable(path, suffixes)

    def close(self):
        """The window belongs to the person: stop nothing, close nothing."""
        for job in list(self.jobs.values()):
            if job.state == 'running':
                self.cancel_job(job, 'The assistant session ended.')


class HeadlessSession(Session):
    """A session with its own window: offscreen unless ``visible``, and a private copy of
    the user's settings (``user_settings=False`` starts from Summit's defaults).

    ``prompts='always'`` answers every prompt from the session; ``'calls'`` (for a
    visible window a person may take over) only during tool calls and their jobs."""

    def __init__(self, *, roots=(), answers=None, allow_overwrite=False, visible=False,
                 user_settings=True, actor=None, read_only=False, prompts='always'):
        ensure_application(visible)
        self._folder = tempfile.TemporaryDirectory(prefix='summit-session-')
        settings = private_settings(Path(self._folder.name) / 'settings.ini', seed=user_settings)
        automation = prompter.Automation({**DEFAULT_ANSWERS, **(answers or {})})
        # Prompts are automated for the session's whole life, including ones a timer raises.
        self._always = prompts == 'always'
        if self._always:
            prompter.hold(automation)
        try:
            from gui import MainWindow
            window = MainWindow(settings=settings)
            if visible:
                window.show()
        except BaseException:
            if self._always:
                prompter.release(automation)
            self._folder.cleanup()
            raise
        super().__init__(window, roots=roots, automation=automation, allow_overwrite=allow_overwrite,
                         actor=actor, read_only=read_only)
        self.settle()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        """Stop background work, discard what was not saved, and close the window."""
        window, self.window = self.window, None
        if window is None:
            return
        from PyQt6.QtCore import QCoreApplication, QEvent
        prompter.hold(self.automation)  # closing never asks, in either prompt mode
        try:
            for worker in list(getattr(window, '_workers', ())) + [window.guided_review.worker]:
                if worker is not None and worker.isRunning():
                    getattr(worker, 'cancel', worker.requestInterruption)()
            deadline = time.monotonic() + 30
            while any(worker.isRunning() for worker in getattr(window, '_workers', ())):
                if time.monotonic() > deadline:
                    break
                QCoreApplication.processEvents()
                time.sleep(0.02)
            window.unsaved_changes = False  # nothing unsaved is kept: tools save explicitly
            self.automation.answers.update(save_before_replacing='discard', discard_page_edits='discard')
            window.close()
            window.organizer.close()  # releases its staged copies now, not at exit
            window.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
            QCoreApplication.processEvents()
        finally:
            prompter.release(self.automation, every=True)
            self._folder.cleanup()
