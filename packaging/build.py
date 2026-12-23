#!/usr/bin/env python3
"""Build Summit Form Converter for Linux or Windows from either host OS.

    build-linux   [options]   ->  dist/SummitFormConverter-<v>-linux-<arch>-glibc<g>.tar.xz
    build-windows [options]   ->  dist/SummitFormConverter-<v>-setup.exe

PyInstaller cannot cross-compile, so a target is always frozen by that target's
own Python:

    target   host      how
    linux    Linux     native: clean venv, PyInstaller, smoke test, portable tarball
    linux    Windows   inside WSL (the same command, re-run by the WSL distribution)
    windows  Windows   native: delegates to packaging/windows/build-installer.ps1
    windows  Linux     inside Wine: Windows Python 3.12 + PyInstaller + Inno Setup

The Wine route uses its own prefix (build/wine-prefix) and installs Windows
Python and Inno Setup into it on first use; nothing touches ~/.wine. Its source
tests run on Linux, in the same build/linux-venv a Linux build uses (the host
Python rarely has every dependency). Wine builds are a convenience: the GUI smoke
test cannot run there, so validate a Wine-built installer on real Windows (or the
windows-installer workflow) before release.

Build venvs (build/linux-venv, build/win-venv) are kept between builds and pip
updates only the packages that are out of date. A venv is rebuilt from scratch
with --fresh-venv, when the build requirements change, or when it no longer runs
on the host Python.
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path, PureWindowsPath
import platform
import shutil
import subprocess
import sys
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from appinfo import __version__  # noqa: E402

PYTHON_VERSION = '3.12.8'
PYTHON_URL = f'https://www.python.org/ftp/python/{PYTHON_VERSION}/python-{PYTHON_VERSION}-amd64.exe'
# The Inno Setup the windows-installer workflow installs. Pinned to a release:
# jrsoftware.org's unversioned download link (download.php/is.exe) is gone.
INNO_VERSION = '6.4.3'
INNO_URL = ('https://github.com/jrsoftware/issrc/releases/download/'
            f'is-{INNO_VERSION.replace(".", "_")}/innosetup-{INNO_VERSION}.exe')
BUILD_REQUIREMENTS = ['-r', 'requirements.txt', 'opencv-python-headless', 'pyinstaller==6.*']


def run(command, check=True, **kwargs):
    print('+', ' '.join(str(part) for part in command), flush=True)
    return subprocess.run([str(part) for part in command], check=check, **kwargs).returncode


def fail(message):
    sys.exit(f'build: {message}')


def host():
    return 'windows' if os.name == 'nt' else 'linux' if sys.platform.startswith('linux') else sys.platform


_CLEAN_HOME = None


def build_env(args, **extra):
    """The environment a build step runs in.

    A build must not depend on — or change — the settings of the live session. By
    default Qt's settings folder and the assistant's two private files (model notes,
    sign-in) point at a throwaway folder under `build/`, so the tests and the smoke run
    of the frozen app see a machine as a new user would, and the person building keeps
    their preferences, their consent answers and their sign-in. `--live-settings` uses
    the real ones, for reproducing something that only happens with a particular setup.
    """
    env = dict(os.environ, **extra)
    if getattr(args, 'live_settings', False):
        return env
    global _CLEAN_HOME
    if _CLEAN_HOME is None:
        _CLEAN_HOME = ROOT / 'build' / 'clean-settings'
        shutil.rmtree(_CLEAN_HOME, ignore_errors=True)
        (_CLEAN_HOME / 'config').mkdir(parents=True, exist_ok=True)
        (_CLEAN_HOME / 'data').mkdir(parents=True, exist_ok=True)
        print(f'Using a clean settings folder ({_CLEAN_HOME}); pass --live-settings to '
              'build against your own settings instead.', flush=True)
    env['XDG_CONFIG_HOME'] = str(_CLEAN_HOME / 'config')     # QSettings: preferences, AI settings, consent
    env['SUMMIT_AI_MODELS_FILE'] = str(_CLEAN_HOME / 'data' / 'ai-models.json')
    env['SUMMIT_AI_TOKENS_FILE'] = str(_CLEAN_HOME / 'data' / 'ai-sign-in.json')
    return env


# --- Linux target --------------------------------------------------------------

def portable_archive(dist: Path) -> Path | None:
    """The tarball packaging/linux/build-portable.sh writes for this host (None off glibc)."""
    try:
        libc = os.confstr('CS_GNU_LIBC_VERSION') or ''
    except (AttributeError, ValueError, OSError):
        return None
    name, _, version = libc.partition(' ')
    if name != 'glibc' or not version:
        return None
    return dist / f'SummitFormConverter-{__version__}-linux-{platform.machine()}-glibc{version}.tar.xz'


def build_linux_native(args):
    # build-portable.sh never silently replaces an archive (it may be a tested
    # release artifact), so find out now rather than after a full build.
    archive = portable_archive(ROOT / 'dist')
    if archive is not None and archive.exists():
        if not args.overwrite:
            fail(f'{archive.relative_to(ROOT)} already exists. Move it aside, bump __version__ in '
                 'src/appinfo.py, or rerun with --overwrite to replace it.')
        print(f'Will replace {archive}', flush=True)
    venv = ROOT / 'build' / 'linux-venv'
    if args.wsl_build:
        # PyInstaller's Linux onedir bundle uses symlinks, which Windows mounts
        # do not reliably support. Only the finished archive goes to the checkout.
        import tempfile
        with tempfile.TemporaryDirectory(prefix='summit-linux-build-', dir=Path.home()) as staging:
            return freeze_linux(args, Path(staging) / 'venv', Path(staging))
    return freeze_linux(args, venv, ROOT)


VENV_STAMP = '.summit-build-requirements'


def venv_requirements() -> str:
    """What a build venv is made for; a venv made for anything else is rebuilt."""
    return '\n'.join([*BUILD_REQUIREMENTS, (ROOT / 'requirements.txt').read_text(encoding='utf-8')])


def ensure_venv(venv: Path, *, fresh: bool, usable, create, pip, pip_path=str) -> None:
    """Reuse a build venv from an earlier build, or build it from scratch.

    `usable()` says whether the existing venv still works, `create()` makes an
    empty one, `pip(*arguments, **run_options)` runs its pip, and `pip_path` turns
    a host path into one pip can open. The venv is rebuilt with --fresh-venv, when
    it no longer works, or when the build requirements changed since it was made
    (so dropped packages cannot linger); otherwise it is reused and updated.
    """
    stamp = venv / VENV_STAMP
    wanted = venv_requirements()
    if fresh:
        reason = 'asked for by --fresh-venv'
    elif not usable():
        reason = 'it no longer works with this Python' if venv.exists() else ''
    elif stamp.is_file() and stamp.read_text(encoding='utf-8') != wanted:
        reason = 'the build requirements changed'
    else:
        if update_venv(venv, pip, pip_path):
            stamp.write_text(wanted, encoding='utf-8')
        return
    if reason:
        print(f'Rebuilding {venv}: {reason}.', flush=True)
    if venv.exists():
        shutil.rmtree(venv)
    create()
    pip('install', '--upgrade', 'pip')
    pip('install', *BUILD_REQUIREMENTS)
    stamp.write_text(wanted, encoding='utf-8')


def update_venv(venv: Path, pip, pip_path) -> bool:
    """Update a reused venv's out-of-date packages in place; False if PyPI is unreachable."""
    print(f'Reusing {venv}; checking for out-of-date packages.', flush=True)
    # Offline, pip quietly keeps what is installed and reports no updates, so ask first.
    if pip('install', '--dry-run', '--quiet', '--disable-pip-version-check', '--retries', '0', '--timeout', '15',
           '--ignore-installed', '--no-deps', 'pip', check=False, capture_output=True):
        print('Could not reach the package index; building with the packages already installed.', flush=True)
        return False
    report = venv / 'pip-report.json'
    pip('install', '--quiet', '--disable-pip-version-check', '--upgrade', '--upgrade-strategy', 'eager',
        '--report', pip_path(report), 'pip', *BUILD_REQUIREMENTS)
    installed = json.loads(report.read_text(encoding='utf-8'))['install']
    report.unlink()
    updated = ', '.join(f"{item['metadata']['name']} {item['metadata']['version']}" for item in installed)
    print(f'Updated {updated}.' if updated else 'Every package is up to date.', flush=True)
    return True


def runs_on(py: Path, host) -> bool:
    """Whether venv interpreter `py` still runs pip on the same Python version as `host`."""
    def version(*command):
        try:
            result = subprocess.run([str(part) for part in command], capture_output=True, text=True)
        except OSError:
            return None
        return result.stdout if result.returncode == 0 else None
    found = version(py, '-c', 'import pip, sys; print(sys.version_info[:2])')
    return found is not None and found == version(host, '-c', 'import sys; print(sys.version_info[:2])')


def linux_venv(args, venv: Path) -> Path:
    """Python of a Linux venv holding the app's and the build's requirements."""
    py = venv / 'bin' / 'python'
    venv.parent.mkdir(parents=True, exist_ok=True)
    # Qt wheels can exceed a small /tmp tmpfs during installation.
    import tempfile
    with tempfile.TemporaryDirectory(prefix='pip-', dir=venv.parent) as temp:
        pip_env = dict(os.environ, TMPDIR=temp, PIP_NO_CACHE_DIR='1')
        ensure_venv(venv, fresh=args.fresh_venv, usable=lambda: runs_on(py, args.python),
                    create=lambda: run([args.python, '-m', 'venv', venv]),
                    pip=lambda *arguments, **options: run([py, '-m', 'pip', *arguments], cwd=ROOT,
                                                          env=pip_env, **options))
    return py


def freeze_linux(args, venv, staging):
    py = linux_venv(args, venv)
    env = build_env(args, QT_QPA_PLATFORM='offscreen')
    if not args.skip_tests:
        run([py, '-m', 'unittest', 'discover', '-q'], cwd=ROOT, env=env)
    work = staging / 'build' / 'summit'
    dist = staging / 'dist'
    run([py, '-m', 'PyInstaller', '--noconfirm', '--clean', '--workpath', work,
         '--distpath', dist, 'packaging/windows/summit.spec'], cwd=ROOT)
    bundle = dist / 'SummitFormConverter'
    run([py, 'packaging/windows/frozen_smoke.py', bundle / 'SummitFormConverter'], cwd=ROOT, env=env)
    run(['sh', 'packaging/linux/build-portable.sh', bundle, ROOT / 'dist'], cwd=ROOT,
        env=dict(env, SUMMIT_PORTABLE_TMPDIR=str(staging) if args.wsl_build else str(ROOT / 'build'),
                 SUMMIT_PORTABLE_OVERWRITE='1' if args.overwrite else '0'))


def wsl_path(path) -> str:
    """C:\\Users\\me\\repo -> /mnt/c/Users/me/repo (WSL's default automount)."""
    windows = PureWindowsPath(path)
    drive = windows.drive.rstrip(':').lower()
    return '/mnt/' + drive + '/' + '/'.join(windows.parts[1:])


def build_linux_via_wsl(args):
    if not shutil.which('wsl'):
        fail('building Linux from Windows needs WSL. Install it with:  wsl --install -d Ubuntu-24.04\n'
             '       Then, inside WSL:  sudo apt install python3-venv libegl1 libopengl0 '
             'libxkbcommon0 libxcb-cursor0 libgl1')
    forwarded = [flag for flag, on in (('--skip-tests', args.skip_tests), ('--overwrite', args.overwrite)) if on]
    run(['wsl', '--cd', wsl_path(ROOT.resolve()), '--', 'python3', 'packaging/build.py',
         'linux', '--wsl-build', *forwarded])


# --- Windows target ------------------------------------------------------------

def build_windows_native(args):
    shell = shutil.which('pwsh') or shutil.which('powershell')
    if not shell:
        fail('PowerShell was not found.')
    command = [shell, '-NoProfile', '-ExecutionPolicy', 'Bypass',
               '-File', ROOT / 'packaging' / 'windows' / 'build-installer.ps1']
    if args.skip_tests:
        command.append('-SkipTests')
    run(command, cwd=ROOT)


class Wine:
    """A dedicated Wine prefix with Windows Python and Inno Setup."""

    def __init__(self):
        self.wine = shutil.which('wine') or shutil.which('wine64')
        if not self.wine:
            fail('building Windows from Linux needs Wine (for example: sudo pacman -S wine, '
                 'or sudo apt install wine64).')
        self.prefix = ROOT / 'build' / 'wine-prefix'
        self.env = dict(os.environ, WINEPREFIX=str(self.prefix), WINEARCH='win64',
                        WINEDEBUG='-all', WINEDLLOVERRIDES='mscoree,mshtml=')
        self.downloads = ROOT / 'build' / 'downloads'

    def __call__(self, *command, **kwargs):
        return run([self.wine, *command], env=self.env, **kwargs)

    def drive_c(self):
        return self.prefix / 'drive_c'

    def download(self, url, name):
        self.downloads.mkdir(parents=True, exist_ok=True)
        target = self.downloads / name
        if not target.is_file():
            print(f'Downloading {url}', flush=True)
            partial = target.with_suffix('.part')
            try:
                with urllib.request.urlopen(url, timeout=120) as response, partial.open('wb') as out:
                    shutil.copyfileobj(response, out)
            except (OSError, http.client.HTTPException) as error:  # HTTP errors, no network, cut off
                partial.unlink(missing_ok=True)
                fail(f'could not download {url}: {error}\n'
                     f'       Download it in a browser and save it as {target}, '
                     'then run the build again.')
            partial.rename(target)
        print(f'{name} sha256 {hashlib.sha256(target.read_bytes()).hexdigest()}', flush=True)
        return target

    def python(self):
        exe = self.drive_c() / 'Python312' / 'python.exe'
        if not exe.is_file():
            if not self.prefix.exists():
                run([shutil.which('wineboot') or self.wine, *([] if shutil.which('wineboot') else ['wineboot']),
                     '--init'], env=self.env)
            installer = self.download(PYTHON_URL, f'python-{PYTHON_VERSION}-amd64.exe')
            self(installer, '/quiet', 'InstallAllUsers=0', 'TargetDir=C:\\Python312',
                 'Include_launcher=0', 'Include_test=0', 'Include_doc=0', 'Include_tcltk=0', 'PrependPath=0')
            if not exe.is_file():
                fail(f'Windows Python did not install into {exe}.')
        return exe

    def iscc(self):
        """Inno Setup's compiler, installed into the prefix the first time it is needed."""
        compiler = self.installed_iscc()
        if compiler is None:
            installer = self.download(INNO_URL, f'innosetup-{INNO_VERSION}.exe')
            self(installer, '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/SP-', '/CURRENTUSER')
            compiler = self.installed_iscc() or next(self.drive_c().rglob('ISCC.exe'), None)
        if compiler is None:
            fail('Inno Setup did not install into the Wine prefix.')
        return compiler

    def installed_iscc(self):
        # /CURRENTUSER installs into the Wine user's AppData, an all-users
        # install into Program Files.
        for pattern in ('users/*/AppData/Local/Programs/Inno Setup 6/ISCC.exe',
                        'Program Files (x86)/Inno Setup 6/ISCC.exe',
                        'Program Files/Inno Setup 6/ISCC.exe'):
            for compiler in self.drive_c().glob(pattern):
                return compiler
        return None


def windows_path(path: Path) -> str:
    """Wine maps the host filesystem root to Z:."""
    return 'Z:' + str(path.resolve()).replace('/', '\\')


def stage_ocr_tools(args):
    """Copy staged Windows Tesseract/Ghostscript into build/ocr-tools for the spec."""
    staged = ROOT / 'build' / 'ocr-tools'
    shutil.rmtree(staged, ignore_errors=True)
    if not (args.tesseract or args.ghostscript):
        return
    if not (args.tesseract and args.ghostscript):
        fail('pass both --tesseract and --ghostscript to bundle OCR tools.')
    for name, source, required in (
            ('tesseract', args.tesseract, ('tesseract.exe', 'tessdata/eng.traineddata')),
            ('ghostscript', args.ghostscript, ('bin/gswin64c.exe', 'bin/gsdll64.dll'))):
        source = Path(source)
        missing = [item for item in required if not (source / item).is_file()]
        if missing:
            fail(f'--{name} {source} is missing {", ".join(missing)}.')
        shutil.copytree(source, staged / name)


def build_windows_via_wine(args):
    stage_ocr_tools(args)  # Validate inputs before any slow download or Wine setup.
    wine = Wine()
    if not args.skip_tests:
        # The Linux test suite covers the code; Windows-only behaviour is exercised
        # by the installed-app validation on real Windows. Run it before the slow
        # Wine work, in the Linux build venv: the host Python lacks dependencies.
        tests_py = linux_venv(args, ROOT / 'build' / 'linux-venv')
        run([tests_py, '-m', 'unittest', 'discover', '-q'], cwd=ROOT,
            env=build_env(args, QT_QPA_PLATFORM='offscreen'))
    python = wine.python()
    venv = ROOT / 'build' / 'win-venv'
    py = venv / 'Scripts' / 'python.exe'
    ensure_venv(venv, fresh=args.fresh_venv,
                usable=lambda: py.is_file() and wine(py, '-c', 'import pip', check=False) == 0,
                create=lambda: wine(python, '-m', 'venv', windows_path(venv)),
                pip=lambda *arguments, **options: wine(py, '-m', 'pip', *arguments, cwd=ROOT, **options),
                pip_path=windows_path)
    wine(py, 'packaging\\windows\\make-version-info.py', cwd=ROOT)
    shutil.rmtree(ROOT / 'build' / 'SummitFormConverter', ignore_errors=True)
    shutil.rmtree(ROOT / 'dist' / 'SummitFormConverter', ignore_errors=True)
    wine(py, '-m', 'PyInstaller', '--noconfirm', '--clean', 'packaging\\windows\\summit.spec', cwd=ROOT)
    exe = ROOT / 'dist' / 'SummitFormConverter' / 'SummitFormConverter.exe'
    if not exe.is_file():
        fail(f'PyInstaller did not produce {exe}.')
    # The in-bundle self-test runs headless; the GUI smoke test needs real Windows.
    wine(exe, '--summit-selftest', cwd=ROOT)
    wine(wine.iscc(), '/Qp', f'/DAppVersion={__version__}', 'packaging\\windows\\summit.iss', cwd=ROOT)
    setup = ROOT / 'dist' / f'SummitFormConverter-{__version__}-setup.exe'
    if not setup.is_file():
        fail(f'Inno Setup did not produce {setup}.')
    print(f'{hashlib.sha256(setup.read_bytes()).hexdigest()}  {setup.name}')
    print('Built under Wine: validate this installer on real Windows before release.')


# --- entry point -------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('target', choices=('linux', 'windows'))
    parser.add_argument('--skip-tests', action='store_true', help='Skip the unit tests before freezing.')
    parser.add_argument('--live-settings', action='store_true',
                        help='Run the tests and the smoke check against your own Summit settings and '
                             'sign-in. By default the build uses a clean settings folder, so it neither '
                             'depends on nor changes what you have set up.')
    parser.add_argument('--wsl-build', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--fresh-venv', action='store_true',
                        help='Rebuild the build venvs from scratch. By default they are kept and only '
                             'out-of-date packages are updated (use this for release builds).')
    parser.add_argument('--reuse-venv', action='store_true', help=argparse.SUPPRESS)  # Now the default.
    parser.add_argument('--overwrite', action='store_true',
                        help='Linux: replace an existing portable archive of this version in dist/ '
                             '(without it the build stops before starting).')
    parser.add_argument('--python', default=sys.executable,
                        help='Host Python used for the build venv/tests (default: this one).')
    parser.add_argument('--tesseract', type=Path, help='Windows only: staged Tesseract directory to bundle.')
    parser.add_argument('--ghostscript', type=Path, help='Windows only: staged Ghostscript directory to bundle.')
    args = parser.parse_args(argv)
    if platform.machine().lower() not in ('x86_64', 'amd64'):
        fail(f'builds target x86-64; this host is {platform.machine()}.')
    current = host()
    if args.target == 'linux':
        if args.tesseract or args.ghostscript:
            fail('--tesseract/--ghostscript apply to Windows builds; Linux uses system OCR tools.')
        (build_linux_native if current == 'linux' else build_linux_via_wsl
         if current == 'windows' else lambda _: fail(f'cannot build Linux on {current}.'))(args)
    else:
        if current == 'windows':
            if args.tesseract or args.ghostscript:
                fail('on Windows, bundle OCR tools with packaging/windows/build-source-zip.py instead.')
            build_windows_native(args)
        elif current == 'linux':
            build_windows_via_wine(args)
        else:
            fail(f'cannot build Windows on {current}.')


if __name__ == '__main__':
    main()
