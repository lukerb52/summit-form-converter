"""Summit Form Converter application entry point."""

import os
import sys

# An editable pipx install only maps the modules that existed when it was installed,
# so a newly added module (e.g. datastudio.py) would be missing until a reinstall.
# Always look next to this file first; for a normal install that's site-packages,
# where every module already lives, so this is harmless there.
_HERE = os.path.dirname(os.path.realpath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)


def _check_single_pyqt6() -> None:
    """Refuse to start if PyQt6 modules come from two different installations.

    A pipx/venv PyQt6 wheel ships QtCore/QtWidgets but not QtPdf; with
    --system-site-packages Python then picks QtPdf from pacman's python-pyqt6,
    which is linked against a different Qt build. Mixing them segfaults inside
    QPdfView, so fail early with instructions instead.
    """
    import PyQt6.QtCore
    try:
        import PyQt6.QtPdf
    except ImportError:
        return  # gui.py reports missing PDF support itself
    core_dir = os.path.dirname(os.path.realpath(PyQt6.QtCore.__file__))
    pdf_dir = os.path.dirname(os.path.realpath(PyQt6.QtPdf.__file__))
    if core_dir != pdf_dir:
        sys.exit(
            "Summit Form Converter: two different PyQt6 installations are loaded:\n"
            f"  QtCore: {core_dir}\n"
            f"  QtPdf:  {pdf_dir}\n"
            "They use different Qt builds and will crash. Remove the bundled copy so\n"
            "pacman's python-pyqt6 is used for everything:\n"
            "  pipx runpip summit-form-converter uninstall -y PyQt6 PyQt6-Qt6 PyQt6-sip"
        )


def _runtime_report() -> str:
    """Which Python is running and which one was selected, for startup errors."""
    import appinfo
    from runtime_bootstrap import read_selection, settings_path, venv_python
    if not appinfo.manages_python():
        choice = f"not used ({appinfo.install_kind()} install ships its own Python libraries)"
    else:
        choice = {True: f"managed venv ({venv_python()})", False: "system Python",
                  None: "not set (using the Python that launched Summit)"}[read_selection()]
    return (f"Running Python: {sys.executable}\n"
            f"Runtime choice: {choice}\n"
            f"Choice file: {settings_path()}")


def _show_startup_error(message: str) -> None:
    """Report a failure that happens before Qt can show anything.

    The Windows installer build has no console: sys.stderr is None there, so
    print() would drop the message. It gets a native message box instead.
    """
    if sys.stderr is not None:
        print(message, file=sys.stderr)
    if sys.stderr is None or getattr(sys, 'frozen', False):
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, message, 'Summit Form Converter', 0x10)  # MB_ICONERROR
        except (ImportError, AttributeError, OSError):
            pass  # Not Windows: stderr is all there is.


def _missing_windows_library() -> str:
    """Explain a Qt load failure caused by a Windows library Qt links to."""
    try:
        import ctypes
        ctypes.WinDLL('icuuc.dll')
    except AttributeError:
        return ''  # Not Windows.
    except OSError:
        return ("\n\nQt needs Windows' ICU library (icuuc.dll), which this system lacks. "
                "Windows has it since Windows 10 version 1703, and Wine since version 11.5 "
                "(Proton does not have it). On Linux, use Summit's Linux build instead.")
    return ''


USAGE = """\
Usage: summit-form-converter [OPTIONS] [FILE]
       summit-form-converter convert IN… --out DIR [OPTIONS]
       summit-form-converter tool NAME [--args JSON] [OPTIONS]
       summit-form-converter tools
       summit-form-converter mcp [--root DIR]… [OPTIONS]

Open FILE (.pdf, .csv or .summitfc) if given.

convert, tool, tools and mcp (the MCP server for agent apps) run without a
window; see --help after each, and AUTOMATION.md. On Windows use summit-cli.exe
for them.

Options:
  --first-run   Show the first-start runtime choice again (system libraries or
                virtual environment), as if Summit had never been started.
  --debug       Print startup and runtime decisions to the terminal.
  -h, --help    Show this help and exit.
"""

# Commands that run without a window (automation_cli), dispatched before Qt starts.
CLI_COMMANDS = ('convert', 'tool', 'tools', 'mcp', 'agent')


def _run_cli(argv):
    """Run a CLI command in the selected Python runtime, never showing a window."""
    from runtime_bootstrap import bootstrap
    # May restart in the managed venv with the same arguments, in this same process (an
    # MCP client or a script waits on it), or on Windows as a child that it waits for.
    diagnostic = bootstrap(__file__, keep_process=True)
    if diagnostic:
        print(diagnostic, file=sys.stderr)
        return 1
    from dependency_manager import configure_tool_path
    configure_tool_path()
    import automation_cli
    return automation_cli.main(argv)


def cli() -> int:
    """Console entry point (summit-cli): the CLI commands only."""
    if len(sys.argv) < 2 or sys.argv[1] not in CLI_COMMANDS:
        import automation_cli
        return automation_cli.main(sys.argv[1:] or ['--help'])
    return _run_cli(sys.argv[1:])


def _startup_options():
    """Remove launcher options from sys.argv so a runtime restart never repeats them."""
    options = set()
    for flag in ('--first-run', '--debug', '--help', '-h'):
        while flag in sys.argv[1:]:
            sys.argv.remove(flag)
            options.add('--help' if flag == '-h' else flag)
    return options


def main() -> int:
    # Frozen (installer) builds re-run this executable as the extraction worker.
    if len(sys.argv) > 1 and sys.argv[1] == '--summit-extract-worker':
        from dependency_manager import configure_tool_path
        configure_tool_path()
        from pdftotable import worker_main
        return worker_main(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] == '--summit-selftest':
        from frozen_selftest import run
        return run()
    if len(sys.argv) > 1 and sys.argv[1] in CLI_COMMANDS:
        return _run_cli(sys.argv[1:])
    options = _startup_options()
    if '--help' in options:
        print(USAGE)
        return 0
    if '--debug' in options:
        os.environ['SUMMIT_DEBUG'] = '1'  # inherited by a runtime restart
        import faulthandler
        faulthandler.enable()
    from runtime_bootstrap import bootstrap, debug, migrate_qsettings
    debug(f'Starting {__file__} with {sys.executable}')
    import first_run
    if first_run.needed(force='--first-run' in options):
        choice = first_run.choose(force='--first-run' in options)
        if choice is None:
            debug('First start cancelled; no runtime choice saved.')
            return 1
    diagnostic = bootstrap(__file__)
    try:
        from PyQt6.QtCore import Qt, QSettings
        from PyQt6.QtWidgets import QApplication, QMessageBox
    except ImportError as exc:
        import appinfo
        if diagnostic:
            message = diagnostic
        elif appinfo.manages_python():
            message = f'Cannot load Qt in this runtime: {exc}. Install dependencies or repair Summit/runtime.json.'
        else:
            message = f'Summit could not load its Qt libraries:\n{exc}'
        _show_startup_error(message + _missing_windows_library())
        return 1
    from dependency_manager import configure_tool_path
    try:
        migrate_qsettings(QSettings('Summit', 'FormConverter'))
    except OSError as exc:
        print(f'Could not migrate runtime settings: {exc}', file=sys.stderr)
    configure_tool_path()
    if QApplication.instance() is None:
        QApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
        )
    app = QApplication.instance() or QApplication(sys.argv)  # the first-start window may have made one
    app.setApplicationName("Summit Form Converter")
    app.setApplicationDisplayName("Summit Form Converter")
    app.setOrganizationName("Summit")
    import appinfo
    app.setApplicationVersion(appinfo.__version__)
    app.setDesktopFileName(appinfo.APP_ID)
    from PyQt6.QtGui import QIcon
    icon = appinfo.bundle_root() / 'summit-form-converter.png'
    if icon.is_file():
        app.setWindowIcon(QIcon(str(icon)))
    elif QIcon.hasThemeIcon(appinfo.APP_ID):
        app.setWindowIcon(QIcon.fromTheme(appinfo.APP_ID))
    try:
        if diagnostic:
            raise ImportError(diagnostic)
        _check_single_pyqt6()
        from gui import MainWindow
    except (ImportError, SystemExit) as exc:
        debug(f'Startup failed: {exc}')
        message = f"{exc}\n\n{_runtime_report()}"
        from runtime_bootstrap import read_selection
        if read_selection() is False:
            message += ("\n\nYou chose system libraries, so install the missing ones yourself, "
                        "or switch to the virtual environment in the next window.")
        from dependency_dialog import DependencyDialog
        QMessageBox.warning(None, "Dependencies need attention", message)
        dialog = DependencyDialog()
        dialog.show()
        return app.exec()
    window = MainWindow("Summit Form Converter")
    window.show()
    # Files passed by the desktop ("Open with", double-click, drag onto the icon).
    from PyQt6.QtCore import QTimer
    documents = [arg for arg in app.arguments()[1:]
                 if not arg.startswith('-') and os.path.isfile(arg)
                 and arg.lower().endswith(('.pdf', '.csv', '.summitfc'))]
    if documents:
        QTimer.singleShot(0, lambda: window.open_path(os.path.abspath(documents[0])))
    return app.exec()


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    raise SystemExit(main())

