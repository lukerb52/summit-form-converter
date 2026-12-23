"""Release tarballs and AUR preparation must match the source version and licence."""
import argparse
import importlib.util
import io
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def _load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'packaging' / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


release_check = _load('release_check')
prepare_aur = _load('prepare_aur')
SRC_LAYOUT = '[project]\nlicense="GPL-3.0-or-later"\n[tool.setuptools]\npackage-dir = { "" = "src" }\n'


class SourceArtifactTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def archive(self, folder_version='1.0.0', code_version='1.0.0', licence=None, extra=None, files=None):
        target = self.root / f'summit-form-converter-{folder_version}.tar.gz'
        files = files if files is not None else {
            'src/appinfo.py': f"__version__ = '{code_version}'\n", 'src/main.py': '',
            'pyproject.toml': SRC_LAYOUT}
        files = {'LICENSE': licence if licence is not None else (ROOT / 'LICENSE').read_text(), **files}
        files.update(extra or {})
        with tarfile.open(target, 'w:gz') as archive:
            for name, text in files.items():
                info = tarfile.TarInfo(f'summit-form-converter-{folder_version}/{name}')
                data = text.encode()
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
        return target

    def findings(self, artifact):
        findings = []
        release_check.inspect_tarball(artifact, lambda code, text, **kwargs: findings.append(code))
        return findings

    def test_matching_source_archive_passes(self):
        self.assertEqual(self.findings(self.archive()), [])

    def test_old_tag_cannot_be_mislabeled_with_working_tree_version(self):
        self.assertIn('source_version', self.findings(self.archive('1.1.0', '1.0.0')))

    def test_modules_must_be_where_pyproject_puts_them(self):
        flat = {'appinfo.py': "__version__ = '1.0.0'\n", 'main.py': '',
                'pyproject.toml': '[project]\nlicense="GPL-3.0-or-later"\n'}
        self.assertEqual(self.findings(self.archive(files=flat)), [])
        misplaced = dict(flat, **{'pyproject.toml': SRC_LAYOUT})
        self.assertIn('source_archive', self.findings(self.archive(files=misplaced)))

    def test_release_archive_holds_the_checkout_layout(self):
        builder = (ROOT / 'packaging' / 'make-source-tarball.sh').read_text(encoding='utf-8')
        self.assertIn('src/appinfo.py', builder)
        self.assertIn('src/[a-z_]+', builder)
        self.assertIn('packaging/release_check.py --artifact', builder)

    def test_wrong_licence_fails(self):
        self.assertIn('source_license', self.findings(self.archive(licence='not the GPL')))

    def test_private_samples_cannot_enter_source_release(self):
        self.assertIn('private_artifact', self.findings(self.archive(extra={'example_pdfs/customer.pdf': 'private'})))

    def test_aur_recipe_contains_real_checksum_and_source_url(self):
        archive = self.archive()
        output = self.root / 'aur'
        with patch.object(prepare_aur.subprocess, 'run') as runner:
            runner.return_value.returncode = 0
            runner.return_value.stdout = 'pkgbase = summit-form-converter\n'
            prepare_aur.prepare(archive, 'https://downloads.test.org/releases/app.tar.gz',
                                'https://downloads.test.org/summit', output)
        recipe = (output / 'PKGBUILD').read_text()
        self.assertNotIn("sha256sums=('SKIP')", recipe)
        self.assertNotIn('example.invalid', recipe)
        self.assertIn('https://downloads.test.org/releases/app.tar.gz', recipe)
        self.assertTrue((output / '.SRCINFO').is_file())
        with self.assertRaisesRegex(ValueError, 'overwrite'):
            prepare_aur.prepare(archive, 'https://downloads.test.org/a', 'https://downloads.test.org', output)

    def test_publication_rejects_placeholders_and_credentials(self):
        for url in ('https://example.invalid/app', 'http://downloads.test.org/a',
                    'https://user:password@downloads.test.org/a', 'https://localhost/a'):
            with self.subTest(url=url), self.assertRaises(argparse.ArgumentTypeError):
                prepare_aur.public_url(url)


if __name__ == '__main__':
    unittest.main()
