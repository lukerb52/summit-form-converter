"""Asynchronous dependency management UI; system Python is never modified."""

from __future__ import annotations

import shlex
from pathlib import Path
import shutil
import sys
from typing import Callable

from PyQt6.QtCore import QPoint, QSettings, QThread, QTimer, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QCloseEvent, QDesktopServices, QFontDatabase
from PyQt6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QFrame, QHBoxLayout,
    QHeaderView, QFileDialog, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QSizePolicy,
    QSplitter, QStyle, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

import dependency_manager as manager


def show_chocolatey_help(parent, title, package, command):
    url = 'https://chocolatey.org/install'
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    dialog.setMinimumWidth(440)
    layout = QVBoxLayout(dialog)
    instructions = QLabel(
        f'Summit could not run {package}. If Chocolatey is not installed, open its setup page first.\n\n'
        'Then run this command in an administrator Command Prompt or PowerShell window:')
    instructions.setTextFormat(Qt.TextFormat.PlainText)
    instructions.setWordWrap(True)
    layout.addWidget(instructions)

    command_row = QHBoxLayout()
    field = QLineEdit(command)
    field.setReadOnly(True)
    field.setAccessibleName('Chocolatey install command')
    field.setStyleSheet("font-family: 'Consolas', 'DejaVu Sans Mono', monospace;")
    command_row.addWidget(field, 1)
    copy = QPushButton('Copy')
    copy.setAccessibleName('Copy install command')
    copy.setAutoDefault(False)
    command_row.addWidget(copy)
    layout.addLayout(command_row)

    status = QLabel('After installing, restart Summit and try OCR again.')
    status.setWordWrap(True)
    layout.addWidget(status)

    def copy_command():
        QApplication.clipboard().setText(command)
        copy.setText('Copied')

    def open_setup_page():
        if not QDesktopServices.openUrl(QUrl(url)):
            status.setText(f'Could not open your browser. Visit {url} to install Chocolatey.')

    copy.clicked.connect(copy_command)
    actions = QHBoxLayout()
    browser = QPushButton('Open Chocolatey download page')
    browser.setAutoDefault(False)
    browser.clicked.connect(open_setup_page)
    actions.addWidget(browser)
    actions.addStretch()
    ok = QPushButton('OK')
    ok.setDefault(True)
    ok.clicked.connect(dialog.accept)
    actions.addWidget(ok)
    layout.addLayout(actions)
    ok.setFocus()
    dialog.exec()
    dialog.deleteLater()


# Runtime choice buttons: neutral when not chosen, green when chosen.
_CHOICE_STYLE = """
QPushButton { padding: 5px 10px; border: 1px solid palette(mid); border-radius: 6px;
              background: palette(button); color: palette(button-text); }
QPushButton:hover { border-color: #2e7d32; }
QPushButton:checked { background: #2e7d32; color: white; border-color: #1b5e20; font-weight: 600; }
QPushButton:checked:hover { background: #388e3c; }
QPushButton:disabled { color: palette(mid); }
QPushButton:checked:disabled { background: #7fa882; color: #f0f0f0; }
"""


class _ColumnButtons(QWidget):
    """A strip that keeps one button lined up above each given table column."""

    def __init__(self, table, buttons, parent=None):
        super().__init__(parent)
        self.table = table
        self.buttons = buttons  # {column: QPushButton}
        for button in buttons.values():
            button.setParent(self)
        self.setFixedHeight(max(b.sizeHint().height() for b in buttons.values()) + 6)
        header = table.horizontalHeader()
        header.sectionResized.connect(self._place)
        header.geometriesChanged.connect(self._place)
        table.horizontalScrollBar().valueChanged.connect(self._place)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._place()

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, self._place)  # header geometry settles after the first show

    def _place(self, *_):
        header = self.table.horizontalHeader()
        origin = self.mapTo(self.window(), QPoint(0, 0)).x()
        for column, button in self.buttons.items():
            if self.table.isColumnHidden(column):
                button.hide()
                continue
            left = self.table.viewport().mapTo(
                self.window(), QPoint(header.sectionViewportPosition(column), 0)).x() - origin
            button.setGeometry(left + 3, 3, max(header.sectionSize(column) - 6, 40), self.height() - 6)
            button.show()


class _Worker(QThread):
    log = pyqtSignal(str)
    result = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, operation: Callable, parent=None):
        super().__init__(parent)
        self.operation = operation

    def run(self):
        try:
            self.result.emit(self.operation(self.log.emit))
        except Exception as exc:
            self.failed.emit(f"{type(exc).__name__}: {exc}")


def _snapshot(log):
    log("Scanning interpreters and native tools…")
    return {
        "scan": manager.scan(log),
        "managed_python": str(manager.venv_python()),
        "system_python": str(manager.system_python()),
    }


class DependencyDialog(QDialog):
    """Inspect dependencies, install into a managed venv, and choose a runtime."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Dependencies and Python runtime")
        self.resize(1100, 820)
        self.setMinimumSize(900, 600)
        self._worker = None
        self._closing = False
        self._result = None
        self._error = None
        self._action = "refresh"
        self._runtime_choice = False
        self._snapshot_data = None
        self._settings = getattr(parent, 'settings', None)
        if self._settings is None:
            self._settings = QSettings('Summit', 'FormConverter')

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(10)

        # Header: title plus one short line of context.
        heading = QLabel("Dependencies & Python runtime")
        heading.setObjectName("dependencyTitle")
        heading_font = heading.font()
        heading_font.setPointSize(24)
        heading_font.setBold(True)
        heading.setFont(heading_font)
        # The main window stylesheet sets a font on every QWidget; a local
        # stylesheet is needed so that it cannot flatten the title's size.
        heading.setStyleSheet("font-size: 24pt; font-weight: 700;")
        heading.setWordWrap(True)
        layout.addWidget(heading)
        explanation = QLabel(
            "Python packages install into an isolated venv; your system Python is never modified. "
            "Hover over a status for its full path."
        )
        explanation.setWordWrap(True)
        explanation.setEnabled(False)  # muted secondary text in every theme
        layout.addWidget(explanation)

        # Package actions sit directly above the table they act on.
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.setToolTip("Rescan interpreters and native tools.")
        self.python_button = QPushButton("Install Python packages")
        self.python_button.setToolTip("Install application packages and optional OCRmyPDF into the managed venv only.")
        self.native_button = QPushButton("Install selected native tools")
        self.native_button.setToolTip("Select one or more native-tool rows in the table first.")
        self.florence_model_button = QPushButton("Download Florence-2 model")
        self.florence_model_button.setToolTip(
            "Optional local AI: download the pinned Florence-2-base checkpoint (about 470 MB) "
            "and verify every file. OCR itself stays offline.")
        self.florence_folder_button = QPushButton('Choose model folder…')
        self.florence_folder_button.setToolTip('Use an existing local Florence-2 checkpoint instead of the detected model.')
        for button in (self.refresh_button, self.python_button, self.native_button):
            button.ensurePolished()
            button.setMinimumWidth(button.sizeHint().width() + 24)
            buttons.addWidget(button)
        buttons.addStretch()
        layout.addLayout(buttons)
        florence_actions = QHBoxLayout()
        for button in (self.florence_model_button, self.florence_folder_button):
            florence_actions.addWidget(button)
        florence_actions.addStretch()
        layout.addLayout(florence_actions)

        self.status = QLabel("Waiting to refresh…")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        self.splitter = QSplitter(Qt.Orientation.Vertical)
        self.splitter.setChildrenCollapsible(False)
        layout.addWidget(self.splitter, 1)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels([
            "Dependency", "System / external", "Managed venv", "Install",
        ])
        self.table.setColumnWidth(0, 330)
        self.table.setColumnWidth(1, 220)
        self.table.setColumnWidth(2, 220)
        self.table.setColumnWidth(3, 110)
        self.florence_install_buttons = {}

        # Runtime choice: one button above each runtime's column; the chosen one is green.
        self.use_system = QPushButton()
        self.use_managed = QPushButton()
        for button, other in ((self.use_system, self.use_managed), (self.use_managed, self.use_system)):
            button.setCheckable(True)
            button.setStyleSheet(_CHOICE_STYLE)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            # Exactly one is always chosen: the other button mirrors this one.
            button.toggled.connect(lambda checked, other=other: other.setChecked(not checked))
            # Clicking the already-chosen button keeps it chosen.
            button.clicked.connect(lambda _=False, button=button: button.setChecked(True))
        self.use_system.setAccessibleName("Use system libraries")
        self.use_managed.setAccessibleName("Use virtual environment")
        from runtime_bootstrap import read_selection
        runtime_choice = read_selection()
        if runtime_choice is None:
            runtime_choice = QSettings("Summit", "FormConverter").value("use_managed_venv", False, type=bool)
        (self.use_managed if runtime_choice else self.use_system).setChecked(True)
        self.runtime_buttons = _ColumnButtons(self.table, {1: self.use_system, 2: self.use_managed})
        table_panel = QWidget()
        table_layout = QVBoxLayout(table_panel)
        table_layout.setContentsMargins(0, 0, 0, 0)
        table_layout.setSpacing(2)
        table_layout.addWidget(self.runtime_buttons)
        table_layout.addWidget(self.table)

        self.table.setToolTip(
            "Package locations do not guarantee package-manager ownership. OCR also needs native tools.")
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setMinimumSectionSize(150)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(34)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.table.setMinimumHeight(180)
        self.table.setAccessibleName("Dependency availability by Python runtime")
        self.splitter.addWidget(table_panel)
        self._populate({})

        log_panel = QWidget()
        log_layout = QVBoxLayout(log_panel)
        log_layout.setContentsMargins(0, 8, 0, 0)
        log_toolbar = QHBoxLayout()
        log_title = QLabel("Activity log")
        log_font = log_title.font()
        log_font.setBold(True)
        log_title.setFont(log_font)
        log_toolbar.addWidget(log_title)
        log_toolbar.addStretch()
        self.copy_log_button = QPushButton("Copy log")
        self.copy_log_button.setToolTip("Copy the entire visible log to the clipboard.")
        self.clear_log_button = QPushButton("Clear log")
        self.clear_log_button.setToolTip("Clear displayed log messages. This does not cancel work or delete files.")
        log_toolbar.addWidget(self.copy_log_button)
        log_toolbar.addWidget(self.clear_log_button)
        log_layout.addLayout(log_toolbar)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(2000)
        self.log.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.log.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.log.setPlaceholderText("Scan progress and installation output appear here.")
        self.log.setAccessibleName("Dependency activity log")
        log_layout.addWidget(self.log)
        self.splitter.addWidget(log_panel)
        self.splitter.setStretchFactor(0, 3)
        self.splitter.setStretchFactor(1, 2)
        self.splitter.setSizes([340, 200])

        # Footer: apply the chosen runtime on the left, Close on the right.
        separator = QFrame()
        separator.setFrameShape(QFrame.Shape.HLine)
        separator.setFrameShadow(QFrame.Shadow.Sunken)
        layout.addWidget(separator)
        self.apply_button = QPushButton()
        self.use_managed.toggled.connect(self._update_runtime_button)
        self._update_runtime_button()
        self.runtime_label = QLabel(f"Running: {sys.executable}")
        self.runtime_label.setTextFormat(Qt.TextFormat.PlainText)
        self.runtime_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.runtime_label.setToolTip(sys.executable)
        # A long interpreter path must never widen the dialog; let it clip.
        self.runtime_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.close_button = QPushButton("Close")
        self.close_button.setDefault(True)
        runtime_actions = QHBoxLayout()
        runtime_actions.setSpacing(8)
        runtime_actions.addWidget(self.apply_button)
        runtime_actions.addSpacing(12)
        runtime_actions.addWidget(self.runtime_label, 1)
        runtime_actions.addWidget(self.close_button)
        layout.addLayout(runtime_actions)

        from appinfo import manages_python, update_hint
        self._manages_python = manages_python()
        if not self._manages_python:
            # Packaged builds own their Python libraries; only native tools apply.
            for widget in (self.runtime_buttons, self.python_button, self.apply_button):
                widget.hide()
            explanation.setText(update_hint() + ' Select native-tool rows to install OCR tools.')
            self.table.setHorizontalHeaderLabels(["Dependency", "This installation", "", ""])
            self.table.setColumnHidden(2, True)
            self.table.setColumnHidden(3, True)
        self._set_runtime_paths("Checking…", "Checking…")

        self.copy_log_button.clicked.connect(self._copy_log)
        self.clear_log_button.clicked.connect(self.log.clear)
        self.log.textChanged.connect(self._update_log_buttons)
        self._update_log_buttons()
        self.refresh_button.clicked.connect(self.refresh)
        self.python_button.clicked.connect(self._install_python)
        self.native_button.clicked.connect(self._prepare_native)
        self.florence_model_button.clicked.connect(self._install_florence_model)
        self.florence_folder_button.clicked.connect(self._choose_florence_folder)
        self.apply_button.clicked.connect(self._apply_runtime)
        self.close_button.clicked.connect(self.reject)
        QTimer.singleShot(0, self.refresh)

    def _set_runtime_paths(self, system_python, managed_python):
        """Interpreter paths live on the column headers instead of a separate panel."""
        for column, path in ((1, system_python), (2, managed_python)):
            header = self.table.horizontalHeaderItem(column)
            if header is not None:
                header.setToolTip(path)
        hint = "\nChoose, then click Apply … and restart below."
        self.use_system.setToolTip(f"Use the libraries installed for {system_python}.\n"
                                   "You install missing libraries yourself." + hint)
        self.use_managed.setToolTip(f"Use Summit's own virtual environment: {managed_python}" + hint)

    def _update_runtime_button(self):
        managed = self.use_managed.isChecked()
        self.use_system.setText("✓ System libraries" if not managed else "Use system libraries")
        self.use_managed.setText("✓ Virtual environment" if managed else "Use virtual environment")
        self.apply_button.setText("Apply venv and restart" if managed else "Apply system Python and restart")
        self.apply_button.ensurePolished()
        self.apply_button.setMinimumWidth(self.apply_button.sizeHint().width() + 24)
        self.apply_button.setToolTip(
            "Validate and switch to Summit's managed venv."
            if managed else "Validate and switch to the base/system Python, not the managed venv.")

    def _copy_log(self):
        QApplication.clipboard().setText(self.log.toPlainText())

    def _update_log_buttons(self):
        has_log = not self.log.document().isEmpty()
        self.copy_log_button.setEnabled(has_log)
        self.clear_log_button.setEnabled(has_log)

    def _status_item(self, status, native=False):
        text = str(status)
        lowered = text.lower()
        if lowered.startswith("read error:"):
            display, icon = "Scan error — see log", QStyle.StandardPixmap.SP_MessageBoxCritical
        elif lowered.startswith("missing"):
            display, icon = text.partition(":")[0], QStyle.StandardPixmap.SP_MessageBoxWarning
        elif native:
            display, icon = "Installed", QStyle.StandardPixmap.SP_DialogApplyButton
        else:
            summary = text.partition(" — ")[0]
            display = "Available (Qt PDF)" if summary.startswith("Qt PDF bindings") else summary
            icon = QStyle.StandardPixmap.SP_DialogApplyButton
        item = QTableWidgetItem(self.style().standardIcon(icon), display)
        item.setToolTip(text)
        item.setData(Qt.ItemDataRole.AccessibleTextRole, text)
        return item

    FLORENCE_MODEL_ROW = 'florence-model'

    def _populate(self, data, model=None):
        florence = manager.FLORENCE_PACKAGES
        first_florence = len(manager.PYTHON_PACKAGES) + len(manager.NATIVE_TOOLS)
        self.table.setRowCount(first_florence + len(florence) + 1)
        for row, (distribution, requirement) in enumerate(manager.PYTHON_PACKAGES):
            optional = distribution.lower().replace('_', '-') in ('ocrmypdf', 'camelot-py')
            name = distribution + (' (optional OCR)' if distribution == 'ocrmypdf' else ' (optional engine)' if optional else '')
            item = QTableWidgetItem(name)
            item.setToolTip(requirement)
            self.table.setItem(row, 0, item)
            for column, key in ((1, "system"), (2, "venv")):
                status = data.get(key, {}).get(distribution, "Missing")
                self.table.setItem(row, column, self._status_item(status))
        for row, tool in enumerate(manager.NATIVE_TOOLS, len(manager.PYTHON_PACKAGES)):
            item = QTableWidgetItem(tool)
            item.setData(Qt.ItemDataRole.UserRole, tool)
            item.setToolTip("Native OCR tool. Select this row, then choose Install selected native tools.")
            self.table.setItem(row, 0, item)
            self.table.setItem(row, 1, self._status_item(data.get("tools", {}).get(tool, "Missing"), native=True))
            system_only = QTableWidgetItem("System tool only")
            system_only.setToolTip("Native executables are shared by Python runtimes, not installed as venv packages.")
            self.table.setItem(row, 2, system_only)
        # Optional local AI rows come last so the core dependency rows keep their order.
        self.florence_install_buttons = {}
        for row, (distribution, requirement) in enumerate(florence, first_florence):
            item = QTableWidgetItem(f'{distribution} (optional local AI)')
            item.setToolTip(f'{requirement}. Needed only for experimental Florence-2 OCR.')
            self.table.setItem(row, 0, item)
            self.table.setItem(row, 1, self._status_item(data.get("system", {}).get(distribution, "Missing")))
            self.table.setItem(row, 2, self._status_item(data.get("venv", {}).get(distribution, "Missing")))
            installed = str(data.get('venv', {}).get(distribution, 'Missing'))
            is_missing = installed.lower().startswith(('missing', 'not installed', 'read error', 'unknown'))
            action = QPushButton('Install' if is_missing else 'Installed')
            action.setToolTip(f'Install {distribution} into Summit’s managed venv only. Optional Florence-2 OCR dependency.')
            action.setEnabled(is_missing)
            action.clicked.connect(lambda _=False, package=distribution: self._install_florence_package(package))
            self.table.setCellWidget(row, 3, action)
            self.florence_install_buttons[distribution] = action
        row = first_florence + len(florence)
        item = QTableWidgetItem('Florence-2 model (optional local AI)')
        item.setData(Qt.ItemDataRole.UserRole + 1, self.FLORENCE_MODEL_ROW)
        item.setToolTip('Local checkpoint used by experimental Florence-2 OCR. Choose Download Florence-2 model.')
        self.table.setItem(row, 0, item)
        status = self._status_item(f'Installed — {model}' if model else 'Missing', native=True)
        self.table.setItem(row, 1, status)
        shared = QTableWidgetItem('Shared by both runtimes')
        shared.setToolTip('Model files are data, not Python packages; either runtime can use them.')
        self.table.setItem(row, 2, shared)

    def _busy(self, busy):
        for widget in (self.table, self.use_system, self.use_managed, self.refresh_button,
                       self.python_button, self.native_button, self.apply_button,
                       self.florence_model_button, self.florence_folder_button, self.close_button,
                       *self.florence_install_buttons.values()):
            widget.setEnabled(not busy)

    def _start(self, action, operation):
        if self._worker is not None:
            return
        self._action = action
        self._result = None
        self._error = None
        self._busy(True)
        self.status.setText("Working… Please wait; this dialog cannot close while work is active.")
        worker = _Worker(operation, self)
        self._worker = worker
        worker.log.connect(self.log.appendPlainText)
        if action in ("refresh", "runtime"):
            worker.log.connect(self.status.setText)
        worker.result.connect(self._receive_result)
        worker.failed.connect(self._receive_error)
        worker.finished.connect(self._finished)
        worker.start()

    def _receive_result(self, result):
        self._result = result

    def _receive_error(self, error):
        self._error = error
        self.log.appendPlainText(error)

    def _finished(self):
        worker = self._worker
        self._worker = None
        worker.deleteLater()
        self._busy(False)
        if self._error:
            self.status.setText("Operation failed — see the activity log for details.")
            self.status.setToolTip(self._error)
            if self._action != "native-command":
                # Do not present stale versions as a successful fresh scan.
                self._snapshot_data = None
                self._populate({})
                for row in range(self.table.rowCount()):
                    for column in (1, 2):
                        if column == 2 and len(manager.PYTHON_PACKAGES) <= row < (
                                len(manager.PYTHON_PACKAGES) + len(manager.NATIVE_TOOLS)):
                            continue
                        if self.table.item(row, 0).data(Qt.ItemDataRole.UserRole + 1) == self.FLORENCE_MODEL_ROW:
                            continue
                        self.table.setItem(row, column, self._status_item(f"Read error: {self._error}"))
            return
        if self._action == "disk-check":
            warnings = self._result
            if warnings:
                self.status.setText("Low disk space. Installation has not started.")
                answer = QMessageBox.warning(
                    self, "Low disk space",
                    "There may not be enough disk space to install dependencies.\n\n"
                    + "\n".join(warnings)
                    + "\n\nThese are estimates, not guaranteed requirements. If both paths share "
                    "a filesystem, their space is shared. Free space or clear old pip downloads "
                    "before retrying. Continue anyway?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if answer != QMessageBox.StandardButton.Yes:
                    self.log.appendPlainText("Installation cancelled due to low disk space.")
                    return
            self._begin_python_install()
            return
        if self._action == "native-command":
            self.status.setText("Native install command ready for confirmation.")
            command = self._result
            answer = QMessageBox.question(
                self, "Confirm native tool installation",
                "Install selected native tools using this exact command?\n\n"
                + shlex.join(command)
                + "\n\nThis may request administrator authorization in the installation process.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer == QMessageBox.StandardButton.Yes:
                self._start("install", lambda log: self._run_native(command, log))
            return
        self._snapshot_data = self._result
        from florenceocr import resolve_model_dir
        self._populate(self._result['scan'], resolve_model_dir(self._settings.value('florence_model_dir', '')))
        self._set_runtime_paths(self._result['system_python'], self._result['managed_python'])
        has_errors = any(str(value).startswith("Read error:")
                         for key in ("system", "venv")
                         for value in self._result["scan"].get(key, {}).values())
        self.status.setText("Refresh finished with interpreter errors. See the table and log."
                           if has_errors else "Refresh complete (metadata only). Imports are checked before switching runtime.")
        if self._action == "python-install":
            self.use_managed.setChecked(True)
            message = ("Packages are installed in the managed venv. ‘Virtual environment’ is now selected. "
                       "Choose ‘Apply venv and restart’ to validate and use it. "
                       "The runtime choice is not saved until you confirm the restart; system Python was not changed.")
            self.status.setText(message)
            self.log.appendPlainText(message)
        if self._action == "florence-runtime":
            self.use_managed.setChecked(True)
            message = ("Florence-2 libraries are installed in the managed venv. Choose ‘Apply venv "
                       "and restart’ so Summit can use them. Download the model too if it is missing.")
            self.status.setText(message)
            self.log.appendPlainText(message)
        if self._action == "florence-model":
            message = ("Florence-2 model is installed and verified. Enable it in Scan options → "
                       "OCR fallback, or choose Florence-2 as text recognition.")
            self.status.setText(message)
            self.log.appendPlainText(message)
        if self._action == "runtime":
            self._confirm_restart()

    def refresh(self):
        if not self._closing:
            self._start("refresh", _snapshot)

    def _install_python(self):
        self._start("disk-check", manager.install_space_warnings)

    def _begin_python_install(self):
        def install(log):
            log("Installing Python requirements into the managed venv only…")
            manager.install_python(log)
            return _snapshot(log)
        self._start("python-install", install)

    def _install_florence_package(self, distribution):
        package_label = 'PyTorch (CPU build)' if distribution == 'torch' else 'Transformers'
        details = ('This downloads about 1 GB and needs about 3 GB free. ' if distribution == 'torch'
                   else 'This installs into Summit’s managed venv only.')
        answer = QMessageBox.question(
            self, f'Install {package_label}?',
            f'Install {package_label} into Summit’s managed venv?\n\n{details}'
            'Your system Python is not changed. Florence-2 runs slowly on a CPU.',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return

        def install(log):
            manager.install_florence_package(distribution, log)
            return _snapshot(log)
        self._start('florence-package', install)

    def _install_florence_runtime(self):
        """Retain a combined install entry point for callers from older UI/tests."""
        answer = QMessageBox.question(
            self, "Install Florence-2 libraries?",
            "Install CPU PyTorch and Transformers into Summit's managed venv?\n\n"
            "This downloads about 1 GB and needs about 3 GB free. Your system Python is not changed. "
            "Florence-2 is experimental and slow on a CPU.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        def install(log):
            manager.install_florence_runtime(log)
            return _snapshot(log)
        self._start("florence-runtime", install)

    def _choose_florence_folder(self):
        import florenceocr
        start = florenceocr.resolve_model_dir(self._settings.value('florence_model_dir', ''))
        folder = QFileDialog.getExistingDirectory(
            self, 'Choose local Florence-2 model folder', start or str(Path.home()))
        if not folder:
            return
        if not florenceocr.is_model_dir(folder):
            QMessageBox.warning(self, 'Not a Florence-2 model folder',
                                'Choose a checkpoint folder containing config.json and safetensors weights.')
            return
        self._settings.setValue('florence_model_dir', str(Path(folder).resolve()))
        self.refresh()

    def _install_florence_model(self):
        import florenceocr
        answer = QMessageBox.question(
            self, "Download Florence-2 model?",
            "Download the pinned Florence-2-base checkpoint (about 470 MB) from Hugging Face?\n\n"
            f"It is saved to {florenceocr.managed_model_dir()} and every file is checksum-verified. "
            "Documents are never uploaded; OCR itself stays offline.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return

        def install(log):
            florenceocr.install_model(log)
            return _snapshot(log)
        self._start("florence-model", install)

    def _prepare_native(self):
        tools = []
        for index in self.table.selectionModel().selectedRows():
            tool = self.table.item(index.row(), 0).data(Qt.ItemDataRole.UserRole)
            if tool:
                tools.append(tool)
        if not tools:
            self.status.setText("Select one or more native-tool rows first (not Python packages).")
            return

        def prepare(log):
            command = manager.native_install_command(tools)
            if not command or not all(isinstance(part, str) for part in command):
                raise RuntimeError("No valid native installation command was returned.")
            return command
        self._start("native-command", prepare)

    @staticmethod
    def _run_native(command, log):
        log("Running: " + shlex.join(command))
        manager.run_command(command, log)
        return _snapshot(log)

    def _apply_runtime(self):
        self._runtime_choice = self.use_managed.isChecked()

        def check(log):
            snapshot = _snapshot(log)
            key = "venv" if self._runtime_choice else "system"
            executable = snapshot["managed_python" if self._runtime_choice else "system_python"]
            if not executable or not shutil.which(executable):
                raise RuntimeError(f"Runtime interpreter is unavailable: {executable}")
            runtime_name = "managed venv" if self._runtime_choice else "system Python"
            log(f"Checking {runtime_name} runtime imports: {executable} (15-second limit)…")
            statuses = manager.probe(executable, validate=True)
            snapshot["scan"][key] = statuses
            unavailable = []
            for distribution, _ in manager.PYTHON_PACKAGES:
                if distribution.lower().replace('_', '-') in ('ocrmypdf', 'camelot-py'):
                    continue  # Core extraction uses pdfplumber; OCR/native tools are optional.
                status = str(statuses.get(distribution, "Missing")).strip()
                if not status or status.lower().startswith(("missing", "error", "read error")):
                    unavailable.append(distribution)
                    log(f"{distribution}: {status or 'No status returned by runtime probe'}")
            if unavailable:
                details = "\n".join(f"{name}: {statuses.get(name, 'Missing')}" for name in unavailable)
                hint = (" Repair the managed venv with ‘Install Python packages’."
                        if self._runtime_choice else
                        " Packages installed into the managed venv are not available to system Python. "
                        "Click ‘Use virtual environment’ above the table, then ‘Apply venv and restart’ to use those packages.")
                raise RuntimeError(
                    f"Selected {runtime_name} ({executable}) is not ready. Missing/unreadable: "
                    + ", ".join(unavailable) + "." + hint + "\n\nImport details:\n" + details)
            return snapshot
        self._start("runtime", check)

    def _confirm_restart(self):
        executable = self._snapshot_data[
            "managed_python" if self._runtime_choice else "system_python"
        ]
        if QMessageBox.question(
            self, "Apply runtime and restart",
            f"The selected runtime is ready:\n{executable}\n\n"
            "Restart using this Python runtime? You will be asked to save any unsaved work before proceeding.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            self.status.setText("Restart cancelled; runtime preference was not changed.")
            return
        try:
            owner = self.parentWidget()
            if owner is not None and hasattr(owner, 'restart_with_runtime'):
                if not owner.restart_with_runtime(self._runtime_choice):
                    self.status.setText('Restart postponed or cancelled; runtime preference was not changed.')
                    return
            else:
                # Startup recovery has no document window or unsaved session.
                manager.activate_venv(self._runtime_choice)
                manager.restart_app()
        except Exception as exc:
            self.status.setText(f"Could not apply runtime / restart: {exc}")
            self.log.appendPlainText(self.status.text())

    def done(self, result):
        if self._worker is None:
            self._closing = True
            super().done(result)

    def closeEvent(self, event: QCloseEvent):
        if self._worker is not None:
            event.ignore()
        else:
            self._closing = True
            super().closeEvent(event)
