"""Dependency discovery and isolated installation (no system pip mutations)."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

PYTHON_PACKAGES = (
    ('PyQt6', 'PyQt6>=6.6,<7'), ('PyQt6-Pdf', 'PyQt6-Pdf>=6.6,<7'),
    ('pandas', 'pandas>=2.1'),
    ('camelot-py', 'camelot-py>=0.11'), ('openpyxl', 'openpyxl>=3.1'),
    ('tabulate', 'tabulate>=0.9'), ('Jinja2', 'Jinja2>=3.1'),
    ('pdfplumber', 'pdfplumber>=0.11'), ('regex', 'regex>=2024.5.15'),
    ('ocrmypdf', 'ocrmypdf>=16'), ('PyMuPDF', 'PyMuPDF>=1.23'),
)
FLORENCE_PACKAGES = (('torch', 'torch>=2.2'), ('transformers', 'transformers>=4.57'))
NATIVE_TOOLS = ('tesseract', 'gs')


def is_dependency_error(error):
    """Recognize actionable dependency failures, including worker tracebacks.

    Do not treat ordinary missing documents, invalid PDFs, or extraction failures
    with generic installation advice as missing dependencies.
    """
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if isinstance(error, ImportError):
            return True
        if isinstance(error, FileNotFoundError):
            executable = Path(str(error.filename or '')).name.lower()
            if executable in {'ocrmypdf', 'ocrmypdf.exe', 'tesseract', 'tesseract.exe',
                              'gs', 'gs.exe', 'gswin64c', 'gswin64c.exe', 'pdflatex', 'pdflatex.exe'}:
                return True
        text = str(error).lower()
        if re.search(r"no module named\s+['\"]|missing optional dependency|cannot import name\s+['\"]", text):
            return True
        # Dependency/tool names must occur on the same line as a missing/broken
        # dependency marker; never use a bare 'install' recommendation as proof.
        names = r'\b(?:ocrmypdf|tesseract|ghostscript|gs|gswin64c|pdflatex|camelot|python-camelot|python-pandas|pandas|openpyxl|tabulate|jinja2|pdfplumber|pymupdf|fitz|regex|pyqt6|qtpdf)\b'
        markers = r'not installed|not found|not available|unavailable|could not find|cannot find|couldn.t find|missing|no such file or directory|requires .*version|version .*required'
        for line in text.splitlines():
            if re.search(names, line) and re.search(markers, line):
                # A missing input file with a tool's name is still a document error.
                if 'no such file or directory' in line and not re.search(
                    r"['\"](?:ocrmypdf|tesseract|gs|gswin64c|pdflatex)(?:\.exe)?['\"]", line
                ):
                    continue
                return True
        error = (error.__cause__ or (None if error.__suppress_context__ else error.__context__)) if isinstance(error, BaseException) else None
    return False


def venv_directory():
    from runtime_bootstrap import venv_directory as directory
    return directory()


def venv_python():
    return venv_directory() / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')


def system_python():
    """Use this runtime's base interpreter, not an unrelated Python on PATH."""
    return str(getattr(sys, '_base_executable', None) or sys.executable)


_HEALTH_PROBE = '''import importlib, importlib.metadata as m, json, sys, contextlib, io
result = {}
modules = {'PyQt6': 'PyQt6.QtWidgets', 'PyQt6-Pdf': 'PyQt6.QtPdf', 'camelot-py': 'camelot', 'Jinja2': 'jinja2', 'PyMuPDF': 'fitz'}
for name in json.loads(sys.argv[1]):
    try:
        dist = m.distribution(name)
        installer = (dist.read_text('INSTALLER') or '').strip()
        result[name] = dist.version + ' [' + (installer or 'system / unknown installer') + '] — ' + str(dist.locate_file(''))
    except m.PackageNotFoundError:
        result[name] = 'Missing'
        if name == 'PyQt6-Pdf':
            try:
                module = importlib.import_module('PyQt6.QtPdf')
                result[name] = 'Qt PDF bindings available — ' + str(module.__file__)
            except (ImportError, OSError):
                pass
    if result[name] != 'Missing':
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                importlib.import_module(modules.get(name, name))
        except Exception as exc:
            result[name] = 'Missing: import failed: ' + str(exc)
try:
    import PyQt6.QtCore as core
    import PyQt6.QtWidgets
except (ImportError, OSError) as exc:
    result['PyQt6'] = 'Missing: Qt core import failed: ' + str(exc)
else:
    try:
        import PyQt6.QtPdf as pdf
        import PyQt6.QtPdfWidgets
        from pathlib import Path
        if Path(core.__file__).resolve().parent != Path(pdf.__file__).resolve().parent:
            result['PyQt6-Pdf'] = 'Missing: incompatible mixed Qt installations'
    except (ImportError, OSError) as exc:
        result['PyQt6-Pdf'] = 'Missing: Qt PDF import failed: ' + str(exc)
print(json.dumps(result))
'''


_PROBE = '''import importlib.metadata as m, importlib.util, json, sys
result = {}
modules = {'PyQt6': 'PyQt6', 'PyQt6-Pdf': 'PyQt6.QtPdf', 'camelot-py': 'camelot', 'Jinja2': 'jinja2', 'PyMuPDF': 'fitz'}
for name in json.loads(sys.argv[1]):
    try:
        dist = m.distribution(name)
        installer = (dist.read_text('INSTALLER') or '').strip()
        result[name] = dist.version + ' [' + (installer or 'system / unknown installer') + '] — ' + str(dist.locate_file(''))
        module = modules.get(name, name)
        try:
            if importlib.util.find_spec(module) is None:
                result[name] = 'Missing: import module ' + module + ' not found'
        except (ImportError, ValueError):
            result[name] = 'Missing: import module ' + module + ' not found'
    except m.PackageNotFoundError:
        result[name] = 'Missing'
        if name == 'PyQt6-Pdf':
            try:
                spec = importlib.util.find_spec('PyQt6.QtPdf')
                if spec is not None:
                    result[name] = 'Qt PDF bindings found (not import-tested) — ' + str(spec.origin)
            except (ImportError, ValueError):
                pass
print(json.dumps(result))
'''


def probe(interpreter, validate=False):
    packages = PYTHON_PACKAGES if validate else (*PYTHON_PACKAGES, *FLORENCE_PACKAGES)
    if not Path(interpreter).is_file():
        return {name: 'Missing' for name, _ in packages}
    timeout = 15 if validate else 10
    command = [str(interpreter), '-I', '-c', _HEALTH_PROBE if validate else _PROBE,
               json.dumps([name for name, _ in packages])]
    # PIPE + communicate() can wait forever after a timeout if a descendant
    # retains a pipe handle. Files avoid that drain and keep diagnostics bounded.
    with tempfile.TemporaryFile(mode='w+', encoding='utf-8') as output, tempfile.TemporaryFile(mode='w+', encoding='utf-8') as errors:
        try:
            result = subprocess.run(command, stdout=output, stderr=errors, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f'Inspection of {interpreter} timed out after {timeout} seconds. '
                               'The interpreter may be damaged or an import may be stuck.') from exc
        errors.seek(0)
        diagnostic = errors.read(4000).strip()
        if result.returncode:
            raise RuntimeError(f'Cannot inspect {interpreter} (exit {result.returncode}): {diagnostic}')
        output.seek(0)
        try:
            return json.loads(output.read(128 * 1024))
        except (ValueError, UnicodeError) as exc:
            raise RuntimeError(f'Invalid dependency scan response from {interpreter}: {diagnostic}') from exc


def _bundled_tool_path(name):
    from appinfo import bundle_root

    relative = {'tesseract': 'tesseract/tesseract.exe', 'gs': 'ghostscript/bin/gswin64c.exe'}.get(name)
    if relative is not None:
        path = bundle_root() / 'ocr-tools' / relative
        if path.is_file():
            return str(path)
    return None


def tool_path(name):
    if os.name == 'nt' and (bundled := _bundled_tool_path(name)):
        return bundled
    found = shutil.which(name) or (shutil.which('gswin64c') if name == 'gs' else None)
    if found or os.name != 'nt':
        return found
    root = Path(os.environ.get('ProgramFiles', 'C:/Program Files'))
    candidates = ([root / 'Tesseract-OCR' / 'tesseract.exe'] if name == 'tesseract'
                  else sorted(root.glob('gs/gs*/bin/gswin64c.exe'), reverse=True))
    return next((str(path) for path in candidates if path.is_file()), None)


def native_tool_status(name):
    executable = tool_path(name)
    if not executable:
        return 'Missing'
    options = {}
    if getattr(sys, 'frozen', False):
        from appinfo import external_environment
        options['env'] = external_environment()
    try:
        version = subprocess.run([executable, '--version'], capture_output=True,
                                 text=True, timeout=8, **options)
        if version.returncode or not (version.stdout or version.stderr).strip():
            raise RuntimeError(f'version check failed (exit {version.returncode})')
        if name == 'tesseract':
            languages = subprocess.run([executable, '--list-langs'], capture_output=True,
                                      text=True, timeout=8, **options)
            if languages.returncode:
                raise RuntimeError(f'language check failed (exit {languages.returncode})')
            if 'eng' not in (languages.stdout + '\n' + languages.stderr).split():
                raise RuntimeError('English OCR data (eng) is missing; install the English language package or eng.traineddata')
        return executable
    except (OSError, subprocess.TimeoutExpired, RuntimeError, UnicodeError) as exc:
        return f'Read error: {executable}: {exc}'


def configure_tool_path():
    # Launching a venv's Python does not activate its Scripts/bin directory.
    paths = []
    for name in NATIVE_TOOLS:
        executable = tool_path(name)
        if executable:
            paths.append(str(Path(executable).parent))
            if os.name == 'nt' and name == 'tesseract' and executable == _bundled_tool_path(name):
                tessdata = Path(executable).parent / 'tessdata'
                if (tessdata / 'eng.traineddata').is_file():
                    os.environ['TESSDATA_PREFIX'] = str(tessdata)
    paths.append(str(Path(sys.executable).parent))
    inherited = filter(None, os.environ.get('PATH', '').split(os.pathsep))
    os.environ['PATH'] = os.pathsep.join(dict.fromkeys([*paths, *inherited]))


def probe_current_process():
    """Package status of the running Summit (frozen bundle or distro install)."""
    import importlib
    import importlib.metadata as metadata
    result = {}
    modules = {'PyQt6': 'PyQt6.QtWidgets', 'PyQt6-Pdf': 'PyQt6.QtPdf', 'camelot-py': 'camelot',
               'Jinja2': 'jinja2', 'PyMuPDF': 'fitz'}
    for name, _ in PYTHON_PACKAGES:
        module = modules.get(name, name.lower().replace('-', '_'))
        try:
            importlib.import_module(module)
        except Exception as exc:
            result[name] = f'Missing: import failed: {exc}'
            continue
        try:
            result[name] = metadata.version(name) + ' [bundled]'
        except metadata.PackageNotFoundError:
            result[name] = 'Available [bundled]'
    for name, _ in FLORENCE_PACKAGES:
        try:
            result[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            result[name] = 'Not detected in this installation'
    return result


def scan(log=lambda message: None):
    from appinfo import install_kind
    if install_kind() != 'source':
        log('Checking packages inside this Summit installation…')
        bundled = probe_current_process()
        absent = {name: 'Not used by this installation' for name, _ in PYTHON_PACKAGES}
        result = {'system': bundled, 'venv': absent, 'tools': {}}
        for name in NATIVE_TOOLS:
            log(f'Locating native tool: {name}…')
            result['tools'][name] = native_tool_status(name)
        log('Dependency scan complete.')
        return result
    result = {}
    for key, interpreter in (('system', system_python()), ('venv', venv_python())):
        log(f'Checking {key} package metadata: {interpreter} (10-second limit)…')
        try:
            result[key] = probe(interpreter)
        except Exception as exc:
            log(f'{key} scan failed: {exc}')
            result[key] = {name: f'Read error: {exc}'
                           for name, _ in (*PYTHON_PACKAGES, *FLORENCE_PACKAGES)}
        log(f'{key} scan finished.')
    result['tools'] = {}
    for name in NATIVE_TOOLS:
        log(f'Locating native tool: {name}…')
        result['tools'][name] = native_tool_status(name)
    log('Dependency scan complete (metadata only; imports checked before switching runtime).')
    return result


def run_command(command, log):
    log(subprocess.list2cmdline([str(arg) for arg in command]))
    with subprocess.Popen([str(arg) for arg in command], stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, errors='replace',
                          env={**os.environ, 'PYTHONUNBUFFERED': '1', 'PIP_NO_INPUT': '1'}) as process:
        for line in process.stdout:
            log(line.rstrip())
        if process.wait():
            raise RuntimeError(f'Command failed (exit {process.returncode}). See the log above.')


def install_space_warnings(log):
    """Return conservative estimates, not a guarantee of installation size."""
    warnings = []
    for label, path, recommended in (
        ('Managed environment', venv_directory(), 2 * 1024 ** 3),
        ('Temporary downloads', Path(tempfile.gettempdir()), 1024 ** 3),
    ):
        path = Path(path)
        while not path.exists() and path != path.parent:
            path = path.parent
        free = shutil.disk_usage(path).free
        detail = (f'{label} ({path}): {free / 1024 ** 3:.2f} GiB free; '
                  f'{recommended / 1024 ** 3:.0f} GiB recommended.')
        log(detail)
        if free < recommended:
            warnings.append(detail)
    return warnings


def install_python(log):
    target = venv_python()
    if not target.is_file():
        run_command([system_python(), '-m', 'venv', str(venv_directory())], log)
    # Do not inherit the system Qt: all bindings must come from the same build.
    run_command([target, '-m', 'ensurepip', '--upgrade'], log)
    log('Downloading missing packages: allow up to 60 seconds per network read, with 3 connection retries. '
        'Download retry warnings are not a final installation failure.')
    run_command([target, '-m', 'pip', 'install', '--no-cache-dir', '--timeout', '60', '--retries', '3',
                 *[req for _, req in PYTHON_PACKAGES]], log)
    run_command([target, '-m', 'pip', 'check'], log)


def install_florence_package(distribution, log):
    """Install one optional Florence dependency into Summit's managed venv."""
    from appinfo import manages_python
    if not manages_python():
        raise RuntimeError('This installation cannot install Python libraries from Summit.')
    requirements = dict(FLORENCE_PACKAGES)
    if distribution not in requirements:
        raise ValueError(f'Unsupported Florence dependency: {distribution}')
    path = venv_directory()
    while not path.exists() and path != path.parent:
        path = path.parent
    if shutil.disk_usage(path).free < 3 * 1024 ** 3:
        raise RuntimeError(f'Free at least 3 GiB at {path} before installing Florence-2 libraries.')
    target = venv_python()
    if not target.is_file():
        install_python(log)
    pip = [target, '-m', 'pip', 'install', '--no-cache-dir', '--timeout', '60', '--retries', '3']
    if distribution == 'torch':
        # The CPU wheel avoids multi-gigabyte GPU runtimes; Florence runs on the CPU here.
        cpu_index = [] if sys.platform == 'darwin' else ['--index-url', 'https://download.pytorch.org/whl/cpu']
        log('Installing PyTorch (CPU build) into the managed venv…')
        run_command([*pip, *cpu_index, requirements[distribution]], log)
    else:
        log('Installing Transformers into the managed venv…')
        run_command([*pip, requirements[distribution]], log)
    run_command([target, '-m', 'pip', 'check'], log)


def install_florence_runtime(log):
    """Install optional local-AI libraries into the managed venv only."""
    install_florence_package('torch', log)
    install_florence_package('transformers', log)
    target = venv_python()
    run_command([target, '-I', '-c', 'import torch; from transformers import '
                 'Florence2ForConditionalGeneration, Florence2Processor'], log)



def native_install_command(tools):
    """Install tools plus English data on Linux.

    Windows winget runs the vendor installer; verify eng afterward. If absent,
    install eng.traineddata manually in Tesseract's tessdata directory (also
    required on unsupported package managers). No language downloads are hidden.
    """
    if not tools or any(tool not in NATIVE_TOOLS for tool in tools):
        raise RuntimeError('Select Tesseract and/or Ghostscript in the table.')
    if os.name == 'nt':
        if not shutil.which('winget'):
            raise RuntimeError('Install Windows App Installer (winget), or install these tools manually.')
        if len(tools) != 1:
            raise RuntimeError('On Windows select one native tool at a time.')
        package = {'tesseract': 'UB-Mannheim.TesseractOCR', 'gs': 'ArtifexSoftware.GhostScript'}[tools[0]]
        return ['winget', 'install', '--exact', '--id', package, '--accept-source-agreements', '--accept-package-agreements']
    mappings = (
        ('apt-get', ['install', '-y'], {'tesseract': 'tesseract-ocr', 'gs': 'ghostscript'}),
        ('dnf', ['install', '-y'], {'tesseract': 'tesseract', 'gs': 'ghostscript'}),
        ('pacman', ['-S', '--needed', '--noconfirm'], {'tesseract': 'tesseract', 'gs': 'ghostscript'}),
        ('zypper', ['--non-interactive', 'install'], {'tesseract': 'tesseract-ocr', 'gs': 'ghostscript'}),
    )
    for manager, flags, names in mappings:
        executable = shutil.which(manager)
        if executable:
            command = [executable, *flags, *[names[t] for t in tools]]
            if 'tesseract' in tools:
                command.append({'apt-get': 'tesseract-ocr-eng', 'dnf': 'tesseract-langpack-eng',
                                'pacman': 'tesseract-data-eng', 'zypper': 'tesseract-ocr-traineddata-english'}[manager])
            if os.geteuid() != 0:
                elevation = shutil.which('pkexec')
                if not elevation:
                    raise RuntimeError('No graphical privilege helper (pkexec). Install the selected tools with your system package manager in a terminal.')
                command.insert(0, elevation)
            return command
    raise RuntimeError('Unsupported system package manager. Install Tesseract/Ghostscript manually.')


def activate_venv(enabled):
    """Persist next-launch selection without importing Qt or changing this runtime."""
    from runtime_bootstrap import save_selection
    save_selection(enabled)


def selected_python():
    from runtime_bootstrap import read_selection
    enabled = read_selection()
    return str(venv_python()) if enabled is True else system_python() if enabled is False else sys.executable


def restart_app():
    from PyQt6.QtWidgets import QApplication
    interpreter = selected_python()
    subprocess.Popen([interpreter, str(Path(__file__).with_name('main.py')), *sys.argv[1:]])
    QApplication.instance().quit()
