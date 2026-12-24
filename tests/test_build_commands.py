"""Offline checks for the cross-host build commands (no build is run)."""
from argparse import Namespace
from contextlib import redirect_stdout
import importlib.util
import io
import json
from pathlib import Path, PurePosixPath, PureWindowsPath
import runpy
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import urllib.error

ROOT = Path(__file__).resolve().parents[1]
BUILD = runpy.run_path(str(ROOT / 'packaging' / 'build.py'), run_name='build')


class BuildCommandTests(unittest.TestCase):
    def test_commands_exist_for_both_hosts(self):
        for target in ('linux', 'windows'):
            posix = (ROOT / f'build-{target}').read_text(encoding='utf-8')
            self.assertIn(f'packaging/build.py {target}', posix)
            self.assertTrue(posix.startswith('#!/bin/sh'))
            batch = (ROOT / f'build-{target}.cmd').read_bytes()
            self.assertIn(f'packaging\\build.py {target}'.encode(), batch)
            self.assertIn(b'\r\n', batch, 'Windows batch files need CRLF line endings')

    def route(self, target, host):
        called = []
        names = ('build_linux_native', 'build_linux_via_wsl', 'build_windows_native', 'build_windows_via_wine')
        main = BUILD['main']
        globals_ = main.__globals__
        saved = {name: globals_[name] for name in names}
        try:
            for name in names:
                globals_[name] = lambda args, name=name: called.append(name)
            with patch.dict(globals_, {'host': lambda: host}), \
                    patch('platform.machine', return_value='x86_64'):
                main([target, '--skip-tests'])
        finally:
            globals_.update(saved)
        return called

    def test_each_target_builds_from_either_host(self):
        self.assertEqual(self.route('linux', 'linux'), ['build_linux_native'])
        self.assertEqual(self.route('linux', 'windows'), ['build_linux_via_wsl'])
        self.assertEqual(self.route('windows', 'windows'), ['build_windows_native'])
        self.assertEqual(self.route('windows', 'linux'), ['build_windows_via_wine'])

    def test_linux_build_stops_before_any_work_when_its_archive_exists(self):
        native = BUILD['build_linux_native']
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive = BUILD['portable_archive'](root / 'dist')
            if archive is None:
                self.skipTest('needs glibc')
            archive.parent.mkdir()
            archive.write_bytes(b'tested release')
            frozen = []
            with patch.dict(native.__globals__, {'ROOT': root, 'freeze_linux': lambda *a: frozen.append(a)}):
                with self.assertRaises(SystemExit) as stopped:
                    native(Namespace(wsl_build=False, overwrite=False))
                self.assertIn('--overwrite', str(stopped.exception))
                self.assertEqual(frozen, [])
                with redirect_stdout(io.StringIO()):
                    native(Namespace(wsl_build=False, overwrite=True))
            self.assertEqual(len(frozen), 1)
            self.assertEqual(archive.read_bytes(), b'tested release')  # Replaced only by build-portable.sh.

    def test_wine_build_tests_in_the_linux_build_venv_before_any_wine_work(self):
        build = BUILD['build_windows_via_wine']
        steps = []

        class FakeWine:
            def __init__(self):
                steps.append('check wine')

            def python(self):
                steps.append('install windows python')
                raise SystemExit('stop here')  # The rest needs real Wine.

        venv_python = Path('build', 'linux-venv', 'bin', 'python')
        fakes = {'Wine': FakeWine, 'stage_ocr_tools': lambda args: steps.append('check ocr tools'),
                 'linux_venv': lambda args, venv: steps.append(f'venv {venv.name}') or venv_python,
                 'build_env': lambda args, **extra: dict(extra),   # no settings folder in the checkout
                 'run': lambda command, **kwargs: steps.append(command[:3])}
        with patch.dict(build.__globals__, fakes), self.assertRaises(SystemExit):
            build(Namespace(skip_tests=False, fresh_venv=False, python='/usr/bin/python3'))
        self.assertEqual(steps, ['check ocr tools', 'check wine', 'venv linux-venv',
                                 [venv_python, '-m', 'unittest'], 'install windows python'])

    def test_a_build_never_uses_the_live_sessions_settings(self):
        # A build must neither depend on nor change what the person building has set up:
        # their preferences, their cloud consent and their sign-in stay out of it.
        build_env = BUILD['build_env']
        with tempfile.TemporaryDirectory() as temp:
            mine = {'XDG_CONFIG_HOME': '/home/me/.config',
                    'SUMMIT_AI_MODELS_FILE': '/home/me/.local/share/Summit/ai-models.json',
                    'SUMMIT_AI_TOKENS_FILE': '/home/me/.local/share/Summit/ai-sign-in.json'}
            with patch.dict(build_env.__globals__, {'ROOT': Path(temp), '_CLEAN_HOME': None}), \
                    patch.dict('os.environ', mine), redirect_stdout(io.StringIO()) as said:
                clean = build_env(Namespace(), QT_QPA_PLATFORM='offscreen')
                live = build_env(Namespace(live_settings=True), QT_QPA_PLATFORM='offscreen')

            home = Path(temp) / 'build' / 'clean-settings'
            self.assertEqual(clean['XDG_CONFIG_HOME'], str(home / 'config'))
            self.assertEqual(clean['SUMMIT_AI_MODELS_FILE'], str(home / 'data' / 'ai-models.json'))
            self.assertEqual(clean['SUMMIT_AI_TOKENS_FILE'], str(home / 'data' / 'ai-sign-in.json'))
            self.assertEqual(clean['QT_QPA_PLATFORM'], 'offscreen')
            self.assertTrue((home / 'config').is_dir())
            self.assertIn('--live-settings', said.getvalue())

            for name, value in mine.items():        # only when asked for
                self.assertEqual(live[name], value)

    def test_the_tests_and_the_smoke_check_run_in_that_clean_environment(self):
        for name in ('freeze_linux', 'build_windows_via_wine'):
            source = BUILD[name].__code__
            names = source.co_names
            self.assertIn('build_env', names, f'{name} must build its environment with build_env')

    def test_path_translation_for_wsl_and_wine(self):
        self.assertEqual(BUILD['wsl_path'](PureWindowsPath(r'C:\Users\me\summit')),
                         '/mnt/c/Users/me/summit')
        from unittest.mock import Mock
        self.assertEqual(BUILD['windows_path'](Mock(resolve=lambda: PurePosixPath('/home/me/summit/dist'))),
                         'Z:\\home\\me\\summit\\dist')

    def test_spec_is_tracked_and_bundles_every_module(self):
        ignore = (ROOT / '.gitignore').read_text(encoding='utf-8')
        self.assertIn('!packaging/windows/summit.spec', ignore)
        spec = (ROOT / 'packaging' / 'windows' / 'summit.spec').read_text(encoding='utf-8')
        for expected in ("['py-modules']", "collect_data_files('pdfminer')", '__mypyc',
                         "name='SummitFormConverter'", "'torch'", 'ocr-tools'):
            self.assertIn(expected, spec)

    def test_every_module_in_src_is_packaged(self):
        """A new module left out of `py-modules` is missing from the wheel and the
        Arch package built from it, and only shows up when a person uses the feature
        (1.0.1 shipped a wheel without `bugreport.py` exactly this way)."""
        import tomllib
        listed = tomllib.loads((ROOT / 'pyproject.toml').read_text(encoding='utf-8'))
        listed = set(listed['tool']['setuptools']['py-modules'])
        on_disk = {path.stem for path in (ROOT / 'src').glob('*.py')}
        self.assertEqual(on_disk - listed, set(), 'add these to pyproject py-modules')
        self.assertEqual(listed - on_disk, set(), 'these py-modules no longer exist')


class BuildVenvTests(unittest.TestCase):
    """A build venv is kept and updated in place unless it has to be rebuilt."""

    def prepare(self, *, fresh=False, usable=True, stamp=None, online=True, updates=()):
        steps = []
        with tempfile.TemporaryDirectory() as temp:
            venv = Path(temp) / 'venv'
            venv.mkdir()
            (venv / 'installed-earlier').touch()
            stamp_file = venv / BUILD['VENV_STAMP']
            if stamp is not None:
                stamp_file.write_text(stamp, encoding='utf-8')

            def create():
                steps.append('create')
                venv.mkdir()

            def pip(*arguments, check=True, **options):
                if '--dry-run' in arguments:
                    steps.append('reach index')
                    return 0 if online else 1
                if '--report' in arguments:
                    steps.append('update')
                    report = [{'metadata': {'name': name, 'version': version}} for name, version in updates]
                    Path(arguments[arguments.index('--report') + 1]).write_text(json.dumps({'install': report}))
                else:
                    steps.append('install requirements' if '-r' in arguments else 'install pip')
                return 0

            with redirect_stdout(io.StringIO()) as output:
                BUILD['ensure_venv'](venv, fresh=fresh, usable=lambda: usable, create=create, pip=pip)
            return SimpleNamespace(
                steps=steps, output=output.getvalue(), kept=(venv / 'installed-earlier').exists(),
                stamp=stamp_file.read_text(encoding='utf-8') if stamp_file.exists() else None,
                files=sorted(path.name for path in venv.iterdir()))

    def test_an_up_to_date_venv_is_reused(self):
        result = self.prepare(stamp=BUILD['venv_requirements']())
        self.assertEqual(result.steps, ['reach index', 'update'])
        self.assertIn('Every package is up to date.', result.output)
        self.assertTrue(result.kept)
        self.assertNotIn('pip-report.json', result.files)

    def test_out_of_date_packages_are_updated_in_place(self):
        result = self.prepare(stamp=BUILD['venv_requirements'](), updates=[('numpy', '2.5.6'), ('PyQt6', '6.12.2')])
        self.assertEqual(result.steps, ['reach index', 'update'])
        self.assertIn('Updated numpy 2.5.6, PyQt6 6.12.2.', result.output)
        self.assertTrue(result.kept)

    def test_a_venv_from_before_stamps_is_updated_and_stamped(self):
        result = self.prepare()
        self.assertEqual(result.steps, ['reach index', 'update'])
        self.assertTrue(result.kept)
        self.assertEqual(result.stamp, BUILD['venv_requirements']())

    def test_offline_the_venv_is_used_as_it_is(self):
        result = self.prepare(online=False)
        self.assertEqual(result.steps, ['reach index'])
        self.assertIn('Could not reach the package index', result.output)
        self.assertTrue(result.kept)
        self.assertIsNone(result.stamp)

    def test_rebuilt_when_asked_unusable_or_requirements_changed(self):
        wanted = BUILD['venv_requirements']()
        for case, reason in (({'fresh': True, 'stamp': wanted}, 'asked for by --fresh-venv'),
                             ({'usable': False, 'stamp': wanted}, 'no longer works with this Python'),
                             ({'stamp': 'requirements from an older build'}, 'build requirements changed')):
            with self.subTest(reason=reason):
                result = self.prepare(**case)
                self.assertEqual(result.steps, ['create', 'install pip', 'install requirements'])
                self.assertIn('Rebuilding', result.output)
                self.assertIn(reason, result.output)
                self.assertFalse(result.kept)
                self.assertEqual(result.stamp, wanted)

    def test_a_venv_must_run_pip_on_the_host_python_version(self):
        runs_on = BUILD['runs_on']
        self.assertEqual(runs_on(Path(sys.executable), sys.executable), importlib.util.find_spec('pip') is not None)
        self.assertFalse(runs_on(Path(tempfile.gettempdir(), 'no-such-venv', 'bin', 'python'), sys.executable))


class WineToolTests(unittest.TestCase):
    """The Windows tools a Wine build downloads into its own prefix."""

    def test_inno_setup_is_the_pinned_release_ci_installs(self):
        workflow = (ROOT / '.github' / 'workflows' / 'windows-installer.yml').read_text(encoding='utf-8')
        self.assertIn(f'choco install innosetup --version={BUILD["INNO_VERSION"]} ', workflow)
        self.assertEqual(BUILD['INNO_URL'], 'https://github.com/jrsoftware/issrc/releases/download/'
                                            f'is-{BUILD["INNO_VERSION"].replace(".", "_")}/'
                                            f'innosetup-{BUILD["INNO_VERSION"]}.exe')

    def test_inno_setup_is_installed_once_into_the_prefix(self):
        downloads = []
        with tempfile.TemporaryDirectory() as temp:
            compiler = Path(temp, 'drive_c', 'users', 'me', 'AppData', 'Local', 'Programs', 'Inno Setup 6',
                            'ISCC.exe')

            class FakeWine(BUILD['Wine']):
                def __init__(self):
                    self.prefix = Path(temp)

                def download(self, url, name):
                    downloads.append((url, name))
                    return Path(temp, name)

                def __call__(self, installer, *options, **kwargs):
                    self.options = options
                    compiler.parent.mkdir(parents=True)  # Where /CURRENTUSER puts it.
                    compiler.touch()
                    return 0

            wine = FakeWine()
            self.assertEqual(wine.iscc(), compiler)
            self.assertIn('/CURRENTUSER', wine.options)
            self.assertEqual(wine.iscc(), compiler)
        self.assertEqual(downloads, [(BUILD['INNO_URL'], f'innosetup-{BUILD["INNO_VERSION"]}.exe')])

    def test_a_failed_download_says_where_to_save_the_file(self):
        wine = object.__new__(BUILD['Wine'])
        with tempfile.TemporaryDirectory() as temp:
            wine.downloads = Path(temp)
            missing = urllib.error.HTTPError(BUILD['INNO_URL'], 404, 'Not Found', None, None)
            with patch('urllib.request.urlopen', side_effect=missing), redirect_stdout(io.StringIO()), \
                    self.assertRaises(SystemExit) as stopped:
                wine.download(BUILD['INNO_URL'], 'innosetup.exe')
            self.assertIn('HTTP Error 404', str(stopped.exception))
            self.assertIn(str(Path(temp, 'innosetup.exe')), str(stopped.exception))
            self.assertEqual(list(Path(temp).iterdir()), [])

    def test_version_info_keeps_the_checkout_line_endings(self):
        committed = (ROOT / 'packaging' / 'windows' / 'version_info.txt').read_bytes().replace(b'\r\n', b'\n')
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'src').mkdir()
            (root / 'src' / 'appinfo.py').write_text("__version__ = '2.3.4'\n", encoding='utf-8')
            windows = root / 'packaging' / 'windows'
            windows.mkdir(parents=True)
            script = shutil.copy(ROOT / 'packaging' / 'windows' / 'make-version-info.py', windows)
            info = windows / 'version_info.txt'
            for newline in (b'\n', b'\r\n'):
                with self.subTest(newline=newline):
                    info.write_bytes(committed.replace(b'\n', newline))
                    subprocess.run([sys.executable, script], check=True, capture_output=True)
                    written = info.read_bytes()
                    self.assertIn(b'filevers=(2, 3, 4, 0), prodvers=(2, 3, 4, 0)', written)
                    self.assertIn(b"StringStruct('ProductVersion', '2.3.4')", written)
                    self.assertNotIn(b'\r', written.replace(newline, b''))
                    self.assertEqual(written.count(newline), committed.count(b'\n'))


if __name__ == '__main__':
    unittest.main()
