"""Packaging smoke check: run by the AUR check() and the Windows CI.

Imports every packaged module and starts the main window offscreen. Exits
non-zero on failure. Needs no network, user files or content packs.
"""
import importlib
import os
import sys
import tomllib
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
failures = []


def check(name, ok, detail=''):
    print(('ok   ' if ok else 'FAIL ') + name + (f' ({detail})' if detail else ''), flush=True)
    if not ok:
        failures.append(name)


def packaged_modules():
    pyproject = Path(__file__).resolve().parents[1] / 'pyproject.toml'
    if pyproject.is_file():
        return tomllib.loads(pyproject.read_text())['tool']['setuptools']['py-modules']
    return ['main', 'gui', 'appinfo']


for module in packaged_modules():
    try:
        importlib.import_module(module)
        check(f'import {module}', True)
    except Exception as exc:
        check(f'import {module}', False, f'{type(exc).__name__}: {exc}')

for module in ('PyQt6.QtPdf', 'PyQt6.QtPdfWidgets', 'fitz', 'pdfplumber', 'pandas', 'openpyxl', 'cv2'):
    try:
        importlib.import_module(module)
        check(f'dependency {module}', True)
    except Exception as exc:
        check(f'dependency {module}', False, f'{type(exc).__name__}: {exc}')

try:
    import appinfo
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(['summit-smoke'])
    from gui import MainWindow
    window = MainWindow('Summit Form Converter')
    window.show()
    app.processEvents()
    check('main window starts', window.isVisible(), f'version {appinfo.__version__}, {appinfo.install_kind()}')
    window.unsaved_changes = False
    window.close()
except Exception as exc:
    check('main window starts', False, f'{type(exc).__name__}: {exc}')

print(f'{len(failures)} failure(s)')
sys.exit(1 if failures else 0)
