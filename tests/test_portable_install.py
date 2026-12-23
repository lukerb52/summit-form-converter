"""The per-user Linux installer must not touch projects, packs, or other installs."""
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / 'packaging' / 'linux'


@unittest.skipUnless(os.name == 'posix' and shutil.which('sh'), 'Linux/POSIX installer tests')
class PortableInstallTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.home = self.root / 'home with spaces'
        self.home.mkdir()
        self.data = self.home / '.local' / 'share'
        self.bundle = self.root / 'download'
        (self.bundle / 'app' / '_internal').mkdir(parents=True)
        binary = self.bundle / 'app' / 'SummitFormConverter'
        binary.write_text('#!/bin/sh\nexit 0\n')
        binary.chmod(0o755)
        for name in ('install.sh', 'uninstall.sh'):
            shutil.copyfile(SCRIPTS / name, self.bundle / name)
        (self.bundle / 'summit-form-converter.png').write_bytes(b'icon')
        self.env = {**os.environ, 'HOME': str(self.home), 'XDG_DATA_HOME': str(self.data)}
        self.target = self.data / 'summit-form-converter' / 'application'
        self.packs = self.data / 'summit-form-converter' / 'packs'
        self.packs.mkdir(parents=True)
        (self.packs / 'mine.json').write_text('keep my pack')
        config = self.home / '.config' / 'Summit'
        config.mkdir(parents=True)
        self.config = config / 'runtime.json'
        self.config.write_text('keep my settings')

    def install(self):
        return subprocess.run(['sh', str(self.bundle / 'install.sh')], env=self.env,
                              capture_output=True, text=True, timeout=30)

    def test_install_upgrade_and_uninstall_preserve_user_data(self):
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.target / 'SummitFormConverter').is_file())
        link = self.home / '.local' / 'bin' / 'summit-form-converter'
        self.assertTrue(link.is_symlink())
        self.assertEqual(link.resolve(), self.target / 'SummitFormConverter')
        self.assertEqual(self.install().returncode, 0)
        result = subprocess.run(['sh', str(self.target / 'uninstall.sh'), '--yes'], env=self.env,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.target.exists())
        self.assertFalse(link.exists())
        self.assertEqual((self.packs / 'mine.json').read_text(), 'keep my pack')
        self.assertEqual(self.config.read_text(), 'keep my settings')

    def test_unknown_files_inside_application_survive_upgrade_and_uninstall(self):
        self.assertEqual(self.install().returncode, 0)
        project = self.target / 'my-project.summitfc'
        project.write_text('keep even if saved inside the application folder')
        self.assertEqual(self.install().returncode, 0)
        self.assertTrue(project.is_file())
        result = subprocess.run(['sh', str(self.target / 'uninstall.sh'), '--yes'], env=self.env,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.target / 'SummitFormConverter').exists())
        self.assertEqual(project.read_text(), 'keep even if saved inside the application folder')

    def test_refuses_to_overwrite_another_command(self):
        other = self.home / '.local' / 'bin' / 'summit-form-converter'
        other.parent.mkdir(parents=True)
        other.write_text('other installation')
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(other.read_text(), 'other installation')

    def test_refuses_unmarked_directory(self):
        self.target.mkdir()
        (self.target / 'mine').write_text('not application data')
        self.assertNotEqual(self.install().returncode, 0)
        self.assertEqual((self.target / 'mine').read_text(), 'not application data')

    def test_uninstaller_cannot_run_from_download_directory(self):
        result = subprocess.run(['sh', str(self.bundle / 'uninstall.sh'), '--yes'], env=self.env,
                                capture_output=True, text=True, timeout=30)
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue((self.bundle / 'app' / 'SummitFormConverter').exists())

    def test_install_script_syntax(self):
        for name in ('install.sh', 'uninstall.sh', 'build-portable.sh'):
            result = subprocess.run(['sh', '-n', str(SCRIPTS / name)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)


@unittest.skipUnless(sys.platform.startswith('linux') and all(map(shutil.which, ('sh', 'tar', 'xz', 'python3'))),
                     'Linux archive tests')
class PortableArchiveTests(unittest.TestCase):
    """build-portable.sh keeps an existing archive unless told to replace it."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.app = root / 'SummitFormConverter'
        (self.app / '_internal').mkdir(parents=True)
        (self.app / '_internal' / 'LICENSE').write_text('GPL-3.0-or-later\n', encoding='utf-8')
        executable = self.app / 'SummitFormConverter'
        executable.write_text('#!/bin/sh\n', encoding='utf-8')
        executable.chmod(0o755)
        self.out = root / 'dist'
        self.out.mkdir()
        # The build driver predicts the name to stop early; it must match the script's.
        self.archive = runpy.run_path(str(SCRIPTS.parent / 'build.py'))['portable_archive'](self.out)
        if self.archive is None:
            self.skipTest('needs glibc')
        self.archive.write_bytes(b'tested release')

    def wrap(self, **env):
        return subprocess.run(['sh', str(SCRIPTS / 'build-portable.sh'), str(self.app), str(self.out)],
                              env=dict(os.environ, **env), capture_output=True, text=True, timeout=120)

    def test_existing_archive_is_kept(self):
        result = self.wrap()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f'Refusing to overwrite {self.archive}', result.stderr)
        self.assertIn('SUMMIT_PORTABLE_OVERWRITE=1', result.stderr)
        self.assertEqual(self.archive.read_bytes(), b'tested release')

    def test_overwrite_replaces_archive_without_leftovers(self):
        result = self.wrap(SUMMIT_PORTABLE_OVERWRITE='1')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([path.name for path in self.out.iterdir()], [self.archive.name])
        name = self.archive.name.removesuffix('.tar.xz')
        with tarfile.open(self.archive, 'r:xz') as archive:
            members = {member.name: member for member in archive.getmembers()}
        for expected in ('app/SummitFormConverter', 'app/_internal/LICENSE', 'install.sh', 'INSTALL.txt'):
            self.assertIn(f'{name}/{expected}', members)
        self.assertTrue(members[f'{name}/install.sh'].mode & 0o111)


if __name__ == '__main__':
    unittest.main()
