"""Source checks for Edit. All widget and model mutations stay on the GUI thread.

The panel is presented as a task queue: pick an issue, compare it with the
highlighted source PDF (right-hand pane), then either mark it OK or draw an
area and re-read it. Tools and advanced options are disclosed only when needed.
"""
from copy import deepcopy
from html import escape
from PyQt6.QtCore import QThread, pyqtSignal, Qt
from PyQt6.QtGui import QAction, QKeySequence
from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel, QListWidget, QApplication,
                            QPushButton, QComboBox, QLineEdit, QTextEdit, QMessageBox,
                            QFrame, QGroupBox, QToolButton, QButtonGroup, QStackedWidget,
                            QListWidgetItem, QScrollArea, QGridLayout, QInputDialog, QProgressBar, QCheckBox)
from heading_correction import plan_heading_correction, apply_heading_correction

KIND_LABELS = {
    'required_missing': 'Missing value', 'reconciliation': 'Totals do not add up',
    'ocr_confidence': 'Hard to read', 'ambiguous': 'Unclear value',
    'document_warning': 'Document warning', 'text': 'Re-read text area',
    'table': 'Re-read table area', 'ignore': 'Ignored area', 'header': 'Header area',
    'totals': 'Totals area',
}
STATUS_LABELS = {'open': 'To check', 'resolved': 'Confirmed by you', 'reviewed manually': 'Confirmed by you',
                 'accepted': 'Fixed', 'rejected': 'Kept original', 'acceptance undone': 'To check'}
OPEN_LABEL = 'To check'
# Window-wide but only while the Review panel is visible (Qt ignores shortcuts of hidden widgets).
REVIEW_SHORTCUTS = [('next', 'Next issue', 'F8'), ('previous', 'Previous issue', 'Shift+F8'),
                    ('confirm', 'Confirm value', 'Ctrl+Alt+Return'), ('undo', 'Undo last review decision', 'Alt+Backspace')]
# Index into the (hidden) mode model; drawn() maps it to a region kind.
TOOLS = [('Select', 0, 'Select an issue to locate its source; use normal PDF navigation to compare it.'),
         ('Draw text area', 1, 'Drag tightly around one value. Re-read proposes text for the selected destination cell.'),
         ('Draw table', 2, 'Drag around a table. Add row/column lines, then re-read into a block starting at the selected cell.'),
         ('Ignore area', 3, 'Exclude a stamp, logo or note on the next extraction. This does not repair digits or clear existing cells.')]
FINDING_HELP = {
    'required_missing': 'A source issue reports a missing value. Check whether it exists on the PDF; type it in the table below or draw and re-read it. Do not fill a genuine blank by guessing.',
    'reconciliation': 'A count, total or reconciliation check needs attention. Compare the contributing rows and the printed total, then correct only values supported by the PDF. No totals are calculated or invented here.',
    'ocr_confidence': 'Recognition confidence is low (scores below 70 are flagged automatically), or a source issue mentions confidence. Compare every digit with the scan; retry a tight area or type the verified value.',
    'ambiguous': 'The source reports another unclear value. Read the issue and compare the source before choosing a correction; OCR confidence alone cannot settle it.',
    'document_warning': 'This warning concerns the document, not necessarily one cell. Inspect the relevant pages for missing content or extraction problems; a clean issue list does not prove completeness.',
}
MODE_HELP = {
    0: TOOLS[0][2], 1: TOOLS[1][2], 2: TOOLS[2][2], 3: TOOLS[3][2],
    4: 'Drag around header text, not data rows. Re-read preserves words and proposes them at the selected destination cell; it does not rename worksheet columns.',
    5: 'Drag around printed totals. Re-read transcribes what is printed into the selected destination; it does not calculate, reconcile or invent totals.',
}
REVIEW_HELP = (
    '<b>Choose the smallest fix</b><br>'
    'Text: one value. Header: labels, with word-friendly recognition. Totals: printed totals, not a calculation. '
    'Table: a block split by row/column lines. Ignore: skip non-data on the next extraction; never a digit repair.<br><br>'
    '<b>Draw and guide</b><br>'
    'Drag on one PDF page to draw an area. There are no move/resize handles: select the area, '
    'Remove area, then draw it again at the right size or position. Removing an area does not undo an applied result. '
    'For a selected table, Shift-click adds/removes a nearby row line; Ctrl-click does the same for a column line. '
    'Lines split OCR cells; they do not change the PDF. The row-role choice is saved with the next table drawn: '
    'all data, first row header, or last row totals. Exact lines in Advanced also apply only to the next table: '
    'use page coordinates in PDF points (72 per inch), e.g. rows 100,150; columns 80,200, inside the box.<br><br>'
    '<b>Re-read, compare, then apply</b><br>'
    'Select a destination data cell in the table below first (top-left for a table). Re-read uses OCR on the '
    'original scan, even if the PDF already has text. A located finding can be retried directly; otherwise draw an area. '
    'Reading runs in the background; Stop reading cancels without applying a proposal. '
    'Use this result explicitly applies the preview to that cell or block; review it before clicking. '
    'Keep original discards the proposal. Compare every proposed cell: confidence is not proof of accuracy.<br><br>'
    '<b>Manual correction and protection</b><br>'
    'Edit verified values directly in the table below. Retry proposals preserve cells changed from the extraction baseline '
    'and cells edited while OCR was running; conflicting protected cells are not silently overwritten. '
    'Changing document or sheet requires a new retry. Looks right — mark OK records a review decision only; it changes no values. '
    'Check again rebuilds the issue list from extraction evidence, not a new OCR or calculation.<br><br>'
    '<b>Undo and scope</b><br>'
    'Undo last fix restores the last accepted OCR result only if its document, sheet and cells are unchanged. '
    'If they changed, use normal cell undo in the table below. Ignored areas take effect on the next extraction. '
    'These actions change working data and review annotations, never the original PDF.'
)
import guidedocr
import prompter
import reviewguide


class RetryWorker(QThread):
    ready = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, path, region, parent, *, florence_model_dir=None):
        super().__init__(parent)
        self.path, self.region = path, deepcopy(region)
        self.florence_model_dir = florence_model_dir

    def run(self):
        try:
            options = {}
            if self.florence_model_dir:
                from florenceocr import FlorenceRecognizer
                options['fallback'] = FlorenceRecognizer(self.florence_model_dir)
            result = guidedocr.retry(self.path, self.region, self.isInterruptionRequested, **options)
            if not self.isInterruptionRequested():
                self.ready.emit(result)
        except Exception as exc:
            if not self.isInterruptionRequested():
                self.failed.emit(str(exc))


class GuidedReview(QWidget):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.state = dict(identity=None, regions=[], decisions={})
        self.worker = None
        self.pending = None
        self.original = None
        self.items = []
        self.acceptance = None
        self.last_decision = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        # Shown instead of everything else when there is no PDF to review.
        self.empty = QLabel()
        self.empty.setObjectName('muted')
        self.empty.setWordWrap(True)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.addWidget(self.empty)

        self.body = QScrollArea()
        self.body.setWidgetResizable(True)
        self.body.setFrameShape(QFrame.Shape.NoFrame)
        self.body.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        self.workflow = QLabel(
            '<b>How to review</b><br>'
            '1. Pick an issue on the left. The PDF jumps to it and outlines the spot in orange.<br>'
            '2. Compare the value in the table with the PDF.<br>'
            '3. If it is right, click <b>Confirm value</b>.<br>'
            '4. If it is wrong, type the fix in the table below, or draw a box on the PDF and re-read it.<br>'
            '5. Go to the next issue and repeat. Hide source checks when you are done.<br>'
            '<span>Keys: F8 next · Shift+F8 previous · Ctrl+Alt+Enter confirm · Alt+Backspace undo decision</span><br>'
            '<i>Fixes change your working data only — the original PDF stays untouched.</i>')
        self.workflow.setTextFormat(Qt.TextFormat.RichText)
        self.workflow.setWordWrap(True)
        # Instructions are reference material after the first visit: collapsed unless never seen.
        self.workflow_toggle = QToolButton()
        self.workflow_toggle.setCheckable(True)
        self.workflow_toggle.toggled.connect(self._toggle_workflow)
        content_layout.addWidget(self.workflow_toggle)
        content_layout.addWidget(self.workflow)
        settings = getattr(window, 'settings', None)
        seen = bool(settings and settings.value('review_instructions_seen', False, type=bool))
        self.workflow_toggle.setChecked(not seen)
        self._toggle_workflow(not seen)
        body = QHBoxLayout()
        content_layout.addLayout(body, 1)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(14)
        layout.addWidget(self.body, 1)

        # Left: the task queue.
        queue = QVBoxLayout()
        self.summary = QLabel()
        self.summary.setObjectName('aiTitle')
        self.summary.setWordWrap(True)
        queue.addWidget(self.summary)
        self.progress = QProgressBar()
        self.progress.setTextVisible(True)
        self.progress.setFormat('%v of %m decided')
        self.progress.setAccessibleName('Review progress')
        queue.addWidget(self.progress)
        self.list = QListWidget()
        self.list.setMinimumWidth(180)
        self.list.setWordWrap(True)
        self.list.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.currentRowChanged.connect(self.locate_group)
        queue.addWidget(self.list, 1)
        self.member_label = QLabel()
        self.member_label.setObjectName('muted')
        self.member_label.setWordWrap(True)
        queue.addWidget(self.member_label)
        member_row = QHBoxLayout()
        self.previous_member = QPushButton('‹ Previous')
        self.previous_member.clicked.connect(lambda: self.step_member(-1))
        self.next_member = QPushButton('Next ›')
        self.next_member.clicked.connect(lambda: self.step_member(1))
        member_row.addWidget(self.previous_member)
        member_row.addWidget(self.next_member)
        queue.addLayout(member_row)
        self.next_button = QPushButton('Next issue →')
        self.next_button.setProperty('primary', True)
        self.next_button.clicked.connect(self.next_issue)
        queue.addWidget(self.next_button)
        self.refresh_button = QPushButton('Rebuild issue list')
        self.refresh_button.setToolTip('Rebuild the list from the current extraction (no new OCR)')
        self.refresh_button.clicked.connect(self.refresh)
        body.addLayout(queue, 2)

        # Right: details of the selected issue + what to do about it.
        detail = QVBoxLayout()
        detail.setSpacing(8)
        self.done_banner = QFrame()
        self.done_banner.setObjectName('card')
        done_layout = QVBoxLayout(self.done_banner)
        self.done_text = QLabel()
        self.done_text.setWordWrap(True)
        done_layout.addWidget(self.done_text)
        self.done_button = QPushButton('Hide source checks')
        self.done_button.setProperty('primary', True)
        self.done_button.clicked.connect(lambda: window.source_checks_toggle.setChecked(False))
        done_layout.addWidget(self.done_button)
        self.done_banner.hide()
        detail.addWidget(self.done_banner)
        self.detail_title = QLabel()
        self.detail_title.setObjectName('aiTitle')
        self.detail_title.setWordWrap(True)
        detail.addWidget(self.detail_title)
        self.detail_text = QLabel()
        self.detail_text.setWordWrap(True)
        self.detail_text.setObjectName('muted')
        detail.addWidget(self.detail_text)
        self.what_to_do = QLabel()
        self.what_to_do.setWordWrap(True)
        self.what_to_do.setTextFormat(Qt.TextFormat.RichText)
        detail.addWidget(self.what_to_do)

        # One primary action per state lives in this stack.
        self.actions = QStackedWidget()
        self.actions.addWidget(self._row(('Confirm — matches the PDF', self.resolve, True),
                                         ('Re-read from PDF', self.start_drawing, False)))
        self.actions.addWidget(self._row(('Re-read into selected cell', self.start, True),
                                         ('Remove area', self.delete, False)))
        self.actions.addWidget(self._row(('Stop reading', self.cancel, True)))
        self.actions.addWidget(self._row(('Use this result', self.accept, True),
                                         ('Keep original', self.reject, False)))
        self.actions.addWidget(self._row(('Remove area', self.delete, False)))
        detail.addWidget(self.actions)
        self.florence_fallback = QCheckBox('Use Florence-2 as fallback (experimental)')
        self.florence_fallback.setToolTip('Same setting as Scan options: Florence-2 rereads blank or '
                                          'low-confidence cells automatically during extraction, and in '
                                          'drawn areas you re-read here. Every Florence value needs review.')
        setting = getattr(window, 'scan_florence_fallback', None)
        if setting is not None:
            self.florence_fallback.setChecked(setting.isChecked())
            self.florence_fallback.toggled.connect(setting.setChecked)
            setting.toggled.connect(self.florence_fallback.setChecked)
        detail.addWidget(self.florence_fallback)
        self.group_ok_button = QPushButton()
        self.group_ok_button.setToolTip('Records that you checked every cell in this group. It does not change any values.')
        self.group_ok_button.clicked.connect(self.resolve_group)
        detail.addWidget(self.group_ok_button)
        self.heading_button = QPushButton('Correct shared heading')
        self.heading_button.setToolTip('Select a Length or Width label cell, compare its PDF heading, then enter the correct integer. Raw OCR is kept.')
        self.heading_button.clicked.connect(self.correct_shared_heading)
        detail.addWidget(self.heading_button)
        self.preview = QTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setPlaceholderText('A preview of the re-read text appears here before anything changes.')
        self.preview.setMaximumHeight(130)
        detail.addWidget(self.preview)
        self.undo_button = QPushButton('Undo last decision')
        self.undo_button.clicked.connect(self.undo)
        self.undo_button.setVisible(False)
        detail.addWidget(self.undo_button)

        # Drawing tools: shown when the selected issue or current mode needs them.
        self.tools_toggle = QToolButton()
        self.tools_toggle.setText('▸ Fix on the PDF (drawing tools)')
        self.tools_toggle.setCheckable(True)
        self.tools_toggle.toggled.connect(lambda _shown: self.update_view())
        detail.addWidget(self.tools_toggle)
        tools = QGroupBox('Fix it on the PDF — pick a tool, then drag a box on the page')
        self.tools_box = tools
        tools_layout = QVBoxLayout(tools)
        tool_row = QHBoxLayout()
        tool_row.setSpacing(6)
        self.tool_group = QButtonGroup(self)
        self.tool_group.setExclusive(True)
        for label, index, tip in TOOLS:
            button = QToolButton()
            button.setText(label)
            button.setToolTip(tip)
            button.setCheckable(True)
            button.setChecked(index == 0)
            self.tool_group.addButton(button, index)
            tool_row.addWidget(button)
        tool_row.addStretch()
        tools_layout.addLayout(tool_row)
        self.tool_hint = QLabel(TOOLS[0][2])
        self.tool_hint.setObjectName('muted')
        self.tool_hint.setWordWrap(True)
        tools_layout.addWidget(self.tool_hint)
        self.draw_steps = QLabel()
        self.draw_steps.setWordWrap(True)
        self.draw_steps.setVisible(False)
        tools_layout.addWidget(self.draw_steps)
        self.table_guide = QFrame()
        guide = QVBoxLayout(self.table_guide)
        guide.setContentsMargins(0, 0, 0, 0)
        self.role = QComboBox()
        self.role.addItems(['Every row is data', 'First row is the header', 'Last row is totals'])
        role_label = QLabel('What does the table box contain?')
        role_label.setObjectName('muted')
        guide.addWidget(role_label)
        guide.addWidget(self.role)
        guide_tip = QLabel('Optional, after drawing a table: Shift+click on the PDF adds or removes a row line, '
                           'Ctrl+click a column line. Use these only where Summit splits the grid wrongly.')
        guide_tip.setObjectName('muted')
        guide_tip.setWordWrap(True)
        guide.addWidget(guide_tip)
        tools_layout.addWidget(self.table_guide)
        detail.addWidget(tools)

        # Advanced settings, collapsed by default.
        self.advanced_toggle = QToolButton()
        self.advanced_toggle.setText('▸ Advanced')
        self.advanced_toggle.setCheckable(True)
        self.advanced_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        detail.addWidget(self.advanced_toggle)
        self.advanced = QFrame()
        advanced = QVBoxLayout(self.advanced)
        advanced.setContentsMargins(0, 0, 0, 0)
        self.mode = QComboBox()  # model for the tool buttons + header/totals areas
        self.mode.addItems(['Select', 'Draw text area', 'Draw table', 'Ignore area',
                            'Draw header area', 'Draw totals area'])
        advanced.addWidget(QLabel('Drawing mode'))
        advanced.addWidget(self.mode)
        self.separators = QLineEdit()
        self.separators.setPlaceholderText('Exact table lines in PDF points, e.g. rows 100,150; columns 80,200')
        advanced.addWidget(QLabel('Table lines for the next table drawn'))
        advanced.addWidget(self.separators)
        advanced.addWidget(self.refresh_button)
        self.advanced.setVisible(False)
        detail.addWidget(self.advanced)
        self.advanced_toggle.toggled.connect(self._toggle_advanced)
        self.help_toggle = QToolButton()
        self.help_toggle.setText('▸ How each fix works')
        self.help_toggle.setCheckable(True)
        detail.addWidget(self.help_toggle)
        self.help_text = QLabel(REVIEW_HELP)
        self.help_text.setWordWrap(True)
        self.help_text.setTextFormat(Qt.TextFormat.RichText)
        self.help_text.setVisible(False)
        detail.addWidget(self.help_text)
        self.help_toggle.toggled.connect(self._toggle_help)
        detail.addStretch()
        body.addLayout(detail, 3)
        self.body.setWidget(content)

        self.tool_group.idClicked.connect(self.mode.setCurrentIndex)
        self.mode.currentIndexChanged.connect(self._mode_changed)
        window.pdf_view.guideClicked.connect(self.guide_clicked)
        window.pdf_view.regionDrawn.connect(self.drawn)
        self.shortcut_actions = {}
        handlers = {'next': self.next_issue, 'previous': self.previous_issue,
                    'confirm': self.confirm_shortcut, 'undo': self.undo}
        for key, text, sequence in REVIEW_SHORTCUTS:
            action = QAction(text, self)
            action.setShortcut(QKeySequence(sequence))
            action.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
            action.triggered.connect(lambda _checked=False, slot=handlers[key]: slot())
            self.addAction(action)
            self.shortcut_actions[key] = action
        self.next_button.setToolTip('Next issue (F8)')
        self.update_view()

    def _row(self, *buttons):
        widget = QWidget()
        row = QHBoxLayout(widget)
        row.setContentsMargins(0, 0, 0, 0)
        for label, slot, primary in buttons:
            button = QPushButton(label)
            if primary:
                button.setProperty('primary', True)
            button.clicked.connect(slot)
            row.addWidget(button)
        row.addStretch()
        return widget

    def activate(self):
        settings = getattr(self.window, 'settings', None)
        if settings is not None and not settings.value('review_instructions_seen', False, type=bool):
            settings.setValue('review_instructions_seen', True)
        self.update_view()

    def _toggle_workflow(self, shown):
        self.workflow.setVisible(shown)
        self.workflow_toggle.setText(('▾' if shown else '▸') + ' How to review')

    def _toggle_help(self, shown):
        self.help_text.setVisible(shown)
        self.help_toggle.setText(('▾' if shown else '▸') + ' How each fix works')

    def _toggle_advanced(self, shown):
        self.advanced.setVisible(shown)
        self.advanced_toggle.setText(('▾' if shown else '▸') + ' Advanced')

    def _mode_changed(self, index):
        self.window.pdf_view.drawing = bool(index)
        button = self.tool_group.button(index)
        if button:
            button.setChecked(True)
        else:
            for b in self.tool_group.buttons():
                b.setChecked(False)
        self.tool_hint.setText(MODE_HELP.get(index, ''))
        steps = reviewguide.draw_steps_text(index)
        self.draw_steps.setText(steps)
        self.draw_steps.setVisible(bool(steps))
        self.table_guide.setVisible(index == 2 or self.selected().get('region', {}).get('kind') == 'table')
        if index and hasattr(self.window, '_show_pdf_pane'):
            self.window._show_pdf_pane()
        self.update_view()

    def status(self, item):
        decisions = self.state['decisions']
        if item['id'] in decisions:
            return decisions[item['id']]
        # Merged items (one grid per tally, one missing field per page) honour decisions that
        # older projects recorded for every individual cell they replace.
        members = item.get('member_ids')
        if members:
            labels = {STATUS_LABELS.get(decisions.get(m), OPEN_LABEL) for m in members}
            if OPEN_LABEL not in labels:
                # Preserve a unanimous outcome; don't claim the whole check was fixed
                # or kept original when its legacy decisions disagree.
                return decisions[members[0]] if len(labels) == 1 else 'resolved'
        return 'open'

    def is_open(self, item):
        return STATUS_LABELS.get(self.status(item), OPEN_LABEL) == OPEN_LABEL

    def confirm_shortcut(self):
        """Ctrl+Alt+Enter confirms only an open flagged cell; it never applies a re-read."""
        if isinstance(QApplication.focusWidget(), (QLineEdit, QTextEdit)):
            return  # typing in a field must never record a review decision
        item = self.selected()
        if item and not item.get('region') and self.is_open(item) and not self.worker:
            self.resolve()

    def previous_issue(self):
        group = self.current_group()
        if group and self.member_offset.get(group['key'], 0) > 0:
            self.step_member(-1)
            return
        row = self.list.currentRow()
        if row > 0:
            groups = getattr(self, 'groups', [])
            if 0 <= row - 1 < len(groups):
                self.member_offset[groups[row - 1]['key']] = len(groups[row - 1]['members']) - 1
            self.list.setCurrentRow(row - 1)

    def _record_decision(self, label):
        # A newer decision sits on top of any re-read fix: undo removes the decision first,
        # then the fix stays undoable (accept() clears last_decision, so order is preserved).
        self.last_decision = dict(identity=self.state.get('identity'), label=label,
                                  before=deepcopy(self.state['decisions']))

    def _finish_decision(self):
        if self.last_decision is not None:
            self.last_decision['after'] = deepcopy(self.state['decisions'])

    def current_group(self):
        row = self.list.currentRow()
        groups = getattr(self, 'groups', [])
        return groups[row] if 0 <= row < len(groups) else None

    def current_index(self):
        """Index into self.items of the issue being shown."""
        group = self.current_group()
        if group is None:
            row = self.list.currentRow()
            return row if 0 <= row < len(self.items) else -1
        offset = min(self.member_offset.get(group['key'], 0), len(group['members']) - 1)
        return group['members'][offset]

    def locate_group(self, row):
        group = self.current_group()
        if group is None:
            self.locate(row)
            return
        members = group['members']
        offset = self.member_offset.get(group['key'])
        if offset is None or not 0 <= offset < len(members):
            offset = next((i for i, m in enumerate(members) if self.is_open(self.items[m])), 0)
        self.member_offset[group['key']] = offset
        self.locate(members[offset])

    def step_member(self, delta):
        group = self.current_group()
        if not group:
            return
        offset = (self.member_offset.get(group['key'], 0) + delta) % len(group['members'])
        self.member_offset[group['key']] = offset
        self.locate(group['members'][offset])

    def start_drawing(self):
        """Issue rows have no area yet: switch to the text tool and say what to draw."""
        self.mode.setCurrentIndex(1)
        self.window.statusBar().showMessage(
            'Drag a tight box around the value on the PDF, then press Re-read into selected cell.', 8000)

    def next_issue(self):
        groups = getattr(self, 'groups', [])
        if not groups:
            start, n = self.list.currentRow(), len(self.items)
            for step in range(1, n + 1):
                index = (start + step) % n
                if self.is_open(self.items[index]):
                    self.list.setCurrentRow(index)
                    return
            self.window.statusBar().showMessage('No open issues left', 4000)
            return
        # Finish the current group's open cells before moving to the next group.
        group = self.current_group()
        if group:
            offset = self.member_offset.get(group['key'], 0)
            for i in range(offset + 1, len(group['members'])):
                if self.is_open(self.items[group['members'][i]]):
                    self.member_offset[group['key']] = i
                    self.locate(group['members'][i])
                    return
        start = self.list.currentRow()
        for step in range(1, len(groups) + 1):
            row = (start + step) % len(groups)
            members = groups[row]['members']
            first = next((i for i, m in enumerate(members) if self.is_open(self.items[m])), None)
            if first is not None:
                self.member_offset[groups[row]['key']] = first
                self.list.setCurrentRow(row)
                return
        self.window.statusBar().showMessage('No open issues left', 4000)

    def update_view(self):
        """Progressive disclosure: show only what makes sense for the current state."""
        enabled = getattr(self.window, '_florence_enabled', lambda: False)()
        self.florence_fallback.setVisible(enabled)
        self.florence_fallback.setEnabled(enabled and not bool(self.worker))
        has_pdf = bool(self.window.source_pdf_path or self.window.current_pdf_path)
        self.body.setVisible(has_pdf)
        self.empty.setVisible(not has_pdf)
        if not has_pdf:
            self.empty.setText('Review is not needed without a source PDF.\n\nImport a PDF on Step 1 to check extracted '
                               'values against the original page. Values that were hard to read, missing or did '
                               'not add up are listed here.\n\nCSV files and tables without a linked PDF have no '
                               'source page to compare.')
            return
        open_count = sum(self.is_open(i) for i in self.items)
        groups = getattr(self, 'groups', [])
        decided = len(self.items) - open_count
        self.progress.setRange(0, max(1, len(self.items)))
        self.progress.setValue(decided if self.items else 0)
        self.progress.setFormat(f'{decided} of {len(self.items)} decided' if self.items else 'Nothing flagged')
        if not self.items:
            self.summary.setText('No issues flagged')
        elif open_count:
            pages = sum(1 for g in groups if g['key'][0] == 'page' and any(self.is_open(self.items[m]) for m in g['members']))
            self.summary.setText(f'{open_count} to check' + (f' · {pages} page{"s" * (pages != 1)}' if pages else ''))
        else:
            self.summary.setText(f'All {len(self.items)} have a decision ✓')
        complete = not open_count and not self.worker and not (self.pending and 'result' in self.pending)
        self.done_banner.setVisible(complete)
        if complete:
            self.done_text.setText(
                (f'Every flagged item has a decision ({len(self.items)} total). ' if self.items else
                 'Extraction flagged nothing. ') +
                'Automated checks cannot prove every value is right, so glance over the source once more '
                'before exporting.')
        self.next_button.setVisible(bool(open_count))
        self.undo_button.setVisible(bool(self.acceptance or self.last_decision))
        self.undo_button.setText(f"Undo: {self.last_decision['label']}" if self.last_decision else
                                 'Undo re-read fix' if self.acceptance else 'Undo last decision')
        item = self.selected()
        # Drawing tools appear when the issue is an area, a drawing mode is active, or the user asks.
        needs_tools = bool(item.get('region')) or self.mode.currentIndex() != 0 or bool(self.pending)
        self.tools_box.setVisible(needs_tools or self.tools_toggle.isChecked())
        self.tools_toggle.setVisible(not needs_tools)
        self.tools_toggle.setText(('▾' if self.tools_toggle.isChecked() else '▸') + ' Fix on the PDF (drawing tools)')
        if self.worker:
            page = 2
        elif self.pending and 'result' in self.pending:
            page = 3
        elif item.get('region'):
            page = 4 if item['region'].get('kind') == 'ignore' else 1
        else:
            page = 0
        self.actions.setCurrentIndex(page)
        self.actions.setVisible(bool(item) or page in (2, 3))
        self.preview.setVisible(page in (2, 3) or bool(self.preview.toPlainText()))
        self.table_guide.setVisible(self.mode.currentIndex() == 2 or item.get('region', {}).get('kind') == 'table')
        group = self.current_group()
        multi = bool(group) and len(group['members']) > 1
        for widget in (self.member_label, self.previous_member, self.next_member):
            widget.setVisible(multi)
        group_open = sum(self.is_open(self.items[m]) for m in group['members']) if group else 0
        self.group_ok_button.setVisible(multi and group_open > 1 and not item.get('region'))
        self.group_ok_button.setText(f'I compared all {group_open} on this page — confirm them')
        if multi:
            offset = self.member_offset.get(group['key'], 0)
            self.member_label.setText(f'Item {offset + 1} of {len(group["members"])} on this page · '
                                      f'{group_open} to check')
        if not item:
            self.what_to_do.clear()
            self.heading_button.setVisible(False)
            self.detail_title.setText('Select an issue' if self.items else 'Nothing needs your attention')
            self.detail_text.setText(
                'Pick an item on the left. Its cell is selected in the table and its place on the page is '
                'highlighted in the source PDF.' if self.items else
                'Extraction did not flag anything. Automatic checks cannot prove a page is complete, so glance '
                'at the source PDF. If something was missed, draw an area below to re-read it, or continue.')
            return
        kind = item.get('kind') or item.get('region', {}).get('kind', 'region')
        title = KIND_LABELS.get(kind, kind.replace('_', ' ').title())
        if item.get('grid'):
            title = 'Grid layout'
        if item.get('record_label') and not item.get('region'):
            title += f" · {item['record_label']}"
        self.detail_title.setText(f"{title} · {STATUS_LABELS.get(self.status(item), self.status(item))}")
        where = []
        if item.get('page'):
            where.append(f"page {item['page']}")
        if item.get('sheet'):
            where.append(f"sheet {item['sheet']}")
        self.heading_button.setVisible(not item.get('region') and 'label' in item.get('message', '').lower())
        self.what_to_do.clear()
        if not item.get('region'):
            meaning, action = reviewguide.message_help(item.get('message', ''), FINDING_HELP.get(kind))
            if action == FINDING_HELP.get(kind):
                meaning = {'required_missing': 'A required value was not found or could not be read.',
                           'reconciliation': 'A count or total does not add up, or could not be checked.',
                           'ocr_confidence': 'Text recognition was unsure about this value.',
                           'document_warning': 'Extraction reported a problem with the document as a whole.'}.get(kind, meaning)
            value = None if item.get('grid') or item.get('rows') else self.cell_value(item)
            shown = f'<b>This cell:</b> {escape(value)}<br>' if value is not None else ''
            if item.get('rows'):
                shown = (f"<b>Affects:</b> {escape(item['record_label'])} on this page (rows "
                         f"{escape(', '.join(map(str, item['rows'][:8])))}{', …' if len(item['rows']) > 8 else ''}), "
                         'all with the same value. Check it once on the PDF: confirming covers every row listed. '
                         'If it is wrong, correct each listed row in the table below.<br>')
            if item.get('includes'):
                shown += f"<b>Also covers:</b> {escape(', '.join(item['includes']).lower())}.<br>"
            self.what_to_do.setText(f'{shown}<b>What it means:</b> {escape(meaning)}<br>'
                                    f'<b>What to do:</b> {escape(action)}<br>'
                                    '<i>Confirm only records your decision; it never changes values.</i>')
            self.detail_text.setText(f"{reviewguide.short_message(item['message'], 120)}\n{' · '.join(where)}")
            return
        region_kind = item['region'].get('kind')
        role = item['region'].get('role', region_kind)
        index = {'text': 1, 'table': 2, 'ignore': 3, 'header': 4, 'totals': 5}.get(role, 0)
        guidance = MODE_HELP[index]
        if region_kind != 'ignore':
            guidance += ' Select the destination cell in the table below, re-read, then compare the preview before applying.'
        self.detail_text.setText(f"{item['message']}\n{' · '.join(where)}\n\n{guidance}".strip())

    def bundle_label(self, item):
        """'Bundle D45542' when the extraction has an ID column for this row."""
        rows = (getattr(self.window, 'extraction_bundle', None) or {}).get('sheets', {}).get(item.get('sheet'), [])
        row = item.get('row')
        if not (isinstance(row, int) and 0 < row < len(rows)):
            return ''
        header = rows[0]
        for name in ('Bundle ID', 'Tally ID'):
            if name in header and header.index(name) < len(rows[row]) and rows[row][header.index(name)]:
                return f"{name.split()[0]} {rows[row][header.index(name)]}"
        return ''

    def cell_value(self, item):
        """Describe what the issue refers to. Finding rows are 1-based (row 0 is the header).

        Grid issues are attached to the record's first column (its ID), so for
        detail sheets describe the row's size, length and raw value instead.
        """
        rows = (getattr(self.window, 'extraction_bundle', None) or {}).get('sheets', {}).get(item.get('sheet'), [])
        row, column = item.get('row'), item.get('column')
        if not (isinstance(row, int) and 0 < row < len(rows)):
            return None
        header, values = rows[0], rows[row]
        schema = (getattr(self.window, 'extraction_bundle', None) or {}).get('schemas', {}).get(item.get('sheet'), [])
        def field(name, field_id):
            index = next((i for i, column in enumerate(schema) if column.get('id') == field_id),
                         header.index(name) if name in header else -1)
            return values[index] if 0 <= index < len(values) else None
        value = field('Value (raw)', 'value')
        if value is not None:
            size, length = field('Row label (raw)', 'row_label'), field('Column label (raw)', 'column_label')
            parts = [f'size {size or "(unread)"}', f'length {length or "(unread)"}']
            return f'{value or "(blank)"}  — ' + ', '.join(parts)
        if isinstance(column, int) and 0 <= column < len(values) and header[column:column + 1] != ['Review']:
            name = header[column] if column < len(header) else f'column {column + 1}'
            return f'{values[column] or "(blank)"}  — {name}'
        return None

    def document(self):
        path = self.window.source_pdf_path or self.window.current_pdf_path
        if not path:
            raise ValueError('Open a PDF first')
        return path

    def bind(self):
        digest = guidedocr.identity(self.document())
        if self.state.get('identity') != digest:
            self.state = dict(identity=digest, regions=[], decisions={})
            self.last_decision = None
            self.original = None
            self.pending = None
        sheet = self.window.active_sheet or '__data__'
        baselines = self.state.setdefault('baselines', {})
        for name, rows in (self.window.extraction_bundle or {}).get('sheets', {}).items():
            baselines.setdefault(name, deepcopy(rows))
        if sheet not in baselines and self.window.rows:
            baselines[sheet] = deepcopy(self.window.rows)
        self.original = deepcopy(baselines.get(sheet, []))
        return digest

    def export_state(self):
        self.bind()
        return deepcopy(self.state)

    def restore(self, state):
        self.last_decision = None
        self.state = dict(identity=None, regions=[], decisions={})
        if isinstance(state, dict):
            self.state.update(deepcopy(state))
        self.original = None
        if not (self.window.source_pdf_path or self.window.current_pdf_path):
            return
        self.bind()
        self.refresh()

    def refresh(self):
        try:
            self.bind()
        except (ValueError, OSError):
            return
        self.items = guidedocr.findings(self.window.extraction_bundle)
        self.items += [dict(id=r['id'], message=f"{r['kind']} region • page {r['page'] + 1}", region=r,
                            page=r['page'] + 1, bbox=r['bbox']) for r in self.state['regions']]
        current = self.list.currentRow()
        previous = self.groups[current]['key'] if 0 <= current < len(getattr(self, 'groups', [])) else None
        self.groups = reviewguide.group_findings(self.items)
        if not hasattr(self, 'member_offset'):
            self.member_offset = {}
        self.list.blockSignals(True)
        self.list.clear()
        for group in self.groups:
            first = self.items[group['members'][0]]
            remaining = sum(self.is_open(self.items[m]) for m in group['members'])
            mark = '○' if remaining else '✓'
            if group['key'][0] == 'page':
                records = {self.items[m].get('record') for m in group['members'] if self.items[m].get('record')}
                bundle = self.bundle_label(first) if len(records) <= 1 else ''
                title = f"{mark}  Page {first['page']}" + (f' — {bundle}' if bundle else
                                                           f' — {len(records)} tallies' if records else '')
                breakdown = reviewguide.group_breakdown(self.items, group['members'])
                detail = ', '.join(f'{n} {label.lower()}' for label, n in breakdown[:2])
                if len(breakdown) > 2:
                    detail += f', +{sum(n for _, n in breakdown[2:])} more'
                entry = QListWidgetItem(f"{title}\n{remaining} of {len(group['members'])} to check · {detail}")
                entry.setToolTip('\n'.join(f'{n} × {label}' for label, n in breakdown))
            else:
                kind = first.get('kind') or first.get('region', {}).get('kind', 'region')
                entry = QListWidgetItem(f"{mark}  {KIND_LABELS.get(kind, kind)} — {reviewguide.short_message(first['message'])}")
                entry.setToolTip(first['message'])
            self.list.addItem(entry)
        row = next((i for i, g in enumerate(self.groups) if g['key'] == previous), current)
        if 0 <= row < len(self.groups):
            self.list.setCurrentRow(row)
        self.list.blockSignals(False)
        self.update_view()
        if hasattr(self.window, '_refresh_document_header'):
            self.window._refresh_document_header()

    def locate(self, index):
        if not 0 <= index < len(self.items):
            return
        item = self.items[index]
        if item.get('sheet') and item['sheet'] != self.window.active_sheet:
            self.window.sheet_selector.setCurrentText(item['sheet'])
            self.bind()
        if item.get('row'):
            self.window.table.setCurrentCell(item['row'] - 1, item['column'])
        if item.get('bbox') and item.get('page'):
            page = item['page'] - 1
            self.window.pdf_view.pageNavigator().jump(page, __import__('PyQt6.QtCore', fromlist=['QPointF']).QPointF())
            self.window.pdf_view.set_source_region(page, item['bbox'])
        region = item.get('region', {})
        self.window.pdf_view.set_guides(region.get('rows', []), region.get('columns', []))
        self.preview.clear()
        self.update_view()

    def guide_clicked(self, page, point, axis):
        region = self.selected().get('region')
        if not region or region['kind'] != 'table' or region['page'] != page:
            return
        x0, y0, x1, y1 = region['bbox']
        if not (x0 < point.x() < x1 and y0 < point.y() < y1):
            return
        key = 'rows' if axis == 'rows' else 'columns'
        value = point.y() if key == 'rows' else point.x()
        values = region.setdefault(key, [])
        near = next((v for v in values if abs(v-value) < 3), None)
        if near is None:
            values.append(value)
            values.sort()
        else:
            values.remove(near)
        self.pending = None  # geometry changes invalidate an old preview
        self.window.pdf_view.set_guides(region.get('rows', []), region.get('columns', []))
        self.window.unsaved_changes = True

    def drawn(self, page, box):
        try:
            self.bind()
            import uuid
            region = dict(id=uuid.uuid4().hex, page=page, bbox=box,
                          kind=['text', 'text', 'table', 'ignore', 'header', 'totals'][self.mode.currentIndex()])
            if region['kind'] == 'table':
                region['header_rows'] = [0] if self.role.currentIndex() == 1 else []
                region['totals_rows'] = [-1] if self.role.currentIndex() == 2 else []
            if region['kind'] == 'table' and self.separators.text().strip():
                for part in self.separators.text().split(';'):
                    key, values = part.strip().split(' ', 1)
                    if key not in ('rows', 'columns'):
                        raise ValueError('Use rows or columns followed by PDF-point positions')
                    region[key] = [float(v.strip()) for v in values.split(',')]
            size = self.window.pdf_document.pagePointSize(page)
            guidedocr.validate_region(region, size.width(), size.height())
            self.state['regions'].append(region)
            self.window.unsaved_changes = True
            self.refresh()
            self.list.setCurrentRow(self.list.count() - 1)
            if region['kind'] in ('text', 'header', 'totals', 'table'):
                self.window.statusBar().showMessage(
                    'Area saved. Select the destination cell in the table below, then press Re-read into selected cell.', 8000)
        except Exception as exc:
            self.error(exc)

    def selected(self):
        index = self.current_index()
        return self.items[index] if 0 <= index < len(self.items) else {}

    def error(self, error):
        prompter.warning(self, 'Guided OCR', str(error))

    def start(self):
        if self.worker:
            self.error('A retry is already running')
            return
        try:
            digest = self.bind()
            region = self.selected().get('region')
            if not region:
                raise ValueError('Draw and select a text or table region first')
            self.window.table.finish_editing()
            target = (self.window.table.currentRow() + 1, self.window.table.currentColumn())
            if target[0] < 1 or target[1] < 0:
                raise ValueError('Select a destination data cell first')
            model_dir = None
            if self.florence_fallback.isChecked() and getattr(
                    self.window, '_florence_enabled', lambda: False)():
                problem = self.window._florence_problem()
                if problem:
                    raise ValueError(f'{problem}\n\nSet up Florence in Scan options, or turn off fallback.')
                model_dir = self.window._florence_model_dir()
            self.pending = dict(identity=digest, baseline=deepcopy(self.window.rows), target=target,
                                sheet=self.window.active_sheet, region=deepcopy(region))
            worker = RetryWorker(self.document(), region, self, florence_model_dir=model_dir)
            self.worker = worker
            self.window._workers.add(worker)
            worker.ready.connect(self.ready)
            worker.failed.connect(self.retry_failed)
            worker.finished.connect(lambda: self.finished(worker))
            self.preview.setPlainText('Re-reading the original scan… You can keep editing; nothing changes until you choose.')
            worker.start()
            self.update_view()
        except Exception as exc:
            self.error(exc)

    def retry_failed(self, message):
        if self.pending is not None:
            self.pending = None
            self.preview.setPlainText(message)
            self.update_view()

    def finished(self, worker):
        if self.worker is worker:
            self.worker = None
        self.window._workers.discard(worker)
        worker.deleteLater()
        self.update_view()

    def ready(self, result):
        if self.pending:
            self.pending['result'] = result
            self.preview.setPlainText(result['warning'] + '\n' + '\n'.join(
                f'[{role}] ' + '\t'.join(row) for role, row in zip(
                    result.get('row_roles', ['text'] * len(result['rows'])), result['rows'])))
        self.update_view()

    def cancel(self):
        if self.worker:
            self.worker.requestInterruption()
        self.pending = None
        self.preview.setPlainText('Stopped. The table was not changed.')
        self.update_view()

    def fill_linked_heading(self):
        self.correct_shared_heading(fill_unreadable=True)

    def correct_shared_heading(self, *, fill_unreadable=False):
        """Preview linked cells and apply only after explicit confirmation."""
        try:
            if self.worker:
                raise ValueError('Wait for the current re-read to finish first.')
            identity = self.bind()
            self.window.table.finish_editing()
            self.window._sync_sheet()
            sheet = self.window.active_sheet
            row, column = self.window.table.currentRow() + 1, self.window.table.currentColumn()
            bundle = self.window.extraction_bundle
            if fill_unreadable:
                plan = plan_heading_correction(bundle or {}, sheet, row, column, fill_unreadable=True)
                if plan['count'] == 1:
                    self.window.statusBar().showMessage('No unreadable cells share this heading.', 5000)
                    return
            else:
                # Validate the selected semantic cell before asking for a value.
                plan_heading_correction(bundle or {}, sheet, row, column, '1')
                value, ok = prompter.get_text(self, 'Correct shared heading',
                    'Read the highlighted PDF heading. Enter the positive whole number explicitly (e.g. 15).\n'
                    'Only linked Length or Width cells on the exact same PDF page and heading box will change.\n'
                    'Raw OCR evidence is preserved; no totals or review decisions are changed.',
                    key='shared_heading_value')
                if not ok:
                    return
                plan = plan_heading_correction(bundle, sheet, row, column, value)
            preview = '\n'.join(f'{name}: row {r}' for name, r, c in plan['cells'][:20])
            if plan['count'] > 20:
                preview += f'\n… and {plan["count"] - 20} more linked cells'
            message = (f'Page {plan["page"]}: set {plan["field"]} to {plan["value"]} '
                       f'in {plan["count"]} linked cells.\n\n{preview}\n\n'
                       'Original OCR and raw labels stay unchanged. Other headings, pages, quantities and totals '
                       'are not changed. Issues remain open until separately checked. Apply this correction?')
            if fill_unreadable:
                message = (f'Use {plan["value"]} for {plan["count"] - 1} unreadable cells linked to the same '
                           f'printed heading on page {plan["page"]}?\n\n'
                           f'{preview}\n\nIncludes the selected cell, stored as {plan["value"]}. '
                           'Other populated cells and raw OCR stay unchanged.')
            if prompter.question(self.window, 'Preview shared heading correction', message,
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No, key='shared_heading_apply') != QMessageBox.StandardButton.Yes:
                return
            self.window._sync_sheet()
            result = apply_heading_correction(self.window.extraction_bundle, plan)
            decisions = deepcopy(self.state['decisions'])
            self.window._set_extraction(result['bundle'], active=sheet)
            self.last_decision = None
            self.acceptance = dict(identity=identity, sheet=sheet,
                before_bundle=result['before_bundle'], after_bundle=deepcopy(result['bundle']),
                before_decisions=decisions, after_decisions=deepcopy(decisions))
            self.window.unsaved_changes = True
            self.refresh()
            if fill_unreadable:
                self.window.sheet.select(row - 1, column)
                self.window.statusBar().showMessage(
                    f'Filled {plan["count"] - 1} linked cells. To undo, open Source checks.', 8000)
        except (ValueError, OSError) as exc:
            self.error(str(exc))

    def accept(self):
        try:
            pending = self.pending
            if not pending or 'result' not in pending:
                raise ValueError('No completed preview to accept')
            self.window.table.finish_editing()
            if self.bind() != pending['identity'] or self.window.active_sheet != pending['sheet']:
                raise ValueError('Document or sheet changed; retry again')
            # Protect manual edits already present when retry started as well as edits since.
            protected = set()
            if self.original:
                for r, row in enumerate(pending['baseline']):
                    for c, value in enumerate(row):
                        if r >= len(self.original) or c >= len(self.original[r]) or value != self.original[r][c]:
                            protected.add((r, c))
            rows = guidedocr.merge_cells(self.window.rows, pending['baseline'], pending['result']['rows'],
                                         pending['target'], protected)
            before = deepcopy(self.window.rows)
            self.window._sync_sheet()
            before_bundle = deepcopy(self.window.extraction_bundle)
            before_decisions = deepcopy(self.state['decisions'])
            self.apply_rows(rows)
            self.state['decisions'][pending['region']['id']] = 'accepted'
            self.last_decision = None
            self.acceptance = dict(before=before, after=deepcopy(rows), sheet=pending['sheet'], identity=pending['identity'],
                                   region=pending['region']['id'], before_bundle=before_bundle,
                                   after_bundle=deepcopy(self.window.extraction_bundle),
                                   before_decisions=before_decisions,
                                   after_decisions=deepcopy(self.state['decisions']))
            self.pending = None
            self.window.unsaved_changes = True
            self.refresh()
        except Exception as exc:
            self.error(exc)

    def apply_rows(self, rows):
        self.window._push_undo(self.window.rows)
        self.window.table.blockSignals(True)
        try:
            for r, row in enumerate(rows[1:]):
                for c, value in enumerate(row):
                    item = self.window.table.item(r, c)
                    if item.text() != value:
                        item.setText(value)
            self.window.rows = deepcopy(rows)
        finally:
            self.window.table.blockSignals(False)
        self.window._sync_sheet()

    def reject(self):
        if self.pending:
            self._record_decision('keep original')
            self.state['decisions'][self.pending['region']['id']] = 'rejected'
            self._finish_decision()
        self.pending = None
        self.window.unsaved_changes = True
        self.preview.setPlainText('Preview rejected; table unchanged.')
        self.refresh()

    def resolve(self):
        item = self.selected()
        if item:
            self._record_decision('confirm value')
            self.state['decisions'][item['id']] = 'reviewed manually'
            self._finish_decision()
            self.window.unsaved_changes = True
            self.refresh()
            group = self.current_group()
            if group and len(group['members']) > 1:
                self.next_issue()

    def resolve_group(self):
        group = self.current_group()
        if not group:
            return
        targets = [self.items[m] for m in group['members']
                   if self.is_open(self.items[m]) and not self.items[m].get('region')]
        if not targets:
            return
        answer = prompter.question(
            self, 'Mark the whole group OK?',
            f'Mark all {len(targets)} remaining cells in this group as checked?\n\n'
            'Only do this if you compared each one with the PDF. It records your decision '
            'and does not change any values.',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
            key='confirm_review_group')
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._record_decision(f'confirm {len(targets)} values')
        for item in targets:
            self.state['decisions'][item['id']] = 'reviewed manually'
        self._finish_decision()
        self.window.unsaved_changes = True
        self.refresh()

    def delete(self):
        region = self.selected().get('region')
        if region:
            self.state['regions'] = [r for r in self.state['regions'] if r['id'] != region['id']]
            self.window.unsaved_changes = True
            self.refresh()

    def undo(self):
        acceptance = getattr(self, 'acceptance', None)
        decision = self.last_decision
        if decision:
            # Decisions never change cell values; refuse only if review state moved on since.
            if (decision['identity'] != self.state.get('identity') or
                    decision.get('after') != self.state['decisions']):
                self.last_decision = None
                self.update_view()
                self.error('Undo unavailable: review decisions changed since then.')
                return
            self.state['decisions'] = deepcopy(decision['before'])
            self.last_decision = None
            self.window.unsaved_changes = True
            self.refresh()
            self.window.statusBar().showMessage(f"Undid: {decision['label']}", 4000)
            return
        if not acceptance:
            return
        if acceptance.get('before_bundle') is not None:
            self.window._sync_sheet()
            if (self.bind() != acceptance['identity'] or
                    self.window.extraction_bundle != acceptance['after_bundle'] or
                    self.state['decisions'] != acceptance['after_decisions']):
                self.error('Undo conflict: document, extraction or review decisions changed; keep the newer edits.')
                return
            sheet = self.window.active_sheet
            self.state['decisions'] = deepcopy(acceptance['before_decisions'])
            self.window._set_extraction(deepcopy(acceptance['before_bundle']), active=sheet)
            self.acceptance = None
            self.window.unsaved_changes = True
            self.refresh()
            return
        if (self.bind() != acceptance['identity'] or self.window.active_sheet != acceptance['sheet'] or
                self.window.rows != acceptance['after']):
            self.error('Undo conflict: document, sheet or cells changed; use normal cell undo instead')
            return
        self.apply_rows(acceptance['before'])
        self.state['decisions'][acceptance['region']] = 'acceptance undone'
        self.acceptance = None
        self.window.unsaved_changes = True
        self.refresh()
