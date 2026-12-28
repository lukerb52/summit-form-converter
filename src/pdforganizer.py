"""Stage PDF page edits without ever modifying an input file."""
from contextlib import ExitStack
from dataclasses import dataclass, replace
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from PyQt6.QtCore import QPointF, QRectF, QSize, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import (QAction, QColor, QIcon, QPainter, QPainterPath,
                         QPen, QPixmap)
from PyQt6.QtPdf import QPdfDocument
from PyQt6.QtPdfWidgets import QPdfView
from PyQt6.QtWidgets import (QAbstractItemView, QFileDialog, QHBoxLayout, QLabel,
                             QListWidget, QListWidgetItem, QMessageBox, QSizePolicy,
                             QToolBar, QVBoxLayout, QWidget)

from pdfsourceview import ZoomPdfView
import prompter


def _page_icon(key, color):
    """Render the page-action icons without depending on a desktop icon theme.

    Mirrors ``datastudio._tool_icon``: same 18px grid, same 1.5px round-capped
    stroke, so the organizer bar and the spreadsheet bar look like one app.
    """
    icon = QIcon()
    for scale in (1, 2):
        pixmap = QPixmap(18 * scale, 18 * scale)
        pixmap.setDevicePixelRatio(scale)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(color), 1.5, cap=Qt.PenCapStyle.RoundCap,
                            join=Qt.PenJoinStyle.RoundJoin))

        def sheet(x, y, w=9, h=12):
            painter.drawRoundedRect(QRectF(x, y, w, h), 1, 1)

        def line(x1, y1, x2, y2):
            # QPainter.drawLine has no float overload; the glyphs need subpixels.
            painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))

        def chevron(x, y, dy):
            line(x, y, x - 3, y + dy)
            line(x, y, x + 3, y + dy)

        if key in ('append', 'insert'):
            sheet(2, 3)
            # The plus sits where the pages land: below for append, above for insert.
            cy = 14 if key == 'append' else 4
            line(13, cy - 3, 13, cy + 3)
            line(10, cy, 16, cy)
        elif key == 'duplicate':
            sheet(2, 2, 9, 11)
            sheet(7, 5, 9, 11)
        elif key == 'remove':
            line(3, 5, 15, 5)                       # trash lid
            line(7, 5, 7, 3)
            line(11, 5, 11, 3)
            line(7, 3, 11, 3)
            path = QPainterPath()                   # tapered body
            path.moveTo(5, 5)
            path.lineTo(6, 16)
            path.lineTo(12, 16)
            path.lineTo(13, 5)
            painter.drawPath(path)
        elif key in ('up', 'down'):
            if key == 'down':
                painter.translate(0, 18)
                painter.scale(1, -1)
            line(4, 2, 14, 2)                       # the edge it moves toward
            line(9, 16, 9, 6)
            chevron(9, 6, 4)
        elif key == 'reverse':
            line(5, 15, 5, 5)                       # up the left
            chevron(5, 5, 4)
            line(13, 3, 13, 13)                     # down the right
            chevron(13, 13, -4)
        elif key == 'interleave':
            for y, left in ((3, True), (7, False), (11, True), (15, False)):
                x = 2 if left else 9
                line(x, y, x + 7, y)
        elif key in ('rotate_left', 'rotate_right', 'flip'):
            if key == 'rotate_left':
                painter.translate(18, 0)            # mirror the clockwise glyph
                painter.scale(-1, 1)
            path = QPainterPath()
            path.arcMoveTo(QRectF(4, 4, 11, 11), 90)
            path.arcTo(QRectF(4, 4, 11, 11), 90, -250 if key != 'flip' else -180)
            painter.drawPath(path)
            line(9.5, 4, 6.5, 1.8)                  # head at the top of the arc
            line(9.5, 4, 6.5, 6.2)
            if key == 'flip':                       # a half turn, both ways
                line(9.5, 15, 12.5, 12.8)
                line(9.5, 15, 12.5, 17.2)
        elif key == 'blank':
            painter.setPen(QPen(QColor(color), 1.5, Qt.PenStyle.DotLine,
                                cap=Qt.PenCapStyle.RoundCap))
            sheet(4, 2, 10, 13)                     # an empty, dotted page
            painter.setPen(QPen(QColor(color), 1.5, cap=Qt.PenCapStyle.RoundCap))
            line(5, 16, 13, 8)                      # struck out
        elif key in ('zoom_in', 'zoom_out', 'fit'):
            if key == 'fit':
                sheet(5, 2, 8, 14)                  # a page, pinched to the width
                line(4, 9, 1.5, 9)                  # arrows pushing to both edges
                line(1.5, 9, 3.5, 7)
                line(1.5, 9, 3.5, 11)
                line(14, 9, 16.5, 9)
                line(16.5, 9, 14.5, 7)
                line(16.5, 9, 14.5, 11)
            else:
                painter.drawEllipse(QRectF(2, 2, 10, 10))
                line(11, 11, 16, 16)
                line(4.5, 7, 9.5, 7)
                if key == 'zoom_in':
                    line(7, 4.5, 7, 9.5)
        elif key == 'undo':
            path = QPainterPath()
            path.moveTo(3, 7)
            path.lineTo(10, 7)
            path.cubicTo(17, 7, 17, 15, 10, 15)
            painter.drawPath(path)
            line(3, 7, 7, 3)
            line(3, 7, 7, 11)
        elif key == 'save':
            painter.drawRoundedRect(QRectF(2, 2, 14, 14), 1, 1)
            painter.drawRect(QRectF(6, 2, 6, 4))    # shutter
            painter.drawRect(QRectF(5, 10, 8, 6))   # label
        else:                                       # continue
            line(2, 9, 12, 9)
            line(12, 9, 8, 5)
            line(12, 9, 8, 13)
            line(15, 3, 15, 15)                     # the step it lands on
        painter.end()
        icon.addPixmap(pixmap)
    return icon


def _pdf():
    try:
        import pymupdf
    except ModuleNotFoundError:
        import fitz as pymupdf
    return pymupdf


@dataclass(frozen=True, eq=False)
class _Source:
    path: Path
    data: bytes

    def open(self):
        return _pdf().open(stream=self.data, filetype='pdf')


@dataclass(frozen=True)
class _Page:
    source: _Source
    index: int
    turn: int = 0


def _load(path):
    path = Path(path).resolve(strict=True)
    source = _Source(path, path.read_bytes())
    with source.open() as doc:
        if not doc.is_pdf or doc.needs_pass or not len(doc):
            raise ValueError(f'Expected a non-empty, unlocked PDF: {path.name}')
        return tuple(_Page(source, i) for i in range(len(doc)))


def _is_blank(entry, ink=0.004, light=230):
    """True when a page carries almost no ink.

    Duplex scanners emit the blank back of every single-sided sheet, so a scan
    is routinely half empty pages. Judge a coarse greyscale raster rather than
    the text layer: a blank scan is never empty, it is speckle and paper grain.
    """
    pdf = _pdf()
    with entry.source.open() as doc:
        pix = doc[entry.index].get_pixmap(dpi=36, colorspace=pdf.csGRAY, alpha=False)
    data = pix.samples
    if not data:
        return False
    pale = sum(data.count(value) for value in range(light, 256))
    return (len(data) - pale) / len(data) <= ink


def _write_plan(plan, path):
    """Write the staged plan to ``path``, applying each page's pending turn."""
    with ExitStack() as stack:
        output = stack.enter_context(_pdf().open())
        docs = {}
        for page in plan:
            if page.source not in docs:
                docs[page.source] = stack.enter_context(page.source.open())
            src = docs[page.source]
            output.insert_pdf(src, from_page=page.index, to_page=page.index)
            if page.turn:
                added = output[-1]
                added.set_rotation((added.rotation + page.turn) % 360)
        output.save(str(path), garbage=3, deflate=True)


def _publish(plan, target):
    # link() publishes the completed file atomically and cannot replace even a
    # dangling symlink or a destination created while we were writing.
    if os.path.lexists(target) or target.resolve() in {p.source.path for p in plan}:
        raise ValueError('Choose a new filename; existing files cannot be overwritten.')
    with TemporaryDirectory(dir=target.parent) as tmp:
        staged = Path(tmp) / 'organized.pdf'
        # The preview renders this same function's output, so what the step
        # shows and what it saves cannot drift apart.
        _write_plan(plan, staged)
        os.link(staged, target)


class PageOrganizer(QWidget):
    ready = pyqtSignal(str)
    changed = pyqtSignal()
    # "Next: Scan options" — the window shows step 3; nothing is extracted yet.
    proceed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._plan = self._saved = ()
        self._saved_path = None
        self._sources = set()
        self._history = []
        layout = QVBoxLayout(self)
        body = QHBoxLayout()
        layout.addLayout(body)
        self.pages = QListWidget()
        # Scans are edited in runs, not one page at a time: every page action
        # below applies to the whole selection.
        self.pages.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.pages.setAccessibleName('Pages in the organized PDF')
        self.pages.setMaximumWidth(280)
        body.addWidget(self.pages)

        # The preview is the staged plan itself, rendered by the same writer
        # that saves it, so rotations and splices are shown as they will land.
        self.document = QPdfDocument(self)
        self.view = ZoomPdfView(self)
        self.view.setDocument(self.document)
        self.view.setPageMode(QPdfView.PageMode.MultiPage)
        self.view.setZoomMode(QPdfView.ZoomMode.FitInView)
        self.view.setAccessibleName('Preview of the organized PDF')
        self.view.setToolTip('The PDF as it will be saved. Ctrl+scroll to zoom, '
                             'scroll to move through the pages.')
        self.view.zoomChanged.connect(lambda _factor: self._update_status())
        body.addWidget(self.view, 1)
        self._stage = TemporaryDirectory(ignore_cleanup_errors=True)
        self._stage_seq = 0
        self._staged_plan = None
        self._handoff = None
        self._handoff_seq = 0
        # Rebuilding the staged PDF on every click would stall a long scan, so
        # coalesce bursts of page edits into one rebuild.
        self._restage_timer = QTimer(self)
        self._restage_timer.setSingleShot(True)
        self._restage_timer.setInterval(90)
        self._restage_timer.timeout.connect(self._restage)
        self.pages.currentRowChanged.connect(self._show_page)

        self.toolbar = self._build_toolbar()
        # Above the content, like the Edit step's spreadsheet bar.
        layout.insertWidget(0, self.toolbar)

    # (key, label, tooltip, shortcut, callback) per group; groups get separators.
    def _tool_groups(self):
        return (
            (('append', 'Append PDFs…', 'Add every page of other PDFs after the selection.',
              '', lambda: self._add(False)),
             ('insert', 'Insert PDFs before…', 'Add every page of other PDFs above the selection.',
              '', lambda: self._add(True))),
            (('duplicate', 'Duplicate pages', 'Copy the selected pages in place.',
              'Ctrl+Shift+D', self._duplicate),
             ('remove', 'Remove pages', 'Drop the selected pages from the plan.',
              'Delete', self._remove),
             ('blank', 'Drop blank pages…',
              'Find and remove the empty backs of single-sided sheets.',
              '', self._drop_blank)),
            (('up', 'Move up', 'Move the selected pages one position earlier.',
              'Alt+Up', lambda: self._move(-1)),
             ('down', 'Move down', 'Move the selected pages one position later.',
              'Alt+Down', lambda: self._move(1)),
             ('reverse', 'Reverse order', 'Reverse the selected pages, or the whole document.',
              '', self._reverse),
             ('interleave', 'Interleave halves',
              'Zip the first half with the second half, for a duplex scan fed as fronts '
              'then backs. Reverse the back half first if the scanner returned it '
              'upside down.', '', self._interleave)),
            (('rotate_left', 'Rotate left', 'Turn the selected pages 90° anticlockwise.',
              'Ctrl+Left', lambda: self._rotate(-90)),
             ('rotate_right', 'Rotate right', 'Turn the selected pages 90° clockwise.',
              'Ctrl+Right', lambda: self._rotate(90)),
             ('flip', 'Flip 180°', 'Turn the selected pages upside down.',
              'Ctrl+Down', lambda: self._rotate(180))),
            (('undo', 'Undo', 'Step back through the page edits.', 'Ctrl+Z', self._undo),),
            (('fit', 'Fit width', 'Fit the preview to the pane width.',
              'Ctrl+0', self.view.fit_width),
             ('zoom_out', 'Zoom out', 'Zoom the preview out.',
              'Ctrl+-', self.view.zoom_out),
             ('zoom_in', 'Zoom in', 'Zoom the preview in.',
              'Ctrl++', self.view.zoom_in)),
        )

    def _build_toolbar(self):
        bar = QToolBar('Page tools', self)
        bar.setObjectName('organizerToolbar')
        bar.setAccessibleName('Page tools')
        bar.setMovable(False)
        bar.setFloatable(False)
        bar.setIconSize(QSize(18, 18))
        bar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        bar.setStyleSheet('''
            QToolBar { spacing: 3px; padding: 3px; border: 0; }
            QToolButton { padding: 5px; border: 1px solid transparent; border-radius: 5px; }
            QToolButton:hover { border-color: #64748b; }
            QToolButton:focus { border-color: #0284c7; }
            QToolButton:pressed { background: rgba(100, 116, 139, 90); }
            QToolButton:disabled { color: #64748b; }
        ''')
        self.actions_by_key = {}

        def add(key, label, tip, shortcut, callback):
            action = QAction(label, self)
            action.setToolTip(f'{label} ({shortcut})' if shortcut else tip)
            action.setStatusTip(tip)
            if shortcut:
                action.setShortcut(shortcut)
                # Scope the keys to this page; the spreadsheet owns Ctrl+Z etc.
                # in its own step and must not fight us for them.
                action.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            action.triggered.connect(lambda _checked=False, run=callback: run())
            self.actions_by_key[key] = action
            bar.addAction(action)
            button = bar.widgetForAction(action)
            button.setAccessibleName(label)
            button.setAccessibleDescription(tip)
            button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            return action

        for index, group in enumerate(self._tool_groups()):
            if index:
                bar.addSeparator()
            for spec in group:
                add(*spec)

        spacer = QWidget(bar)
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        bar.addWidget(spacer)
        self.status = QLabel('No pages staged', bar)
        self.status.setObjectName('muted')
        self.status.setAccessibleName('Preview position and zoom')
        bar.addWidget(self.status)
        bar.addSeparator()
        # The two commit actions are not page edits, so they are labelled and
        # pushed to the trailing edge rather than hidden behind a glyph.
        for key, label, tip, shortcut, callback in (
                ('save', 'Save new copy…',
                 'Write the plan to a new PDF; inputs are never modified.',
                 # Deliberately unbound: Ctrl+S is "Save project" app-wide, and
                 # a focus-scoped override here would quietly write a PDF instead.
                 '', self._save),
                ('continue', 'Next: Scan options',
                 'Choose the content pack and text recognition, then extract. '
                 'Saving a PDF copy is optional.', '', self.proceed.emit)):
            action = add(key, label, tip, shortcut, callback)
            bar.widgetForAction(action).setToolButtonStyle(
                Qt.ToolButtonStyle.ToolButtonTextBesideIcon)

        self.addActions(list(self.actions_by_key.values()))
        self.refresh_icons(True)
        self._sync_actions()
        self._update_status()
        self.pages.itemSelectionChanged.connect(self._sync_actions)
        return bar

    def refresh_icons(self, dark):
        """Re-tint for the active theme, as the spreadsheet toolbar does."""
        color = '#e5e7eb' if dark else '#334155'
        for key, action in self.actions_by_key.items():
            action.setIcon(_page_icon(key, color))

    def _sync_actions(self):
        """Grey out what cannot apply, so the bar states the plan's limits."""
        if not hasattr(self, 'actions_by_key'):
            return
        rows, pages = self._rows(), len(self._plan)
        enabled = {
            'duplicate': bool(rows),
            'remove': bool(rows) and len(rows) < pages,
            'blank': pages > 1,
            'up': bool(rows) and rows[0] > 0,
            'down': bool(rows) and rows[-1] < pages - 1,
            'reverse': pages > 1,
            'interleave': pages > 1 and not pages % 2,
            'undo': bool(self._history),
            'save': bool(self._plan),
            'continue': bool(self._plan),
            'fit': bool(self._plan),
            'zoom_in': bool(self._plan),
            'zoom_out': bool(self._plan),
        }
        for key, action in self.actions_by_key.items():
            view_action = key in ('zoom_in', 'zoom_out', 'fit')
            action.setEnabled(enabled.get(key, True) and
                              (view_action or not getattr(self, 'extraction_locked', False)))

    def start(self, path):
        """Replace the draft only after validation and discard confirmation."""
        if not path:
            return False
        try:
            plan = _load(path)
        except Exception as exc:
            self._warn(exc)
            return False
        if not self.confirm_discard():
            return False
        self._plan = self._saved = plan
        self._saved_path = plan[0].source.path
        self._sources = {self._saved_path}
        self._history.clear()
        self._refresh(0)
        return True

    def clear(self):
        """Drop the staged PDF (the caller has already confirmed any discard)."""
        self._plan = self._saved = ()
        self._saved_path = None
        self._sources = set()
        self._history.clear()
        self._refresh(-1)

    def closeEvent(self, event):
        # Release the staged file before its directory goes away: Windows cannot
        # delete a file QPdfDocument still holds open.
        self._restage_timer.stop()
        self.document.close()
        try:
            self._stage.cleanup()
        except OSError:
            pass
        super().closeEvent(event)

    def confirm_discard(self):
        if self._plan == self._saved:
            return True
        choice = QMessageBox.StandardButton
        return prompter.question(self, 'Unsaved page edits', 'Discard unsaved page edits?',
                                 choice.Discard | choice.Cancel, choice.Cancel,
                                 key='discard_page_edits') == choice.Discard

    def _warn(self, exc):
        prompter.warning(self, 'PDF organizer', str(exc))

    def _refresh(self, rows):
        rows = [rows] if isinstance(rows, int) else sorted(rows)
        rows = [r for r in rows if 0 <= r < len(self._plan)]
        self.pages.blockSignals(True)
        self.pages.clear()
        # Repeating one file name on every row only crowds out the page number;
        # name the source when, and only when, the plan mixes several PDFs.
        spliced = len({page.source.path for page in self._plan}) > 1
        for position, page in enumerate(self._plan, 1):
            # Turns are stored mod 360, but one press of "Rotate left" reads as
            # -90, not +270; show whichever way round is shorter.
            shown = page.turn if page.turn <= 180 else page.turn - 360
            turn = f'  ({shown:+}°)' if page.turn else ''
            label = f'{position}. Page {page.index + 1}'
            if spliced:
                label += f' · {page.source.path.name}'
            item = QListWidgetItem(label + turn)
            detail = f'{page.source.path.name} — page {page.index + 1}{turn}'
            item.setToolTip(detail)
            item.setData(Qt.ItemDataRole.AccessibleTextRole, f'Position {position}: {detail}')
            self.pages.addItem(item)
        self.pages.setCurrentRow(rows[0] if rows else -1)
        # In ExtendedSelection mode setCurrentRow moves the cursor without
        # selecting, so state every row of the new selection outright.
        self.pages.clearSelection()
        for row in rows:
            self.pages.item(row).setSelected(True)
        self.pages.blockSignals(False)
        # Selecting pages must not rewrite the document; only a changed plan
        # needs restaging, and the page jump is immediate either way.
        if self._plan != self._staged_plan:
            self._restage_timer.start()
        self._show_page(rows[0] if rows else -1)
        self._sync_actions()
        self.changed.emit()

    def select(self, *rows):
        """Replace the page selection, as a click or ctrl-click would."""
        self._refresh(list(rows))

    def staged_path(self):
        """The file this step is working from, or '' when nothing is staged."""
        return str(self._saved_path) if self._plan else ''

    def page_plan(self):
        """The pages extraction will read, in order: [{'position', 'file', 'page', 'turn'}]
        with 1-based positions and source page numbers, and clockwise turns in degrees."""
        return [{'position': position, 'file': page.source.path.name, 'page': page.index + 1,
                 'turn': page.turn} for position, page in enumerate(self._plan, 1)]

    def plan(self):
        """The staged pages, in order (read-only entries with ``source``, ``index`` and
        ``turn``); ``page_images`` renders them as extraction will read them."""
        return self._plan

    def has_unsaved_edits(self):
        return self._plan != self._saved

    def arrange(self, pages):
        """Replace the plan with ``pages``, a list of (position, turn): each position is a
        1-based place in the current plan (repeat one to duplicate that page, leave it
        out to drop it) and turn a clockwise rotation in degrees, a multiple of 90, added
        to that page's own. One undo step, like every page edit; no file is written."""
        if not self._plan:
            raise ValueError('No PDF is staged: open a PDF first.')
        if getattr(self, 'extraction_locked', False):
            raise ValueError('Pages cannot change while extraction runs.')
        plan = []
        for position, turn in pages:
            if not 1 <= int(position) <= len(self._plan):
                raise ValueError(f'Page position {position} is not in the plan (1-{len(self._plan)}).')
            if int(turn) % 90:
                raise ValueError(f'Turn {turn} is not a multiple of 90 degrees.')
            page = self._plan[int(position) - 1]
            plan.append(replace(page, turn=(page.turn + int(turn)) % 360))
        if not plan:
            raise ValueError('Keep at least one page.')
        self._change(plan, 0)

    def staged_summary(self):
        """One line describing the plan, for the workspace header."""
        pages = len(self._plan)
        if not pages:
            return ''
        text = f"{pages} page{'s' if pages != 1 else ''} staged"
        sources = {page.source.path for page in self._plan}
        if len(sources) > 1:
            text += f' from {len(sources)} PDFs'
        if self._plan != self._saved:
            text += ' · unsaved page edits'
        return text

    def continue_to_extraction(self):
        """Publish the staged plan (a working copy if unsaved) for extraction."""
        self._continue()

    def _rows(self):
        """The selected rows, falling back to the cursor row."""
        rows = sorted({index.row() for index in self.pages.selectedIndexes()})
        if rows:
            return rows
        row = self.pages.currentRow()
        return [row] if 0 <= row < len(self._plan) else []

    def _restage(self):
        """Rebuild the previewed PDF from the plan and keep the shown page."""
        self._restage_timer.stop()
        if not self._plan:
            self.document.close()
            self._staged_plan = self._plan
            self._update_status()
            return
        row = max(0, self.pages.currentRow())
        stage = Path(self._stage.name)
        stage.mkdir(parents=True, exist_ok=True)
        self._stage_seq += 1
        target = stage / f'stage-{self._stage_seq}.pdf'
        try:
            _write_plan(self._plan, target)
        except Exception as exc:
            target.unlink(missing_ok=True)
            self._warn(exc)
            return
        # QPdfDocument holds the file open, so load the new one and only then
        # drop its predecessor.
        self.document.close()
        self.document.load(str(target))
        self._staged_plan = self._plan
        for stale in stage.glob('stage-*.pdf'):
            if stale != target:
                stale.unlink(missing_ok=True)
        self._show_page(row)

    def _show_page(self, row):
        """Scroll the preview to a row; plan rows and staged pages are 1:1."""
        if 0 <= row < self.document.pageCount():
            self.view.pageNavigator().jump(row, QPointF(0, 0), self.view.zoomFactor())
        self._update_status()

    def _update_status(self):
        if not hasattr(self, 'status'):
            return
        pages = self.document.pageCount()
        if not pages:
            self.status.setText('No pages staged')
            return
        row = max(0, self.pages.currentRow())
        if self.view.zoomMode() == QPdfView.ZoomMode.Custom:
            scale = f'{self.view.zoomFactor() * 100:.0f}%'
        else:
            scale = 'fit'
        self.status.setText(f'Page {row + 1} of {pages} · {scale}')

    def _change(self, plan, rows):
        self._history.append((self._plan, self._rows()))
        self._plan = tuple(plan)
        self._refresh(rows)

    def _add(self, insert):
        if not self._plan:
            return
        paths, _ = prompter.open_file_names(self, 'Add PDFs', '', 'PDF files (*.pdf)', key='add_pdf')
        self.add_pdfs(paths, insert)

    def add_pdfs(self, paths, insert=False):
        """Splice every page of ``paths`` into the plan; start one if empty.

        Returns True when pages were added. Inserting goes above the selection,
        appending goes to the end; either way the additions are selected.
        """
        if not paths:
            return False
        try:
            additions = tuple(page for path in paths for page in _load(path))
        except Exception as exc:
            self._warn(exc)
            return False
        if not self._plan:
            # Nothing staged yet: the first file is the document's home, and
            # the rest are unsaved additions to it.
            if not self.start(paths[0]):
                return False
            return self.add_pdfs(paths[1:], insert) if len(paths) > 1 else True
        rows = self._rows()
        row = rows[0] if insert and rows else len(self._plan)
        self._sources.update(p.source.path for p in additions)
        self._change(self._plan[:row] + additions + self._plan[row:],
                     range(row, row + len(additions)))
        return True

    def _move(self, delta):
        """Shift the selected pages one slot, keeping their relative order."""
        rows = self._rows()
        if not rows or rows[0] + delta < 0 or rows[-1] + delta >= len(self._plan):
            return
        pages = list(self._plan)
        block = [pages[row] for row in rows]
        for row in reversed(rows):
            del pages[row]
        dest = rows[0] + delta
        dest -= sum(1 for row in rows if row < dest)
        pages[dest:dest] = block
        self._change(pages, range(dest, dest + len(block)))

    def _rotate(self, turn=90):
        rows = self._rows()
        if not rows:
            return
        pages = list(self._plan)
        for row in rows:
            pages[row] = replace(pages[row], turn=(pages[row].turn + turn) % 360)
        self._change(pages, rows)

    def _duplicate(self):
        rows = self._rows()
        if not rows:
            return
        pages = list(self._plan)
        copies = [pages[row] for row in rows]
        at = rows[-1] + 1
        pages[at:at] = copies
        self._change(pages, range(at, at + len(copies)))

    def _reverse(self):
        """Reverse the selection, or the whole document when nothing is picked.

        Sheet feeders that deliver the stack face-down hand back every page in
        the wrong order; so does the back half of a two-pass duplex scan.
        """
        rows = self._rows()
        if len(rows) < 2:
            rows = list(range(len(self._plan)))
        if len(rows) < 2:
            return
        pages = list(self._plan)
        for row, page in zip(rows, [pages[r] for r in reversed(rows)]):
            pages[row] = page
        self._change(pages, rows)

    def _interleave(self):
        """Zip the first half with the second half (duplex fronts, then backs)."""
        if len(self._plan) < 2:
            return
        if len(self._plan) % 2:
            self._warn(ValueError('Interleaving needs an even number of pages: '
                                  f'this plan has {len(self._plan)}.'))
            return
        half = len(self._plan) // 2
        fronts, backs = self._plan[:half], self._plan[half:]
        self._change([page for pair in zip(fronts, backs) for page in pair], 0)

    def _remove(self):
        rows = self._rows()
        keep = [page for i, page in enumerate(self._plan) if i not in set(rows)]
        if rows and keep:
            self._change(keep, min(rows[0], len(keep) - 1))

    def _drop_blank(self):
        """Offer to remove every near-empty page, never silently."""
        if not self._plan:
            return
        try:
            blank = [i for i, page in enumerate(self._plan) if _is_blank(page)]
        except Exception as exc:
            self._warn(exc)
            return
        keep = [page for i, page in enumerate(self._plan) if i not in set(blank)]
        if not blank:
            prompter.information(self, 'PDF organizer', 'No blank pages found.')
            return
        if not keep:
            self._warn(ValueError('Every page looks blank; nothing was removed.'))
            return
        choice = QMessageBox.StandardButton
        pages = ', '.join(str(i + 1) for i in blank[:12]) + (', …' if len(blank) > 12 else '')
        if prompter.question(self, 'Drop blank pages',
                             f'Remove {len(blank)} blank page(s)?\n\nPages: {pages}',
                             choice.Yes | choice.Cancel, choice.Cancel, key='drop_blank_pages') == choice.Yes:
            self._change(keep, min(blank[0], len(keep) - 1))

    def _undo(self):
        if self._history:
            self._plan, rows = self._history.pop()
            self._refresh(rows)

    def _save(self):
        if not self._plan:
            return False
        suggested = self._saved_path.with_name(self._saved_path.stem + '-organized.pdf')
        name, _ = prompter.save_file_name(self, 'Save a new PDF', str(suggested), 'PDF files (*.pdf)',
                                          key='save_organized_pdf')
        if not name:
            return False
        try:
            target = Path(name).absolute()
            if not target.suffix:
                target = target.with_suffix('.pdf')
            if target.resolve() in self._sources:
                raise ValueError('Choose a new filename, not an input PDF.')
            _publish(self._plan, target)
        except Exception as exc:
            self._warn(exc)
            return False
        self._saved, self._saved_path = self._plan, target
        self._sync_actions()
        self.changed.emit()
        return True

    def _working_copy(self):
        """Write the plan somewhere extraction can read it, with no questions.

        Extraction needs a real file, but the user has not chosen a destination
        and must not be forced to pick one just to see their data. This copy
        lives for the session; saving a project embeds its bytes verbatim, and
        "Save new copy…" remains the way to keep it as a file of their own.
        """
        if self._handoff and self._handoff[0] == self._plan and Path(self._handoff[1]).is_file():
            return self._handoff[1]
        # A fresh folder per hand-off: replacing a file the Edit step may still
        # have open would pull the source out from under it.
        folder = Path(self._stage.name) / f'handoff-{self._handoff_seq}'
        self._handoff_seq += 1
        try:
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / f'{self._saved_path.stem}-organized.pdf'
            _write_plan(self._plan, target)
        except Exception as exc:
            self._warn(exc)
            return ''
        self._handoff = (self._plan, str(target))
        return str(target)

    def _continue(self):
        if not self._plan:
            return
        # Unsaved edits are published to a working copy rather than demanding a
        # filename; the plan stays "unsaved" so closing still offers to keep it.
        path = str(self._saved_path) if self._plan == self._saved else self._working_copy()
        if path:
            self.ready.emit(path)
