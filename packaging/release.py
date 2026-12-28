#!/usr/bin/env python3
"""Make a GitHub release of Summit Form Converter (maintainer tool).

    ./release.sh   [options]     (Linux)
    release.bat    [options]     (Windows)

The version is ``__version__`` in src/appinfo.py and the tag is ``v<version>``.
In order, it:

1. Checks before touching anything: gh is installed and signed in, the branch is
   master, nothing tracked is uncommitted, RELEASE_NOTES.md and CHANGELOG.md name
   this version, and the tag and release don't exist yet (or, with --append, that
   the release does).
2. Builds what is missing from dist/. Files already there are reused, so a rerun
   after a failure doesn't build everything again; delete a file to rebuild it.
     wheel    summit_form_converter-<v>-py3-none-any.whl
     source   summit-form-converter-<v>.tar.gz        (packaging/make-source-tarball.sh)
     linux    SummitFormConverter-<v>-linux-x86_64-glibc<g>.tar.xz   (build-linux)
     windows  SummitFormConverter-<v>-setup.exe       (build-windows; under Wine on Linux)
   With --ci, the Windows installer and the Linux archive come from the GitHub
   Actions runs the tag push starts instead: built on real Windows (and validated
   by installing it), and on Ubuntu 22.04's older glibc. Only the wheel is built here.
3. Runs packaging/release_check.py --public on the wheel and the source tarball,
   and puts fresh SHA-256 sums into the release notes' "## Checksums" block. That
   goes into the published notes only; RELEASE_NOTES.md isn't modified.
4. Shows what it will publish and asks. Then it tags HEAD, pushes the branch and the
   tag, and runs ``gh release create``. With --append, it uploads to the existing
   release and adds the new sums to its notes. This is how a second machine adds
   the files it built.

--dry-run stops before anything leaves this computer: nothing is tagged or pushed.
"""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from appinfo import __version__  # noqa: E402

TARGETS = ('wheel', 'source', 'linux', 'windows')
BRANCH = 'master'
TITLE = 'Summit Form Converter {version}'
# The GitHub Actions workflows a tag push starts, and the artifacts this script takes.
CI_RUNS = {
    'linux': ('linux-portable.yml', 'linux-portable-x86_64'),
    'windows': ('windows-installer.yml', 'summit-windows-unsigned-windows-2022-{sha}'),
}


def say(message=''):
    print(message, flush=True)


def fail(message):
    sys.exit(f'release: {message}')


def run(command, *, check=True, capture=False, cwd=ROOT, env=None):
    """Run a command (echoed); with ``capture`` return its stdout, else its exit code."""
    command = [str(part) for part in command]
    if not capture:
        say('+ ' + ' '.join(command))
    result = subprocess.run(command, cwd=cwd, env=env, text=True,
                            stdout=subprocess.PIPE if capture else None,
                            stderr=subprocess.PIPE if capture else None)
    if check and result.returncode:
        detail = (result.stderr or '').strip() if capture else ''
        fail(f'{" ".join(command[:3])} failed ({result.returncode}){": " + detail if detail else ""}')
    return result.stdout.strip() if capture else result.returncode


def output(command, **options):
    """stdout of a command, or None when it fails."""
    try:
        result = subprocess.run([str(part) for part in command], cwd=ROOT, text=True,
                                capture_output=True, **options)
    except OSError:
        return None
    return result.stdout.rstrip() if result.returncode == 0 else None


# --- what is being released ---------------------------------------------------

def tag_name(version=__version__):
    return f'v{version}'


def repo_slug(url):
    """owner/name from a GitHub remote URL (https or ssh), else None."""
    match = re.search(r'github\.com[:/]+([^/\s]+)/([^/\s]+?)(?:\.git)?/?$', url or '')
    return f'{match.group(1)}/{match.group(2)}' if match else None


def default_targets(host):
    """What this host builds unless --only says otherwise."""
    if host == 'windows':
        # Linux would need WSL and the source tarball a POSIX sh; ask with --only.
        return ['wheel', 'windows'] + (['source'] if shutil.which('sh') else [])
    return list(TARGETS)


def artifacts(dist, version=__version__):
    """The release files for ``version`` in ``dist``: {target: [paths]}."""
    found = {
        'wheel': sorted(dist.glob(f'summit_form_converter-{version}-py3-none-any.whl')),
        'source': sorted(dist.glob(f'summit-form-converter-{version}.tar.gz')),
        'linux': sorted(dist.glob(f'SummitFormConverter-{version}-linux-*.tar.xz')),
        'windows': sorted(dist.glob(f'SummitFormConverter-{version}-setup.exe')),
        'arch': sorted(dist.glob(f'summit-form-converter-{version}-*.pkg.tar.zst')),
    }
    return {target: paths for target, paths in found.items() if paths}


def sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for block in iter(lambda: handle.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def with_checksums(notes, sums):
    """``notes`` with ``sums`` ({file name: sha256}) in its "## Checksums" code block.

    Lines for other files stay (so --append adds to what the release already lists);
    a line for the same file name is replaced. Without the section, one is added.
    """
    lines = {}
    match = re.search(r'(^## Checksums[^\n]*\n(?:(?!^## ).)*?)```[^\n]*\n(.*?)```', notes, re.S | re.M)
    if match:
        for line in match.group(2).splitlines():
            parts = line.split()
            if len(parts) == 2:
                lines[parts[1]] = parts[0]
    lines.update(sums)
    block = '```\n' + ''.join(f'{digest}  {name}\n' for name, digest in lines.items()) + '```'
    if match:
        return notes[:match.end(1)] + block + notes[match.end():]
    return notes.rstrip() + '\n\n## Checksums\n\n' + block + '\n'


# --- checks -------------------------------------------------------------------

def preflight(args, tag, remote_url):
    """Everything that would stop the release, as a list of problems (empty = go)."""
    problems = []
    if not shutil.which('gh'):
        problems.append('gh (GitHub CLI) is not installed: https://cli.github.com')
    elif output(['gh', 'auth', 'status']) is None:
        problems.append('gh is not signed in: run "gh auth login"')
    if not repo_slug(remote_url):
        problems.append(f'remote {args.remote!r} is not a GitHub repository ({remote_url or "missing"})')
    branch = output(['git', 'branch', '--show-current'])
    if branch != BRANCH and not args.allow_branch:
        problems.append(f'on branch {branch!r}, not {BRANCH!r} (--allow-branch to release from it)')
    dirty = output(['git', 'status', '--porcelain', '--untracked-files=no'])
    if dirty and not args.allow_dirty:
        problems.append('uncommitted changes (commit them; a release is built from the commit):\n    '
                        + dirty.replace('\n', '\n    '))
    notes = Path(args.notes)
    if not notes.is_file():
        problems.append(f'{notes} is missing')
    elif __version__ not in notes.read_text(encoding='utf-8').split('\n', 1)[0]:
        problems.append(f'the first line of {notes} does not name {__version__}')
    changelog = ROOT / 'CHANGELOG.md'
    if changelog.is_file() and f'[{__version__}]' not in changelog.read_text(encoding='utf-8'):
        problems.append(f'CHANGELOG.md has no [{__version__}] section')
    head = output(['git', 'rev-parse', 'HEAD'])
    local = output(['git', 'rev-parse', f'refs/tags/{tag}^{{commit}}'])
    if local and local != head and not args.append:
        problems.append(f'tag {tag} already exists here on another commit ({local[:9]}); bump '
                        '__version__ in src/appinfo.py, or delete the tag')
    return problems


def remote_state(args, tag, slug):
    """(the commit the remote's tag points at or None, whether the GitHub release exists)."""
    refs = {}
    for line in (output(['git', 'ls-remote', '--tags', args.remote, f'refs/tags/{tag}',
                         f'refs/tags/{tag}^{{}}']) or '').splitlines():
        commit, _, ref = line.partition('\t')
        refs[ref.strip()] = commit
    # An annotated tag lists the tag object and, peeled (^{}), the commit it names.
    remote_commit = refs.get(f'refs/tags/{tag}^{{}}') or refs.get(f'refs/tags/{tag}')
    exists = output(['gh', 'release', 'view', tag, '--repo', slug, '--json', 'tagName']) is not None
    return remote_commit, exists


# --- building -----------------------------------------------------------------

class Builder:
    def __init__(self, args, dist):
        self.args, self.dist = args, dist
        self.tested = args.skip_tests

    def build_flags(self):
        flags = ['--skip-tests'] if self.tested else []
        if self.args.fresh_venv:
            flags.append('--fresh-venv')
        self.tested = True          # build.py runs the suite once; later builds skip it
        return flags

    def wheel(self):
        self.dist.mkdir(parents=True, exist_ok=True)
        self.clean_setuptools()     # a stale build/lib would put deleted modules in the wheel
        try:
            self._wheel()
        finally:
            self.clean_setuptools()

    @staticmethod
    def clean_setuptools():
        for leftover in (ROOT / 'build' / 'lib', *ROOT.glob('build/bdist.*'), *ROOT.glob('src/*.egg-info')):
            shutil.rmtree(leftover, ignore_errors=True)

    def _wheel(self):
        with tempfile.TemporaryDirectory(prefix='summit-wheel-') as out:
            # The checkout's build/ folder imports as a namespace package; ask for the tool.
            probe = 'import importlib.util as u, sys; sys.exit(u.find_spec("build.__main__") is None)'
            if output([sys.executable, '-c', probe]) is not None:
                run([sys.executable, '-m', 'build', '--wheel', '--outdir', out])
            else:
                run([sys.executable, '-m', 'pip', 'wheel', '--no-deps', '--wheel-dir', out, '.'])
            for wheel in Path(out).glob('*.whl'):
                shutil.move(str(wheel), self.dist / wheel.name)

    def source(self):
        sh = shutil.which('sh')
        if not sh:
            fail('the source tarball needs a POSIX sh (Git for Windows has one)')
        run([sh, 'packaging/make-source-tarball.sh', 'HEAD', self.dist],
            env=dict(os.environ, PYTHON=sys.executable))

    def linux(self):
        run([sys.executable, 'packaging/build.py', 'linux', *self.build_flags()])

    def windows(self):
        run([sys.executable, 'packaging/build.py', 'windows', *self.build_flags()])

    def tests(self):
        """The suite, when no build.py call runs it (only the wheel or tarball is built)."""
        if self.tested:
            return
        run([sys.executable, '-m', 'unittest', 'discover', '-q'],
            env=dict(os.environ, QT_QPA_PLATFORM='offscreen'))
        self.tested = True


def from_ci(args, tag, slug, dist, targets):
    """Wait for the tag's workflow runs and copy their installers into dist/."""
    sha = output(['git', 'rev-parse', f'refs/tags/{tag}^{{commit}}'])
    for target in targets:
        workflow, artifact = CI_RUNS[target]
        artifact = artifact.format(sha=sha)
        run_id = None
        for _ in range(40):                      # a run can take a minute to appear
            run_id = output(['gh', 'run', 'list', '--repo', slug, '--workflow', workflow,
                             '--branch', tag, '--limit', '1', '--json', 'databaseId',
                             '--jq', '.[0].databaseId'])
            if run_id:
                break
            time.sleep(6)
        if not run_id:
            fail(f'no {workflow} run started for {tag}; see https://github.com/{slug}/actions')
        say(f'Waiting for {workflow} (run {run_id}); this takes a while.')
        if run(['gh', 'run', 'watch', run_id, '--repo', slug, '--exit-status', '--interval', '30'],
               check=False):
            fail(f'{workflow} failed: https://github.com/{slug}/actions/runs/{run_id}')
        with tempfile.TemporaryDirectory(prefix='summit-ci-') as out:
            run(['gh', 'run', 'download', run_id, '--repo', slug, '--name', artifact, '--dir', out])
            wanted = artifacts(Path(out))
            for kind in ([target, 'source'] if target == 'linux' else [target]):
                for path in wanted.get(kind, []):
                    if not (dist / path.name).exists():
                        dist.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(path, dist / path.name)
                        say(f'Took {path.name} from the {workflow} run.')


# --- the release --------------------------------------------------------------

def confirm(args, question):
    if args.yes:
        return
    if not sys.stdin.isatty():
        fail(f'{question} — no terminal to answer on; pass --yes')
    if input(f'{question} [y/N] ').strip().lower() not in ('y', 'yes'):
        fail('stopped; nothing more was done.')


def push(args, tag):
    if not output(['git', 'rev-parse', '--verify', '--quiet', f'refs/tags/{tag}']):
        run(['git', 'tag', '-a', tag, '-m', TITLE.format(version=__version__)])
    run(['git', 'push', args.remote, f'HEAD:refs/heads/{BRANCH}' if not args.allow_branch else 'HEAD'])
    run(['git', 'push', args.remote, f'refs/tags/{tag}'])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--only', help=f'Comma-separated targets to build here: {",".join(TARGETS)} '
                                       '(default: everything this host builds).')
    parser.add_argument('--ci', action='store_true',
                        help='Take the Windows installer and Linux archive from the GitHub Actions runs '
                             'the tag push starts; build only the wheel here.')
    parser.add_argument('--no-build', action='store_true', help='Publish only what is already in dist/.')
    parser.add_argument('--append', action='store_true',
                        help='Add files to the existing release for this version (a second machine\'s builds).')
    parser.add_argument('--clobber', action='store_true', help='With --append, replace files of the same name.')
    parser.add_argument('--draft', action='store_true', help='Publish as a draft to look over on GitHub first.')
    parser.add_argument('--skip-tests', action='store_true', help='Do not run the test suite.')
    parser.add_argument('--fresh-venv', action='store_true', help='Rebuild the build venvs from scratch.')
    parser.add_argument('--notes', default=str(ROOT / 'RELEASE_NOTES.md'), help='Release notes (Markdown).')
    parser.add_argument('--dist', default=str(ROOT / 'dist'), help='Where release files are built and found.')
    parser.add_argument('--remote', default='origin', help='Git remote of the GitHub repository.')
    parser.add_argument('--packs-root', default=next(
        (str(path) for path in (ROOT.parent / 'sfp-content-packs' / 'packs', ROOT.parent / 'sfp_content_packs' / 'packs')
         if path.is_dir()), None), help='Pack inventory release_check reviews (default: the sibling checkout).')
    parser.add_argument('--allow-dirty', action='store_true', help='Release with uncommitted changes.')
    parser.add_argument('--allow-branch', action='store_true', help=f'Release from a branch other than {BRANCH}.')
    parser.add_argument('--dry-run', action='store_true', help='Check and build, but tag, push and publish nothing.')
    parser.add_argument('-y', '--yes', action='store_true', help='Do not ask before pushing and publishing.')
    args = parser.parse_args(argv)
    os.chdir(ROOT)
    dist = Path(args.dist).resolve()
    tag = tag_name()
    host = 'windows' if os.name == 'nt' else 'linux'
    if args.only:
        targets = [t.strip() for t in args.only.split(',') if t.strip()]
        unknown = sorted(set(targets) - set(TARGETS))
        if unknown:
            fail(f'unknown target {", ".join(unknown)}; choose from {", ".join(TARGETS)}')
    else:
        targets = ['wheel'] if args.ci else default_targets(host)
    if args.ci and args.append:
        fail('--ci makes a new release; --append adds to one')
    if args.clobber and not args.append:
        fail('--clobber only applies with --append')

    remote_url = output(['git', 'remote', 'get-url', args.remote])
    slug = repo_slug(remote_url)
    say(f'Release {tag} of {slug or "?"} from {output(["git", "rev-parse", "--short", "HEAD"])} '
        f'({"append" if args.append else "new release"}{", draft" if args.draft else ""}'
        f'{", dry run" if args.dry_run else ""})')
    problems = preflight(args, tag, remote_url)
    if not problems:
        remote_commit, exists = remote_state(args, tag, slug)
        head = output(['git', 'rev-parse', 'HEAD'])
        if args.append and not exists:
            problems.append(f'there is no {tag} release to add to; leave out --append')
        if not args.append and exists:
            problems.append(f'the {tag} release already exists: --append adds files to it, or bump '
                            '__version__ in src/appinfo.py')
        if not args.append and remote_commit and remote_commit != head:
            problems.append(f'{args.remote} already has tag {tag} on another commit ({remote_commit[:9]})')
        if args.append and remote_commit and remote_commit != head:
            say(f'note: {tag} is {remote_commit[:9]}, not HEAD; the files you add should come from that commit.')
    if problems:
        fail('cannot release yet:\n  - ' + '\n  - '.join(problems))

    if args.ci:
        if args.dry_run:
            say(f'Dry run: would push {tag}, wait for {", ".join(w for w, _ in CI_RUNS.values())} and '
                'take their files.')
        else:
            confirm(args, f'Tag {tag} and push it (this starts the CI builds)?')
            push(args, tag)

    builder = Builder(args, dist)
    if not args.no_build:
        have = artifacts(dist)
        building = [target for target in targets if target not in have]
        if building and not {'linux', 'windows'} & set(building):
            builder.tests()         # build.py runs the suite itself; the wheel and tarball don't
        for target in targets:
            if target in have:
                say(f'{target}: using {", ".join(p.name for p in have[target])} (delete it to rebuild)')
                continue
            if target == 'windows' and host == 'linux':
                say('windows: building under Wine; check this installer on real Windows before you '
                    'publish (or use --ci).')
            getattr(builder, target)()
    if args.ci and not args.dry_run:
        from_ci(args, tag, slug, dist, list(CI_RUNS))

    found = artifacts(dist)
    if 'linux' in found and len(found['linux']) > 1:
        fail('dist/ holds several Linux archives of this version; keep one:\n    '
             + '\n    '.join(p.name for p in found['linux']))
    files = [path for paths in found.values() for path in paths]
    if not files:
        fail(f'nothing to publish: dist/ has no files for {__version__}')
    for kind in ('wheel', 'source'):
        for path in found.get(kind, []):
            run([sys.executable, 'packaging/release_check.py', '--public', '--artifact', path,
                 *(['--packs-root', args.packs_root] if args.packs_root else [])])
    sums = {path.name: sha256(path) for path in files}
    if args.append:
        body = output(['gh', 'release', 'view', tag, '--repo', slug, '--json', 'body', '--jq', '.body']) or ''
    else:
        body = Path(args.notes).read_text(encoding='utf-8')
    notes_file = dist / f'release-notes-{__version__}.md'
    notes_file.write_text(with_checksums(body, sums), encoding='utf-8')

    say('')
    say(f'{"Add to" if args.append else "Publish"} {TITLE.format(version=__version__)} ({tag}):')
    for path in files:
        say(f'  {path.name:<62} {path.stat().st_size / 1e6:8.1f} MB  {sums[path.name][:12]}')
    missing = [t for t in TARGETS if t not in found]
    if missing and not args.append:
        say(f'  (no {", ".join(missing)}: add later with --append)')
    say(f'  notes: {notes_file}')
    if args.dry_run:
        say('\nDry run: nothing was tagged, pushed or published.')
        return 0
    confirm(args, 'Upload these files?' if args.append else
            ('Publish this release?' if args.ci else f'Tag {tag}, push it and publish this release?'))
    if args.append:
        run(['gh', 'release', 'upload', tag, *files, '--repo', slug, *(['--clobber'] if args.clobber else [])])
        run(['gh', 'release', 'edit', tag, '--repo', slug, '--notes-file', notes_file])
    else:
        if not args.ci:
            push(args, tag)
        run(['gh', 'release', 'create', tag, *files, '--repo', slug, '--verify-tag',
             '--title', TITLE.format(version=__version__), '--notes-file', notes_file,
             *(['--draft'] if args.draft else [])])
    url = output(['gh', 'release', 'view', tag, '--repo', slug, '--json', 'url', '--jq', '.url'])
    say(f'\nDone: {url or f"https://github.com/{slug}/releases/tag/{tag}"}')
    if 'source' in found:
        source = found['source'][0]
        say('For the AUR, next:\n'
            f'  python packaging/prepare_aur.py --archive dist/{source.name} \\\n'
            f'      --source-url https://github.com/{slug}/releases/download/{tag}/{source.name} \\\n'
            f'      --homepage https://github.com/{slug} --output dist/aur-{__version__}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
