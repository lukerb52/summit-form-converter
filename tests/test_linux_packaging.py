"""Offline Linux packaging contracts, not proof of an Arch installation.

No network, pacman, dependency installation, AUR code or application GUI is run.
The actual package build/smoke check belongs to the provisioned Arch workflow.
"""
from pathlib import Path
import re
import shutil
import subprocess
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / '.github/workflows/linux-package.yml'


def run_blocks(text):
    """Extract the literal run blocks at this workflow's fixed step indentation."""
    return [textwrap.dedent(block) for block in re.findall(
        r'        run: \|\n((?:          .*\n|\n)+)', text)]


class LinuxPackagingTests(unittest.TestCase):
    def test_manual_trusted_unprivileged_runner(self):
        text = WORKFLOW.read_text(encoding='utf-8')
        for expected in ('workflow_dispatch:', 'self-hosted, Linux, X64, summit-arch-packaging',
                         'contents: read', 'persist-credentials: false',
                         'test "$(id -u)" -ne 0', 'test -f /etc/arch-release',
                         'python -m unittest -v tests.test_linux_packaging',
                         'appinfo.__version__', '"v$version"'):
            self.assertIn(expected, text)
        # Strip comments so documentation can explain rejected trigger names.
        active = '\n'.join(line for line in text.splitlines()
                           if not line.lstrip().startswith('#'))
        self.assertNotRegex(active, r'pull_request|contents:\s*write|git push|gh release')
        self.assertNotRegex(active, r'\bsudo\b|\bpip\b|pacman\s+-[SU]|curl.*\|.*(?:ba)?sh')
        self.assertNotRegex(active, r'makepkg[^\n]*(?:--nodeps|--nocheck|--skipinteg|--skippgpcheck| -d\b)')

    def test_build_uses_real_package_and_normal_checks(self):
        text = WORKFLOW.read_text(encoding='utf-8')
        for expected in ('sh packaging/make-source-tarball.sh HEAD',
                         'cp packaging/aur/PKGBUILD build/arch/PKGBUILD',
                         'hashlib.sha256(archive.read_bytes()).hexdigest()',
                         "recipe.write('source=('", "recipe.write('sha256sums=('",
                         'makepkg --printsrcinfo', 'makepkg --cleanbuild --force',
                         'cp ./*.pkg.tar.zst ../../artifacts/',
                         'BUILD.PKGBUILD', 'BUILD.SRCINFO', 'pacman -Q',
                         'SOURCE-REFERENCE.txt', 'LICENSE NOTICE TRADEMARKS.md',
                         'sha256sum -- * > SHA256SUMS', 'actions/upload-artifact@v4',
                         'if-no-files-found: error'):
            self.assertIn(expected, text)
        self.assertLess(text.index('makepkg --cleanbuild --force'),
                        text.index('actions/upload-artifact@v4'))
        # The CI overlay must not overwrite the publication recipe.
        self.assertNotRegex(text, r'>\s*packaging/aur/PKGBUILD|packaging/aur/PKGBUILD.*\.open\(')

    def test_recipe_build_and_smoke_contract(self):
        text = (ROOT / 'packaging/aur/PKGBUILD').read_text(encoding='utf-8')
        for expected in ('python-pdfplumber', 'python-pyqt6-pdf', 'python-build',
                         'python-installer', 'python-setuptools', 'python-wheel',
                         'build() {', 'check() {', 'package() {',
                         'python -m build --wheel --no-isolation',
                         'QT_QPA_PLATFORM=offscreen', 'SUMMIT_INSTALL_KIND=system-package',
                         'packaging/smoke_check.py', 'python -m installer --destdir=',
                         '/usr/share/applications/', '/usr/share/licenses/'):
            self.assertIn(expected, text)
        builder = (ROOT / 'packaging/make-source-tarball.sh').read_text(encoding='utf-8')
        self.assertIn('git archive', builder)
        self.assertIn('release_check.py --artifact', builder)
        self.assertIn('gzip -n9', builder)

    def test_shell_blocks_parse_without_execution(self):
        blocks = run_blocks(WORKFLOW.read_text(encoding='utf-8'))
        self.assertEqual(len(blocks), 5)
        bash = shutil.which('bash')
        if not bash:
            self.skipTest('bash unavailable; no shell syntax verification')
        for block in blocks:
            with self.subTest(block=block.splitlines()[0]):
                result = subprocess.run([bash, '-n'], input=block, text=True,
                                        capture_output=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
        # Compile the local-source overlay's Python without writing or running it.
        overlay = re.search(r"python - <<'PY'\n(.*?)\nPY\n", blocks[1], re.S)
        self.assertIsNotNone(overlay)
        compile(overlay.group(1), '<ci-source-overlay>', 'exec')

    def test_installation_status_and_publication_safety_documented(self):
        install = (ROOT / 'INSTALL.md').read_text(encoding='utf-8')
        maintainer = (ROOT / 'packaging/aur/README.md').read_text(encoding='utf-8')
        for expected in ('Once publicly published', 'yay -S summit-form-converter',
                         'example.invalid', 'private', 'pacman -U', '.pkg.tar.zst',
                         'python3 -m venv', 'not an offline', 'proprietary',
                         'Tesseract', 'GPL-3.0-or-later'):
            self.assertIn(expected, install)
        for expected in ('workflow_dispatch', 'self-hosted', 'python-pypdfium2',
                         'libpdfium', 'dependency-first', 'hard failures',
                         'makepkg --printsrcinfo > .SRCINFO', '--public --artifact',
                         'sha256sum', 'SKIP', 'unauthenticated HTTPS',
                         'not a legal audit', 'not\n   performed'):
            self.assertIn(expected, maintainer)


if __name__ == '__main__':
    unittest.main()
