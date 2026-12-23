"""Release preflight tests use synthetic temporary files only."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

_spec = importlib.util.spec_from_file_location(
    'release_check', Path(__file__).resolve().parents[1] / 'packaging' / 'release_check.py')
release_check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(release_check)

GPL3 = ('GNU GENERAL PUBLIC LICENSE\nVersion 3, 29 June 2007\n\nTERMS AND CONDITIONS\n'
        'synthetic body\n\nEND OF TERMS AND CONDITIONS\n')
METADATA = 'Metadata-Version: 2.4\nName: example\nLicense-Expression: GPL-3.0-or-later\n'


class ReleaseCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / 'pyproject.toml').write_text(
            '[project]\nname="example"\nlicense="GPL-3.0-or-later"\n'
            '[tool.setuptools]\npy-modules=["app"]\n', encoding='utf-8')
        (self.root / 'LICENSE').write_text(GPL3, encoding='utf-8')
        (self.root / 'app.py').write_text('', encoding='utf-8')
        self.packs = self.root / 'packs'
        self.packs.mkdir()
        (self.packs / 'manifest.json').write_text('{"license":"LicenseRef-Summit-Commercial"}', encoding='utf-8')

    def artifact(self, names, suffix='.whl', licensed=True):
        path = self.root / ('artifact' + suffix)
        with zipfile.ZipFile(path, 'w') as archive:
            for name in names:
                archive.writestr(name, '{}')
            if licensed and suffix == '.whl':
                archive.writestr('example.dist-info/licenses/LICENSE', GPL3)
                archive.writestr('example.dist-info/METADATA', METADATA)
        return path

    def check(self, **kwargs):
        return release_check.check_release(self.root, packs_root=self.packs, **kwargs)

    def test_safe_archive_and_public(self):
        report = self.check(public=True, artifact=self.artifact(['app.py']))
        self.assertTrue(report['ok'], report['findings'])
        self.assertIn('pyqt_review', [f['code'] for f in report['findings']])

    def test_non_gpl_application_licence_fails_public(self):
        (self.root / 'pyproject.toml').write_text(
            '[project]\nname="example"\nlicense="MIT"\n[tool.setuptools]\npy-modules=["app"]\n', encoding='utf-8')
        report = self.check(public=True, artifact=self.artifact(['app.py']))
        self.assertFalse(report['ok'])
        self.assertIn('application_license_metadata', [f['code'] for f in report['findings']])

    def test_licence_file_must_be_the_gpl_text(self):
        (self.root / 'LICENSE').write_text('Some other licence', encoding='utf-8')
        report = self.check(public=True, artifact=self.artifact(['app.py']))
        self.assertFalse(report['ok'])
        self.assertIn('application_license_file', [f['code'] for f in report['findings']])

    def test_wheel_must_carry_gpl_licence_and_expression(self):
        report = self.check(public=True, artifact=self.artifact(['app.py'], licensed=False))
        self.assertFalse(report['ok'])
        self.assertIn('wheel_license', [f['code'] for f in report['findings']])

    def test_proprietary_pack_inside_app_artifact_is_blocked(self):
        path = self.artifact(['app.py'])
        with zipfile.ZipFile(path, 'a') as archive:
            archive.writestr('packs/x/manifest.json', '{"license":"LicenseRef-Summit-Commercial"}')
        for public in (False, True):
            report = self.check(public=public, artifact=path)
            self.assertFalse(report['ok'])
            self.assertIn('pack_in_app_artifact', [f['code'] for f in report['findings']])

    def test_commercial_pack_licence_is_resolved(self):
        self.assertFalse(release_check.pending('LicenseRef-Summit-Commercial'))
        self.assertTrue(release_check.pending('LicenseRef-Pending'))

    def test_unsafe_names(self):
        for name in ('../secret', '/absolute', 'C:/secret', 'a\\b', 'a/../b', './app.py', 'a//b', 'a\nfile'):
            with self.subTest(name=name):
                report = self.check(artifact=self.artifact(['app.py', name]))
                self.assertFalse(report['ok'])
                self.assertIn('archive_path', [f['code'] for f in report['findings']])
        for name in ('app.py', 'package/data.json', 'package/', 'example.dist-info/METADATA'):
            self.assertFalse(release_check.unsafe_name(name), name)

    def test_private_names_are_blocked_in_both_modes(self):
        for name in ('sample.PDF', 'saved.summitfc', '.summitfc/state.json',
                     'customer_outputs/result.txt', 'customers/order.json',
                     'report.xlsx', 'private_notes.txt', 'fixtures/data.json'):
            with self.subTest(name=name):
                for public in (False, True):
                    report = self.check(public=public, artifact=self.artifact(['app.py', name]))
                    self.assertFalse(report['ok'])
                    self.assertIn('private_artifact', [f['code'] for f in report['findings']])

    def test_pending_license_private_warning_public_failure(self):
        (self.packs / 'manifest.json').write_text('{"license":"LicenseRef-Pending"}', encoding='utf-8')
        artifact = self.artifact(['app.py'])
        self.assertTrue(self.check(artifact=artifact)['ok'])
        self.assertFalse(self.check(public=True, artifact=artifact)['ok'])

    def test_missing_application_license(self):
        # Remove only this test's own disposable synthetic file.
        (self.root / 'LICENSE').unlink()
        (self.root / 'pyproject.toml').write_text('[tool.setuptools]\npy-modules=["app"]\n', encoding='utf-8')
        self.assertTrue(self.check()['ok'])
        report = self.check(public=True, artifact=self.artifact(['app.py']))
        self.assertFalse(report['ok'])
        self.assertTrue({'application_license_file', 'application_license_metadata'} <=
                        {f['code'] for f in report['findings']})

    def test_declared_module_missing(self):
        (self.root / 'app.py').unlink()
        self.assertFalse(self.check()['ok'])

    def test_modules_are_found_in_the_package_dir(self):
        (self.root / 'pyproject.toml').write_text(
            '[project]\nname="example"\nlicense="GPL-3.0-or-later"\n'
            '[tool.setuptools]\npackage-dir={""="src"}\npy-modules=["app"]\n', encoding='utf-8')
        self.assertIn('missing_module', [f['code'] for f in self.check()['findings']])
        (self.root / 'src').mkdir()
        (self.root / 'app.py').rename(self.root / 'src' / 'app.py')
        self.assertTrue(self.check()['ok'])

    def test_default_root_is_the_checkout(self):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            release_check.main(['--packs-root', str(self.packs), '--json'])
        codes = [f['code'] for f in json.loads(output.getvalue())['findings']]
        self.assertNotIn('project_metadata', codes)
        self.assertNotIn('declared_modules', codes)
        self.assertNotIn('missing_module', codes)

    def test_wheel_missing_module(self):
        self.assertFalse(self.check(artifact=self.artifact(['other.py']))['ok'])

    def test_artifact_pending_manifest(self):
        path = self.artifact(['app.py'])
        with zipfile.ZipFile(path, 'a') as archive:
            archive.writestr('packs/manifest.json', '{"license":"LicenseRef-Pending"}')
        # Any pack inside the application artifact is now an error in both modes.
        self.assertFalse(self.check(artifact=path)['ok'])
        report = self.check(public=True, artifact=path)
        self.assertFalse(report['ok'])
        self.assertIn('pack_license', [f['code'] for f in report['findings']])

    def test_malformed_archive(self):
        path = self.root / 'bad.zip'
        path.write_bytes(b'not a zip')
        self.assertFalse(self.check(artifact=path)['ok'])

    def test_symlink(self):
        path = self.artifact(['app.py'])
        with zipfile.ZipFile(path, 'a') as archive:
            entry = zipfile.ZipInfo('link')
            entry.create_system = 3
            entry.external_attr = (0o120777 << 16)
            archive.writestr(entry, 'outside')
        self.assertFalse(self.check(artifact=path)['ok'])

    def test_cli_json_and_status(self):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            status = release_check.main(['--root', str(self.root), '--packs-root', str(self.packs), '--json'])
        self.assertEqual(status, 0)
        self.assertTrue(json.loads(output.getvalue())['ok'])
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(release_check.main(['--root', str(self.root), '--packs-root', str(self.packs), '--public', '--json']), 1)


if __name__ == '__main__':
    unittest.main()
