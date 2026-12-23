"""First-start window: two large choices for where Summit's Python libraries come from."""
from __future__ import annotations

import sys

from PyQt6.QtCore import QThread, Qt, pyqtSignal
from PyQt6.QtGui import QCloseEvent, QFontDatabase
from PyQt6.QtWidgets import (
    QApplication, QDialog, QHBoxLayout, QLabel, QMessageBox, QPlainTextEdit,
    QProgressBar, QPushButton, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget,
)

import first_run
from runtime_bootstrap import debug


class _Installer(QThread):
    log = pyqtSignal(str)
    failed = pyqtSignal(str)

    def run(self):
        import dependency_manager as manager
        try:
            manager.install_python(self.log.emit)
        except Exception as exc:
            self.failed.emit(f'{type(exc).__name__}: {exc}')


class ChoiceButton(QPushButton):
    """A large button holding a bold title, a wrapped explanation and a small note."""

    def __init__(self, title, text, note='', parent=None):
        super().__init__(parent)
        self.setAccessibleName(title)
        self.setAccessibleDescription(f'{text} {note}'.strip())
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumSize(260, 190)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(10)
        self.title = QLabel(title)
        font = self.title.font()
        font.setPointSizeF(max(font.pointSizeF(), 10) * 1.5)
        font.setBold(True)
        self.title.setFont(font)
        layout.addWidget(self.title)
        self.text = QLabel(text)
        layout.addWidget(self.text)
        self.note = QLabel(note)
        self.note.setEnabled(False)  # muted in every theme
        self.note.setVisible(bool(note))
        layout.addWidget(self.note)
        layout.addStretch()
        for label in (self.title, self.text, self.note):
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.PlainText)
            # Let clicks reach the button underneath.
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)


class FirstRunDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Welcome to Summit Form Converter')
        self.choice = None
        self._installer = None
        self.resize(720, 460)
        self.pages = QStackedWidget()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 22, 24, 18)
        outer.addWidget(self.pages)
        self.pages.addWidget(self._choice_page())
        self.pages.addWidget(self._install_page())

    # Page 1: the two choices --------------------------------------------------
    def _choice_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)
        heading = QLabel('How should Summit get its Python libraries?')
        font = heading.font()
        font.setPointSizeF(max(font.pointSizeF(), 10) * 1.6)
        font.setBold(True)
        heading.setFont(font)
        heading.setWordWrap(True)
        layout.addWidget(heading)
        hint = QLabel('You can change this later in Preferences › Dependencies and Python runtime.')
        hint.setWordWrap(True)
        hint.setEnabled(False)
        layout.addWidget(hint)

        buttons = QHBoxLayout()
        buttons.setSpacing(16)
        self.venv_button = ChoiceButton(first_run.VENV_TITLE + ' (recommended)',
                                        first_run.VENV_TEXT, first_run.VENV_DETAIL)
        self.system_button = ChoiceButton(first_run.SYSTEM_TITLE, first_run.SYSTEM_TEXT,
                                          'Required: ' + ', '.join(first_run.required_packages()))
        self.venv_button.setDefault(True)
        self.venv_button.clicked.connect(self._choose_venv)
        self.system_button.clicked.connect(self._choose_system)
        buttons.addWidget(self.venv_button)
        buttons.addWidget(self.system_button)
        layout.addLayout(buttons, 1)

        footer = QHBoxLayout()
        footer.addStretch()
        quit_button = QPushButton('Quit')
        quit_button.clicked.connect(self.reject)
        footer.addWidget(quit_button)
        layout.addLayout(footer)
        return page

    # Page 2: venv installation progress ---------------------------------------
    def _install_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        heading = QLabel('Setting up the virtual environment')
        font = heading.font()
        font.setPointSizeF(max(font.pointSizeF(), 10) * 1.4)
        font.setBold(True)
        heading.setFont(font)
        layout.addWidget(heading)
        self.install_status = QLabel()
        self.install_status.setWordWrap(True)
        self.install_status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.install_status)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        layout.addWidget(self.progress)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.log.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        layout.addWidget(self.log, 1)
        footer = QHBoxLayout()
        self.back_button = QPushButton('Back')
        self.back_button.clicked.connect(lambda: self.pages.setCurrentIndex(0))
        self.retry_button = QPushButton('Retry')
        self.retry_button.clicked.connect(self._install)
        footer.addWidget(self.back_button)
        footer.addStretch()
        footer.addWidget(self.retry_button)
        layout.addLayout(footer)
        return page

    def _choose_system(self):
        debug('First start: system libraries chosen.')
        first_run.save(first_run.SYSTEM)
        self.choice = first_run.SYSTEM
        self.accept()

    def _choose_venv(self):
        import dependency_manager as manager
        warnings = manager.install_space_warnings(debug)
        if warnings and QMessageBox.warning(
                self, 'Low disk space',
                'There may not be enough disk space for the virtual environment.\n\n'
                + '\n'.join(warnings) + '\n\nContinue anyway?',
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        self.pages.setCurrentIndex(1)
        self._install()

    def _install(self):
        if self._installer is not None:
            return
        self.log.clear()
        self._set_installing(True)
        self.install_status.setText('Downloading and installing packages. This can take several minutes; '
                                    'Summit starts automatically when it is done.')
        self._error = None
        installer = _Installer(self)
        installer.log.connect(self._log)
        installer.failed.connect(self._failed)
        installer.finished.connect(self._installed)
        self._installer = installer
        installer.start()

    def _log(self, line):
        self.log.appendPlainText(line)
        debug(line)

    def _failed(self, error):
        self._error = error
        self._log(error)

    def _installed(self):
        self._installer.deleteLater()
        self._installer = None
        self._set_installing(False)
        if self._error:
            self.install_status.setText('Installation failed. Check your internet connection and disk space, '
                                        'then retry. Details are in the log below.')
            return
        first_run.save(first_run.VENV)
        self.choice = first_run.VENV
        self.accept()

    def _set_installing(self, busy):
        self.progress.setRange(0, 0 if busy else 1)
        self.progress.setVisible(busy)
        self.back_button.setEnabled(not busy)
        self.retry_button.setVisible(not busy)

    def reject(self):
        if self._installer is None:
            super().reject()

    def closeEvent(self, event: QCloseEvent):
        if self._installer is not None:
            event.ignore()
        else:
            super().closeEvent(event)


def run_dialog():
    """Show the first-start window; returns first_run.SYSTEM, VENV, or None."""
    app = QApplication.instance()
    if app is None:
        QApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
        app = QApplication(sys.argv)
        app.setApplicationName('Summit Form Converter')
        app.setOrganizationName('Summit')
    dialog = FirstRunDialog()
    dialog.exec()
    return dialog.choice
