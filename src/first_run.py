"""First start: choose system Python libraries or a managed virtual environment.

Qt-free at import time, so Summit can still ask in the terminal when the Python
that launched it has no PyQt6 at all.
"""
from __future__ import annotations

import sys

import runtime_bootstrap
from runtime_bootstrap import debug

SYSTEM, VENV = 'system', 'venv'

VENV_TITLE = 'Virtual environment'
VENV_TEXT = ('All packages will be installed automatically in a local virtual environment '
             'that only Summit uses. Your system Python is not changed.')
VENV_DETAIL = 'Needs an internet connection and about 2 GB of disk space.'
SYSTEM_TITLE = 'System libraries'
SYSTEM_TEXT = ('Use the Python libraries already installed on this computer. You will need to '
               'install the required libraries yourself, with your package manager or pip.')


def required_packages():
    import dependency_manager as manager
    return [name for name, _ in manager.PYTHON_PACKAGES]


def needed(force=False):
    """True when the runtime choice should be asked before starting."""
    from appinfo import install_kind, manages_python
    if not manages_python():
        if force:
            debug(f'--first-run ignored: this {install_kind()} install ships its own Python libraries.')
        return False
    selection = runtime_bootstrap.read_selection()
    label = {True: 'virtual environment', False: 'system libraries', None: 'none yet'}[selection]
    debug(f'Runtime choice on disk: {label} ({runtime_bootstrap.settings_path()})')
    return force or selection is None


def save(choice):
    runtime_bootstrap.save_selection(choice == VENV)
    debug(f'Saved runtime choice: {choice}')


def missing_system_packages():
    """Package names the system interpreter lacks (metadata scan, no imports)."""
    import dependency_manager as manager
    status = manager.probe(manager.system_python())
    return [name for name, value in status.items() if str(value).startswith(('Missing', 'Read error'))]


def choose(force=False):
    """Ask, persist, and return SYSTEM or VENV; None means the user quit."""
    try:
        from PyQt6.QtCore import QSettings
        from PyQt6.QtWidgets import QApplication  # noqa: F401 - availability check
    except ImportError as exc:
        debug(f'Qt is not available in {sys.executable} ({exc}); asking in the terminal.')
        return choose_in_terminal()
    if not force:
        # Older versions stored the choice in QSettings; honour it silently.
        try:
            runtime_bootstrap.migrate_qsettings(QSettings('Summit', 'FormConverter'))
        except OSError as exc:
            debug(f'Could not migrate the old runtime setting: {exc}')
        migrated = runtime_bootstrap.read_selection()
        if migrated is not None:
            return VENV if migrated else SYSTEM
    from first_run_dialog import run_dialog
    return run_dialog()


def choose_in_terminal():
    print('\nSummit Form Converter: first start\n'
          '\nHow should Summit get its Python libraries?\n'
          f'\n  1) {VENV_TITLE} (recommended)\n     {VENV_TEXT}\n     {VENV_DETAIL}\n'
          f'\n  2) {SYSTEM_TITLE}\n     {SYSTEM_TEXT}\n'
          f'     Required: {", ".join(required_packages())}\n')
    if sys.stdin is None or not sys.stdin.isatty():
        print('No terminal is available to answer. Start Summit from a terminal with run.sh '
              '(or run.bat on Windows) to choose.', file=sys.stderr)
        return None
    while True:
        try:
            answer = input('Choose 1 or 2 (q to quit): ').strip().lower()
        except EOFError:
            return None
        if answer in ('q', 'quit'):
            return None
        if answer == '2':
            save(SYSTEM)
            return SYSTEM
        if answer == '1':
            return _install_in_terminal()


def _install_in_terminal():
    import dependency_manager as manager
    warnings = manager.install_space_warnings(print)
    if warnings and input('Disk space may be too low. Continue anyway? [y/N] ').strip().lower() != 'y':
        return None
    try:
        manager.install_python(print)
    except Exception as exc:
        print(f'\nInstallation failed: {exc}\nNo runtime choice was saved.', file=sys.stderr)
        return None
    save(VENV)
    return VENV
