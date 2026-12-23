"""Qt-free runtime selection. Settings changes take effect on the next launch."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile

_REDIRECT_MARKER = 'SUMMIT_RUNTIME_REDIRECT'


def debug(message):
    """Trace runtime decisions to stderr when started with --debug (SUMMIT_DEBUG=1)."""
    if os.environ.get('SUMMIT_DEBUG'):
        print(f'[summit] {message}', file=sys.stderr, flush=True)


def settings_path():
    if os.name == 'nt':
        root = Path(os.environ.get('LOCALAPPDATA') or os.environ.get('APPDATA')
                    or Path.home() / 'AppData' / 'Local')
    else:
        root = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config')
    return root / 'Summit' / 'runtime.json'


def read_selection():
    """Return True/False, or None for an unconfigured/unreadable store."""
    try:
        value = json.loads(settings_path().read_text(encoding='utf-8'))['use_managed_venv']
        return value if isinstance(value, bool) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save_selection(enabled):
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                         prefix='.runtime-', delete=False) as stream:
            temporary = stream.name
            json.dump({'use_managed_venv': bool(enabled)}, stream)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)


def venv_directory():
    root = (Path(os.environ.get('LOCALAPPDATA') or os.environ.get('APPDATA')
                 or Path.home() / 'AppData' / 'Local') if os.name == 'nt'
            else Path(os.environ.get('XDG_DATA_HOME') or Path.home() / '.local' / 'share'))
    return root / 'Summit' / 'runtime'


def venv_python():
    return venv_directory() / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')


def system_python():
    return str(getattr(sys, '_base_executable', None) or sys.executable)


def selected_python():
    enabled = read_selection()
    return str(venv_python()) if enabled is True else system_python() if enabled is False else sys.executable


def migrate_qsettings(settings):
    """Copy the legacy flag after Qt is available; never switch the live runtime.

    The caller supplies QSettings('Summit', 'FormConverter'). JSON is authoritative.
    """
    if read_selection() is None and settings.contains('use_managed_venv'):
        save_selection(settings.value('use_managed_venv', False, type=bool))


def bootstrap(entry_point, keep_process=False):
    """Redirect before importing Qt; return a recovery diagnostic on failure.

    The redirect replaces this process (exec). Windows has no exec: there it starts a
    new process and ends this one, which a program waiting on this process (an MCP
    client, a script) takes for an exit. With ``keep_process`` (the CLI commands), the
    selected runtime runs as a child on the same standard handles instead, and this
    process exits with its status."""
    from appinfo import manages_python
    if not manages_python():
        # Bundled (installer) and distro-packaged builds ship their own runtime.
        os.environ.pop(_REDIRECT_MARKER, None)
        return None
    enabled = read_selection()
    interpreter = selected_python()
    prior = os.environ.pop(_REDIRECT_MARKER, None)
    if enabled is None:
        return None
    target = str(venv_directory().resolve()) if enabled else 'system'
    # Resolving python symlinks loses venv identity. The running prefix is truth.
    in_target = (Path(sys.prefix).resolve() == venv_directory().resolve() if enabled
                 else sys.prefix == sys.base_prefix)
    if not Path(interpreter).is_file():
        return f'The selected Python runtime is missing: {interpreter}. Reinstall it or choose the system runtime.'
    debug(f'Running {sys.executable} (prefix {sys.prefix}); selected {interpreter}')
    if in_target:
        return None
    if prior == target:
        return f'The selected Python runtime did not activate: {interpreter}. Choose another runtime in Dependencies.'
    debug(f'Restarting with the selected runtime: {interpreter}')
    command = [interpreter, str(Path(entry_point).absolute()), *sys.argv[1:]]
    environment = {**os.environ, _REDIRECT_MARKER: target}
    if keep_process and os.name == 'nt':
        import subprocess
        try:
            status = subprocess.call(command, env=environment)
        except OSError as exc:
            return f'Cannot start the selected Python runtime {interpreter}: {exc}. Choose another runtime in Dependencies.'
        raise SystemExit(status)
    try:
        os.execve(interpreter, command, environment)
    except OSError as exc:
        return f'Cannot start the selected Python runtime {interpreter}: {exc}. Choose another runtime in Dependencies.'
    return None
