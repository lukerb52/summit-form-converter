"""Offline checks for release.sh / release.bat (nothing is built, pushed or published)."""
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
RELEASE = runpy.run_path(str(ROOT / 'packaging' / 'release.py'), run_name='release')
VERSION = RELEASE['__version__']
TAG = f'v{VERSION}'
SLUG = 'lukerb52/summit-form-converter'


class ReleaseHelperTests(unittest.TestCase):
    def test_wrappers_call_the_driver(self):
        posix = (ROOT / 'release.sh').read_text(encoding='utf-8')
        self.assertTrue(posix.startswith('#!/bin/sh'))
        self.assertIn('packaging/release.py "$@"', posix)
        batch = (ROOT / 'release.bat').read_bytes()
        self.assertIn(b'packaging\\release.py %*', batch)
        self.assertIn(b'\r\n', batch, 'Windows batch files need CRLF line endings')

    def test_repo_slug(self):
        slug = RELEASE['repo_slug']
        for url in ('https://github.com/lukerb52/summit-form-converter',
                    'https://github.com/lukerb52/summit-form-converter.git',
                    'git@github.com:lukerb52/summit-form-converter.git'):
            self.assertEqual(slug(url), SLUG)
        self.assertIsNone(slug('ssh://git@lan-server/srv/summit.git'))
        self.assertIsNone(slug(None))

    def test_checksums_replace_keep_and_add(self):
        notes = ('# Summit 9\n\n## Checksums\n\n```\naaa  old.exe\nbbb  kept.whl\n```\n\n'
                 'Verify with sha256sum.\n')
        updated = RELEASE['with_checksums'](notes, {'old.exe': 'ccc', 'new.tar.xz': 'ddd'})
        self.assertIn('```\nccc  old.exe\nbbb  kept.whl\nddd  new.tar.xz\n```', updated)
        self.assertTrue(updated.endswith('Verify with sha256sum.\n'))
        self.assertNotIn('aaa', updated)
        added = RELEASE['with_checksums']('# Summit 9\n', {'a.whl': 'eee'})
        self.assertTrue(added.endswith('## Checksums\n\n```\neee  a.whl\n```\n'))

    def test_artifacts_for_this_version_only(self):
        with tempfile.TemporaryDirectory() as folder:
            dist = Path(folder)
            for name in (f'SummitFormConverter-{VERSION}-setup.exe', 'SummitFormConverter-0.1.0-setup.exe',
                         f'SummitFormConverter-{VERSION}-linux-x86_64-glibc2.35.tar.xz',
                         f'summit_form_converter-{VERSION}-py3-none-any.whl',
                         f'summit-form-converter-{VERSION}.tar.gz', 'notes.txt'):
                (dist / name).write_bytes(b'x')
            found = RELEASE['artifacts'](dist)
        self.assertEqual(sorted(found), ['linux', 'source', 'wheel', 'windows'])
        self.assertEqual([p.name for p in found['windows']], [f'SummitFormConverter-{VERSION}-setup.exe'])


class ReleaseFlowTests(unittest.TestCase):
    """main() against a fake git and gh: what it would run, never running it."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dist = Path(folder.name) / 'dist'
        self.dist.mkdir()
        self.files = [f'SummitFormConverter-{VERSION}-setup.exe', f'summit_form_converter-{VERSION}-py3-none-any.whl']
        for name in self.files:
            (self.dist / name).write_bytes(name.encode())
        self.notes = Path(folder.name) / 'notes.md'
        self.notes.write_text(f'# Summit Form Converter {VERSION}\n\nNew things.\n', encoding='utf-8')
        self.release_exists = False
        self.commands = []

    def output(self, command, **_):
        line = ' '.join(str(part) for part in command)
        answers = {
            'gh auth status': '',
            'git remote get-url origin': f'https://github.com/{SLUG}.git',
            'git branch --show-current': 'master',
            'git status --porcelain --untracked-files=no': '',
            'git rev-parse HEAD': 'c0ffee' * 6 + 'c0ff',
            'git rev-parse --short HEAD': 'c0ffee1',
            'git ls-remote --tags origin': '',
        }
        for prefix, answer in answers.items():
            if line.startswith(prefix):
                return answer
        if line.startswith(f'gh release view {TAG}'):
            if '--jq .url' in line:
                return f'https://github.com/{SLUG}/releases/tag/{TAG}'
            return '{}' if self.release_exists else None
        return None                 # no local tag, no build tool probe

    def run_main(self, *arguments):
        def run(command, **_):
            self.commands.append([str(part) for part in command])
            return 0
        main = RELEASE['main']
        names = {'output': self.output, 'run': run}
        saved = {name: main.__globals__[name] for name in names}
        main.__globals__.update(names)
        try:
            with patch('shutil.which', return_value='/usr/bin/gh'), patch('builtins.print'):
                return main(['--no-build', '--dist', str(self.dist), '--notes', str(self.notes), *arguments])
        finally:
            main.__globals__.update(saved)

    def test_dry_run_checks_and_writes_notes_but_pushes_nothing(self):
        self.assertEqual(self.run_main('--dry-run'), 0)
        ran = [' '.join(command) for command in self.commands]
        self.assertTrue(all('release_check.py' in line for line in ran), ran)
        self.assertTrue(any(self.files[1] in line for line in ran))
        notes = (self.dist / f'release-notes-{VERSION}.md').read_text(encoding='utf-8')
        self.assertIn('New things.', notes)
        for name in self.files:
            self.assertIn(f'  {name}\n', notes)

    def test_publish_tags_pushes_then_creates_the_release(self):
        self.assertEqual(self.run_main('--yes'), 0)
        ran = [command for command in self.commands if 'release_check.py' not in ' '.join(command)]
        self.assertEqual(ran[0][:3], ['git', 'tag', '-a'])
        self.assertEqual(ran[1], ['git', 'push', 'origin', 'HEAD:refs/heads/master'])
        self.assertEqual(ran[2], ['git', 'push', 'origin', f'refs/tags/{TAG}'])
        create = ran[3]
        self.assertEqual(create[:4], ['gh', 'release', 'create', TAG])
        for name in self.files:
            self.assertIn(str(self.dist / name), create)
        self.assertIn('--verify-tag', create)
        self.assertEqual(create[create.index('--repo') + 1], SLUG)

    def test_an_existing_release_needs_append(self):
        self.release_exists = True
        with self.assertRaises(SystemExit) as stop, patch('sys.stderr'):
            self.run_main('--yes')
        self.assertIn('--append', str(stop.exception))
        self.assertFalse(self.commands)
        self.assertEqual(self.run_main('--yes', '--append'), 0)
        ran = [command for command in self.commands if 'release_check.py' not in ' '.join(command)]
        self.assertEqual([command[:3] for command in ran], [['gh', 'release', 'upload'], ['gh', 'release', 'edit']])


if __name__ == '__main__':
    unittest.main()
