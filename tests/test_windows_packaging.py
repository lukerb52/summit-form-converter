"""Packaging contract checks; no installer or user preferences are touched.

PowerShell's real parser is used when available. The fallback delimiter scan is
only a structural check, not proof that an installer works on native Windows.
"""
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / '.github/workflows/windows-installer.yml'
VALIDATOR = ROOT / 'packaging/windows/validate-installer.ps1'


def balanced_powershell(text):
    """Check delimiters while respecting comments, quotes and backtick escapes."""
    stack = []
    quote = None
    i = 0
    while i < len(text):
        char = text[i]
        if char == '`' and quote != "'":
            i += 2
            continue
        if quote:
            if char == quote:
                if i + 1 < len(text) and text[i + 1] == quote:
                    i += 2
                    continue
                quote = None
        elif char == '#':
            end = text.find('\n', i)
            i = len(text) if end < 0 else end
            continue
        elif char in "\"'":
            quote = char
        elif char in '({[':
            stack.append(char)
        elif char in ')}]':
            if not stack or stack.pop() != {')': '(', '}': '{', ']': '['}[char]:
                return False
        i += 1
    return not stack and quote is None


class WindowsPackagingTests(unittest.TestCase):
    def test_source_zip_with_app_local_ocr(self):
        from types import SimpleNamespace
        import dependency_manager as manager

        script = ROOT / 'packaging/windows/build-source-zip.py'
        build = runpy.run_path(str(script))['main']
        with tempfile.TemporaryDirectory() as directory:
            staging = Path(directory)
            tesseract, ghostscript = staging / 'tess', staging / 'gs'
            for root, names in ((tesseract, ('tesseract.exe', 'libtesseract.dll',
                                            'tessdata/eng.traineddata', 'tessdata/osd.traineddata')),
                                (ghostscript, ('bin/gswin64c.exe', 'bin/gsdll64.dll', 'Resource/Init/gs_init.ps'))):
                for name in names:
                    path = root / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(b'test fixture')
            app = staging / 'app'
            (app / 'src').mkdir(parents=True)
            for path in ROOT.iterdir():
                if path.suffix in ('.toml', '.txt', '.md') or path.name in ('run.bat', 'LICENSE', 'NOTICE'):
                    shutil.copyfile(path, app / path.name)
            for path in (ROOT / 'src').glob('*.py'):
                shutil.copyfile(path, app / 'src' / path.name)
            with patch.dict(build.__globals__, ROOT=app), patch.object(
                sys, 'argv', [str(script), '--tesseract', str(tesseract), '--ghostscript', str(ghostscript)]
            ):
                build()
            archive, = (app / 'dist').glob('*.zip')
            with zipfile.ZipFile(archive) as zipped:
                names = set(zipped.namelist())
                for name in ('run.bat', 'pyproject.toml', 'src/main.py', 'src/linked_cells.py',
                             'ocr-tools/tesseract/libtesseract.dll',
                             'ocr-tools/tesseract/tessdata/osd.traineddata', 'ocr-tools/ghostscript/Resource/Init/gs_init.ps'):
                    self.assertIn(f'{archive.stem}/{name}', names)
                self.assertFalse([name for name in names if name.count('/') == 1 and name.endswith('.py')],
                                 'modules belong in src/, like the checkout')
                zipped.extractall(staging)
            bundle = staging / archive.stem
            # The extracted ZIP is a source checkout: bundled data sits beside src/.
            fake_appinfo = bundle / 'src' / 'appinfo.py'
            with patch('appinfo.__file__', str(fake_appinfo)):
                import appinfo
                self.assertEqual(appinfo.bundle_root(), bundle.resolve())
            env = {'PATH': 'original'}
            with patch('appinfo.bundle_root', return_value=bundle), patch.object(
                manager, 'os', SimpleNamespace(name='nt', pathsep=';', environ=env)
            ):
                manager.configure_tool_path()
                self.assertEqual(manager.tool_path('gs'), str(bundle / 'ocr-tools/ghostscript/bin/gswin64c.exe'))
                self.assertEqual(env['TESSDATA_PREFIX'], str(bundle / 'ocr-tools/tesseract/tessdata'))
                self.assertEqual(env['PATH'].split(';')[:2], [str(bundle / 'ocr-tools/tesseract'),
                                                             str(bundle / 'ocr-tools/ghostscript/bin')])

    def test_validator_syntax_structure(self):
        text = VALIDATOR.read_text(encoding='utf-8')
        self.assertTrue(balanced_powershell(text))
        pwsh = shutil.which('pwsh') or shutil.which('powershell')
        if pwsh:
            # Parse only; running this script outside an ephemeral runner is unsafe.
            path = str(VALIDATOR).replace("'", "''")
            command = (
                "$tokens=$null; $errors=$null; "
                f"[void][System.Management.Automation.Language.Parser]::ParseFile('{path}',"
                "[ref]$tokens,[ref]$errors); "
                "if ($errors.Count) { $errors | Out-String | Write-Error; exit 1 }"
            )
            result = subprocess.run([pwsh, '-NoProfile', '-NonInteractive', '-Command', command],
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_structure_scanner_rejects_unbalanced_input(self):
        self.assertFalse(balanced_powershell('try { (foo] }'))
        self.assertFalse(balanced_powershell("'unterminated"))
        self.assertTrue(balanced_powershell('# {\n "quoted }"; @(1, 2)'))

    def test_workflow_contract(self):
        text = WORKFLOW.read_text(encoding='utf-8')
        for expected in ('workflow_dispatch:', "tags: ['v*']", 'windows-2022',
                         'windows-2025', "python-version: '3.12'", 'architecture: x64',
                         'actions/checkout@v4', 'actions/setup-python@v5',
                         'actions/upload-artifact@v4', 'persist-credentials: false',
                         'contents: read', 'QT_QPA_PLATFORM: offscreen',
                         './packaging/windows/build-installer.ps1',
                         './packaging/windows/validate-installer.ps1',
                         'packaging/make-source-tarball.sh', 'SHA256SUMS',
                         'SOURCE-REFERENCE.txt', 'LICENSE, NOTICE, TRADEMARKS.md',
                         'if-no-files-found: error'):
            self.assertIn(expected, text)
        self.assertNotIn('-SkipTests', text)
        self.assertNotRegex(text, r'contents:\s*write|gh release|git push')
        # Check each literal PowerShell run block, excluding bash and expressions.
        for block in re.findall(r'        run: \|\n((?:          .*\n|\n)+)', text):
            self.assertTrue(balanced_powershell(block), block)

    def test_install_validation_contract(self):
        text = VALIDATOR.read_text(encoding='utf-8')
        for expected in ("$env:GITHUB_ACTIONS -ne 'true'", 'Existing installation/association',
                         '/CURRENTUSER', '/VERYSILENT', '/NORESTART', '/TASKS="openwith"',
                         '--summit-selftest', 'frozen_smoke.py', 'WaitForExit',
                         "GetFolderPath('Programs')", 'OpenWithProgids',
                         'SummitFormConverter.Project', 'Pdf-Defaults',
                         'beforePdf', 'customRoot', 'keep-user-data.txt',
                         'uninstall', 'finally', 'LICENSE.txt', 'NOTICE.txt'):
            self.assertIn(expected, text)
        # No destructive registry/user-preference cleanup, even on failures.
        self.assertNotRegex(text, r'(?i)Remove-Item|Remove-ItemProperty|Set-ItemProperty|reg delete')
        self.assertIn('not full migration/preservation', text)


if __name__ == '__main__':
    unittest.main()
