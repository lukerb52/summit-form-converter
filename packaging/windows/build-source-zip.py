#!/usr/bin/env python3
"""Assemble a Windows source ZIP with app-local OCR tools, from Linux."""
import argparse
from pathlib import Path
import sys
import tomllib
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'src'))
from appinfo import __version__


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tesseract', required=True, type=Path, help='Staged Windows Tesseract directory')
    parser.add_argument('--ghostscript', required=True, type=Path, help='Staged Windows Ghostscript directory')
    args = parser.parse_args()
    trees = {'tesseract': args.tesseract.resolve(), 'ghostscript': args.ghostscript.resolve()}
    for name, directory in trees.items():
        if directory.suffix.casefold() == '.exe' and not directory.is_dir():
            parser.error(f'--{name} expects an installed directory, not an .exe: {directory}. '
                         'Run the installer under Wine first, then pass its installed directory.')
        if not directory.is_dir():
            parser.error(f'--{name} directory not found: {directory}')
    for name, required in {
        'tesseract': ('tesseract.exe', 'tessdata/eng.traineddata', 'tessdata/osd.traineddata'),
        'ghostscript': ('bin/gswin64c.exe', 'bin/gsdll64.dll'),
    }.items():
        for relative in required:
            if not (trees[name] / relative).is_file():
                parser.error(f'Missing {trees[name] / relative}')
    entries = []
    for name, directory in trees.items():
        for path in sorted(directory.rglob('*')):
            if path.is_symlink():
                parser.error(f'Stage real files, not symlinks: {path}')
            if path.is_file():
                entries.append((path, f'ocr-tools/{name}/{path.relative_to(directory).as_posix()}'))
    config = tomllib.loads((ROOT / 'pyproject.toml').read_text(encoding='utf-8'))
    setuptools = config['tool']['setuptools']
    source = setuptools.get('package-dir', {}).get('', '').strip('/')
    files = [*(f'{source}/{module}.py' if source else f'{module}.py' for module in setuptools['py-modules']),
             'run.bat', 'requirements.txt', 'pyproject.toml', 'README.md', 'INSTALL.md', 'AUTOMATION.md',
             'LICENSE', 'NOTICE', 'TRADEMARKS.md']
    if (ROOT / 'summit-form-converter.png').is_file():
        files.append('summit-form-converter.png')
    for name in files:
        path = ROOT / name
        if not path.is_file():
            parser.error(f'Missing application file: {path}')
        entries.append((path, name))
    stem = f'SummitFormConverter-{__version__}-windows-source'
    output = ROOT / 'dist' / f'{stem}.zip'
    output.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as archive:
        for path, name in entries:
            archive.write(path, f'{stem}/{name}')
    print(output)


if __name__ == '__main__':
    main()
