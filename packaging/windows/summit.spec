# PyInstaller spec for Summit Form Converter (Windows and Linux onedir bundles).
#
# Build from the repository root on the target OS (or in Wine/WSL for the other):
#     python -m PyInstaller --noconfirm --clean packaging/windows/summit.spec
# Prefer the top-level build commands, which create a clean venv, freeze, and
# smoke-test:  build-windows / build-linux  (see packaging/build.py).
#
# Output: dist/SummitFormConverter/SummitFormConverter[.exe], plus summit-cli.exe on
# Windows (the console twin for convert/tool/tools; see the end of this file).
# Content packs are NOT bundled (separate proprietary licence).
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve().parents[1]
WINDOWS = sys.platform == 'win32'

# Every application module (in src/), from pyproject's py-modules list, so a
# new module cannot be silently left out of the bundle.
import tomllib
modules = tomllib.loads((ROOT / 'pyproject.toml').read_text(encoding='utf-8'))
modules = modules['tool']['setuptools']['py-modules']

datas = [
    (str(ROOT / 'LICENSE'), '.'),
    (str(ROOT / 'NOTICE'), '.'),
    (str(ROOT / 'packaging' / 'summit-form-converter.png'), '.'),
    (str(ROOT / 'PACK_FORMAT.md'), '.'),
    (str(ROOT / 'AUTOMATION.md'), '.'),
]
# pdfminer ships CMaps as package data; pdfplumber cannot read many PDFs without them.
datas += collect_data_files('pdfminer')

hiddenimports = list(modules)
hiddenimports += collect_submodules('pdfminer')
# Optional engines are imported lazily; include them when the build venv has them.
for optional in ('camelot', 'cv2'):
    try:
        __import__(optional)
    except ImportError:
        continue
    hiddenimports.append(optional)

# mypyc-compiled dependencies (e.g. camelot's `playa`) import a shared runtime
# module with a hashed top-level name, which PyInstaller cannot discover.
import pkgutil
hiddenimports += [m.name for m in pkgutil.iter_modules() if m.name.endswith('__mypyc')]

# Optional Windows OCR tools staged by build.py (--tesseract/--ghostscript).
tools = ROOT / 'build' / 'ocr-tools'
if WINDOWS and tools.is_dir():
    datas.append((str(tools), 'ocr-tools'))

a = Analysis(
    [str(ROOT / 'src' / 'main.py')],
    pathex=[str(ROOT / 'src')],
    datas=datas,
    hiddenimports=hiddenimports,
    # Heavy optional AI stack: users install it into a managed venv instead.
    excludes=['torch', 'transformers', 'tkinter', 'PyQt6.QtWebEngineCore',
              'PyQt6.QtWebEngineWidgets', 'PyQt5', 'PySide6'],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='SummitFormConverter',
    console=False,
    icon=str(ROOT / 'packaging' / 'summit-form-converter.ico') if WINDOWS else None,
    version=str(ROOT / 'packaging' / 'windows' / 'version_info.txt') if WINDOWS else None,
)
executables = [exe]
if WINDOWS:
    # A window program has no console, so convert/tool/tools (and later MCP over
    # stdio) need a console twin. Same script and the same _internal folder; only
    # the executable's subsystem differs. Linux needs one binary.
    executables.append(EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name='summit-cli',
        console=True,
        icon=str(ROOT / 'packaging' / 'summit-form-converter.ico'),
        version=str(ROOT / 'packaging' / 'windows' / 'version_info.txt'),
    ))
coll = COLLECT(*executables, a.binaries, a.datas, name='SummitFormConverter')
