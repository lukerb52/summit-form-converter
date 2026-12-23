"""Security, schema, lifecycle and CLI tests; no engine or executable fixtures."""
import contextlib
import copy
import io
import json
import logging
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest import mock
import zipfile

import contentpacks as cp


def extraction_documents():
    records = ['record_id', 'page', 'review', 'tally_id', 'count']
    details = ['record_id', 'tally_id', 'page', 'grid_row', 'grid_column',
               'row_label', 'column_label', 'value', 'review']
    def schema(name, ids):
        return {'name': name, 'columns': [{'id': key, 'label': key.replace('_', ' ').title(),
                                         'type': 'integer' if key in ('page', 'count', 'value') else 'text'}
                                        for key in ids]}
    return {
        'manifest.json': {'format_version': 1, 'engine_api': 1, 'type': 'extraction',
                          'id': 'org.example-test', 'name': 'Example', 'version': '1.2.3',
                          'publisher': 'Example', 'license': 'MIT',
                          'requires': ['pdf.words', 'repeating-blocks', 'numeric-grid']},
        'recognition.json': {'all': ['Example'], 'any': ['Tally', 'Count'], 'min_anchors': 1},
        'extraction.json': {
            'layout': {'anchor_pattern': 'Tally', 'column_gap_ratio': 0.4,
                       'padding': 2, 'line_tolerance': 3},
            'fields': [{'id': 'tally_id', 'label': 'Tally ID', 'scope': 'block',
                        'pattern': r'Tally: (\w+)', 'required': True, 'type': 'text', 'inherit': False},
                       {'id': 'count', 'label': 'Count', 'scope': 'document',
                        'pattern': r'Count: (\d+)', 'required': False, 'type': 'integer', 'inherit': True}],
            'grid': {'after_pattern': 'Grid', 'exclude_pattern': 'Ignore', 'axis_marker': 'X',
                     'total_pattern': 'Total', 'count_field': 'count', 'id_field': 'tally_id'}},
        'schemas/records.json': schema('Records', records),
        'schemas/details.json': schema('Details', details),
        'validation.json': {'unique_fields': [{'field': 'tally_id', 'message': 'Duplicate tally'}],
                            'ambiguous': [{'field': 'count', 'pattern': '[?]', 'message': 'Uncertain'}],
                            'reconcile_count': True}}


def profile_documents():
    return {'manifest.json': dict(extraction_documents()['manifest.json'], type='profile',
                                  id='org.example-profile'),
            'profile.json': {'base_pack': 'org.not-installed', 'name': 'Report',
                             'columns': [{'field': 'runtime_field', 'label': 'Runtime',
                                          'mapping': {'old': 'new'}}]}}


class PackTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.source = self.base / 'source'
        self.root = self.base / 'installed'
        self.env = mock.patch.dict(os.environ, {'SUMMIT_PACK_PATH': ''})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.make_pack()

    def make_pack(self, documents=None, path=None):
        path = path or self.source
        path.mkdir(parents=True, exist_ok=True)
        for relative, document in (documents or extraction_documents()).items():
            target = path / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(document), encoding='utf-8')
        return path

    def symlink(self, link, target, directory=False):
        try:
            link.symlink_to(target, target_is_directory=directory)
        except (PermissionError, NotImplementedError) as exc:
            self.skipTest(f'Sandbox/platform refuses symlink fixtures: {exc}')

    def mutate(self, relative, change):
        path = self.source / relative
        document = json.loads(path.read_text())
        change(document)
        path.write_text(json.dumps(document))

    def archive(self, members, name='attack.summitpack'):
        path = self.base / name
        with zipfile.ZipFile(path, 'w') as archive:
            for key, value in members:
                archive.writestr(key, value)
        return path

    def test_load_properties_digest_and_purity(self):
        before = sorted(p.relative_to(self.source).as_posix() for p in self.source.rglob('*'))
        pack = cp.load_pack(self.source)
        self.assertEqual((pack.id, pack.version, pack.name), ('org.example-test', '1.2.3', 'Example'))
        self.assertIsNone(pack.profile)
        self.assertEqual(len(pack.digest), 64)
        self.assertEqual(pack.digest, cp.load_pack(self.make_pack(path=self.base / 'copy')).digest)
        self.assertEqual(before, sorted(p.relative_to(self.source).as_posix() for p in self.source.rglob('*')))
        (self.source / 'README.md').write_text('Data only')
        self.assertNotEqual(pack.digest, cp.load_pack(self.source).digest)

    def test_profile_defers_field_and_base_resolution(self):
        pack = cp.load_pack(self.make_pack(profile_documents(), self.base / 'profile'))
        self.assertIsNone(pack.extraction)
        self.assertEqual(pack.profile['columns'][0]['field'], 'runtime_field')

    def test_schema_rejections(self):
        cases = [
            ('manifest.json', lambda x: x.update(format_version=True)),
            ('manifest.json', lambda x: x.update(engine_api=2)),
            ('manifest.json', lambda x: x.update(id='../bad')),
            ('manifest.json', lambda x: x.update(version='1.0')),
            ('manifest.json', lambda x: x.update(version='01.0.0')),
            ('manifest.json', lambda x: x.update(requires=['python.execute'])),
            ('manifest.json', lambda x: x.update(requires=['pdf.words', 'pdf.words'])),
            ('manifest.json', lambda x: x.update(type='executable')),
            ('manifest.json', lambda x: x.update(publisher='')),
            ('manifest.json', lambda x: x.update(entrypoint='plugin.main')),
            ('recognition.json', lambda x: x.update(min_anchors=True)),
            ('recognition.json', lambda x: x.update(min_anchors=-1)),
            ('recognition.json', lambda x: x.update(all='not a list')),
            ('recognition.json', lambda x: x.update(any=['['])),
            ('extraction.json', lambda x: x['layout'].update(padding=-1)),
            ('extraction.json', lambda x: x['layout'].update(column_gap_ratio='wide')),
            ('extraction.json', lambda x: x['fields'][0].update(id='Bad ID')),
            ('extraction.json', lambda x: x['fields'][0].update(id='record_id')),
            ('extraction.json', lambda x: x['fields'][0].update(pattern='no capture')),
            ('extraction.json', lambda x: x['fields'][0].update(required=1)),
            ('extraction.json', lambda x: x['fields'][0].update(inherit='yes')),
            ('extraction.json', lambda x: x['fields'][0].update(scope='page')),
            ('extraction.json', lambda x: x['fields'][0].update(type='code')),
            ('extraction.json', lambda x: x['fields'].append(copy.deepcopy(x['fields'][0]))),
            ('extraction.json', lambda x: x['grid'].update(count_field='unknown')),
            ('extraction.json', lambda x: x['grid'].update(id_field=['tally_id'])),
            ('validation.json', lambda x: x['unique_fields'][0].update(field='missing')),
            ('validation.json', lambda x: x['ambiguous'][0].update(pattern='[')),
            ('validation.json', lambda x: x.update(reconcile_count=0)),
            ('schemas/records.json', lambda x: x.update(name='a' * 32)),
            ('schemas/records.json', lambda x: x.update(name='bad/name')),
            ('schemas/records.json', lambda x: x.update(name="'Records")),
            ('schemas/records.json', lambda x: x.update(name='Details')),
            ('schemas/records.json', lambda x: x['columns'][0].update(id='unknown')),
            ('schemas/records.json', lambda x: x['columns'][1].update(label=x['columns'][0]['label'].upper())),
            ('schemas/records.json', lambda x: x['columns'][1].update(id=x['columns'][0]['id'])),
            ('schemas/records.json', lambda x: x['columns'][0].update(type='float')),
            ('schemas/records.json', lambda x: x['columns'].pop()),
            ('schemas/details.json', lambda x: x['columns'].pop()),
        ]
        for relative, change in cases:
            with self.subTest(file=relative, change=change):
                self.make_pack()
                self.mutate(relative, change)
                with self.assertRaises(ValueError):
                    cp.load_pack(self.source)

    def test_profile_invalid_columns(self):
        for change in (lambda x: x.update(columns=[]),
                       lambda x: x['columns'][0].update(mapping={'x': 1}),
                       lambda x: x['columns'][0].update(mapping=[]),
                       lambda x: x['columns'].append(copy.deepcopy(x['columns'][0])),
                       lambda x: x.update(base_pack='../base'),
                       lambda x: x.update(unknown=1)):
            with self.subTest(change=change):
                docs = profile_documents()
                change(docs['profile.json'])
                path = self.make_pack(docs, self.base / 'profile')
                with self.assertRaises(ValueError):
                    cp.load_pack(path)

    def test_missing_required_documents(self):
        for name in extraction_documents():
            with self.subTest(name=name):
                self.make_pack()
                (self.source / name).unlink()
                with self.assertRaises(ValueError):
                    cp.load_pack(self.source)

    def test_all_json_strictly_validated(self):
        for content in ('{', '{"x":1,"x":2}', '{"x":NaN}', '{"x":Infinity}', b'\xff'):
            with self.subTest(content=content):
                (self.source / 'extra.json').write_bytes(content.encode() if isinstance(content, str) else content)
                with self.assertRaisesRegex(ValueError, 'Invalid JSON'):
                    cp.load_pack(self.source)

    def test_data_only_file_types(self):
        for name in ('plugin.py', 'hook.sh', 'run.exe', 'lib.so', 'data.yaml', 'noextension'):
            with self.subTest(name=name):
                path = self.source / name
                path.write_bytes(b'data')
                with self.assertRaisesRegex(ValueError, 'Disallowed'):
                    cp.load_pack(self.source)
                path.unlink()
        for name in ('README.md', 'notes.txt', 'example.pdf'):
            (self.source / name).write_bytes(b'data')
        cp.load_pack(self.source)

    def test_symlinks_and_special_files_rejected(self):
        link = self.source / 'linked.txt'
        self.symlink(link, self.source / 'manifest.json')
        with self.assertRaisesRegex(ValueError, 'symlink'):
            cp.load_pack(self.source)
        link.unlink()
        self.symlink(link, self.source, directory=True)
        with self.assertRaisesRegex(ValueError, 'symlink'):
            cp.load_pack(self.source)
        link.unlink()
        alias = self.base / 'alias'
        self.symlink(alias, self.source, directory=True)
        with self.assertRaises(ValueError):
            cp.load_pack(alias)
        if hasattr(os, 'mkfifo'):
            os.mkfifo(link)
            with self.assertRaises(ValueError):
                cp.load_pack(self.source)

    def test_directory_case_collisions(self):
        (self.source / 'MANIFEST.JSON').write_text('{}')
        with self.assertRaisesRegex(ValueError, 'case-insensitive'):
            cp.load_pack(self.source)

    def test_size_and_count_limits(self):
        with mock.patch.object(cp, 'MAX_MEMBER_SIZE', 1):
            with self.assertRaisesRegex(ValueError, 'size limit'):
                cp.load_pack(self.source)
        with mock.patch.object(cp, 'MAX_TOTAL_SIZE', 1):
            with self.assertRaisesRegex(ValueError, 'size limit'):
                cp.load_pack(self.source)
        with mock.patch.object(cp, 'MAX_FILES', 2):
            with self.assertRaises(ValueError):
                cp.load_pack(self.source)
        with mock.patch.object(cp, 'MAX_FILES', 5):
            for number in range(11):
                (self.source / f'empty{number}').mkdir()
            with self.assertRaises(ValueError):
                cp.load_pack(self.source)

    def test_regex_limits_and_modes(self):
        self.assertEqual(cp.search(r'(\d+)', 'id 12')[1], '12')
        self.assertIsNone(cp.search(r'\d+', 'id 12', full=True))
        self.assertIsNotNone(cp.search(r'\d+', '12', full=True))
        for pattern, text in (('[', ''), ('x' * 513, ''), ('', ''), ('x', 'x' * 65537), ('x', None)):
            with self.subTest(pattern=pattern):
                with self.assertRaises(ValueError):
                    cp.search(pattern, text)
        with self.assertRaisesRegex(ValueError, '25ms'):
            cp.search('(a+)+$', 'a' * 64000 + '!')
        compiled = mock.Mock()
        compiled.search.side_effect = TimeoutError
        with mock.patch.object(cp, '_pattern', return_value=compiled):
            with self.assertRaises(ValueError):
                cp.search('x', 'text')
            compiled.search.assert_called_once_with('text', timeout=0.025)

    def test_zip_rejects_unsafe_paths(self):
        names = ('../evil.txt', '/evil.txt', 'C:/evil.txt', 'C:evil.txt', 'a\\evil.txt',
                 'a/../evil.txt', './evil.txt', 'a//evil.txt', 'a./evil.txt', 'a /evil.txt',
                 'CON.txt', 'a/LPT1.txt', 'a/evil?.txt')
        for name in names:
            with self.subTest(name=name):
                source = self.archive([(name, 'data')])
                with self.assertRaises(ValueError):
                    cp.install_pack(source, self.root)
                self.assertFalse(self.root.exists())
        self.assertFalse((self.base / 'evil.txt').exists())

    def test_zip_duplicate_case_symlink_special_and_executable(self):
        for members in ([('data.txt', '1'), ('DATA.TXT', '2')],
                        [('data.txt', '1'), ('data.txt', '2')], [('run.py', 'data')]):
            with self.subTest(members=members):
                with contextlib.suppress(UserWarning):
                    source = self.archive(members)
                with self.assertRaises(ValueError):
                    cp.install_pack(source, self.root)
        for mode in (stat.S_IFLNK | 0o777, stat.S_IFIFO | 0o600, stat.S_IFSOCK | 0o600):
            info = zipfile.ZipInfo('link.txt')
            info.create_system = 3
            info.external_attr = mode << 16
            with self.assertRaisesRegex(ValueError, 'special'):
                cp.install_pack(self.archive([(info, 'target')]), self.root)

    def test_zip_limits_and_invalid_archives(self):
        source = self.archive([('large.txt', 'x' * 100)])
        for constant in ('MAX_MEMBER_SIZE', 'MAX_TOTAL_SIZE'):
            with mock.patch.object(cp, constant, 10):
                with self.assertRaisesRegex(ValueError, 'size limit'):
                    cp.install_pack(source, self.root)
        source = self.archive([(f'{n}.txt', '') for n in range(4)])
        with mock.patch.object(cp, 'MAX_FILES', 1):
            with self.assertRaises(ValueError):
                cp.install_pack(source, self.root)
        source.write_bytes(b'not zip')
        with self.assertRaisesRegex(ValueError, 'Cannot unpack'):
            cp.install_pack(source, self.root)
        with self.assertRaises(ValueError):
            cp.install_pack(self.base / 'not.zip', self.root)

    def test_install_idempotence_conflicts_and_remove(self):
        pack = cp.install_pack(self.source, self.root)
        self.assertEqual(pack.root, self.root / pack.id / pack.version)
        self.assertEqual(cp.install_pack(self.source, self.root).digest, pack.digest)
        (self.source / 'readme.md').write_text('changed')
        with self.assertRaisesRegex(ValueError, 'different content'):
            cp.install_pack(self.source, self.root)
        self.assertEqual(cp.load_pack(pack.root).digest, pack.digest)
        cp.remove_pack(pack.id, pack.version, self.root)
        self.assertFalse(pack.root.exists())
        self.assertTrue(self.source.exists())
        with self.assertRaises(ValueError):
            cp.remove_pack(pack.id, pack.version, self.root)

    def test_remove_rejects_traversal_and_symlink(self):
        for pack_id, version in (('../source', '1.2.3'), ('org.example', '../source')):
            with self.assertRaises(ValueError):
                cp.remove_pack(pack_id, version, self.root)
        self.root.mkdir()
        self.symlink(self.root / 'org.example', self.source, directory=True)
        with self.assertRaisesRegex(ValueError, 'symlink'):
            cp.remove_pack('org.example', '1.2.3', self.root)
        with self.assertRaisesRegex(ValueError, 'symlink'):
            docs = extraction_documents()
            docs['manifest.json']['id'] = 'org.example'
            cp.install_pack(self.make_pack(docs), self.root)

    def test_build_zip_roundtrip(self):
        output = cp.build_pack(self.source, self.base / 'pack.summitpack')
        pack = cp.install_pack(output, self.root)
        self.assertEqual(pack.digest, cp.load_pack(self.source).digest)
        self.assertEqual(cp.install_pack(output, self.root).digest, pack.digest)
        with zipfile.ZipFile(output) as archive:
            self.assertEqual(archive.namelist(), sorted(extraction_documents()))
        for target in (self.source / 'inside.summitpack', self.base / 'bad.zip'):
            with self.assertRaises(ValueError):
                cp.build_pack(self.source, target)

    def test_discovery_roots_dedupe_disabled(self):
        installed = cp.install_pack(self.source, self.root)
        nested = self.base / 'collection' / 'org.example-test' / '1.2.3'
        self.make_pack(path=nested)
        with mock.patch.dict(os.environ, {'SUMMIT_PACK_PATH': os.pathsep.join([str(self.source), str(nested.parent.parent)])}):
            packs = cp.list_packs(root=self.root)
            self.assertEqual([p.digest for p in packs], [installed.digest])
            cp.set_enabled(installed.id, False, self.root)
            self.assertFalse(cp.is_enabled(installed, self.root))
            self.assertEqual(cp.list_packs(root=self.root), [])
            self.assertEqual(len(cp.list_packs(True, root=self.root)), 1)
            self.assertEqual(len(cp.discover_packs(root=self.root)), 1)
            cp.set_enabled(installed.id, True, self.root)
            self.assertTrue(cp.is_enabled(installed, self.root))
            self.assertEqual(len(cp.list_packs(root=self.root)), 1)

    def test_discovery_skips_invalid_logs_and_conflicts_fail(self):
        self.root.mkdir()
        (self.root / 'invalid').mkdir()
        (self.root / 'invalid' / 'manifest.json').write_text('{}')
        with self.assertLogs(cp.__name__, logging.WARNING) as messages:
            self.assertEqual(cp.discover_packs(root=self.root, paths=[]), [])
        self.assertIn('Skipping invalid pack', messages.output[0])
        cp.install_pack(self.source, self.root)
        (self.source / 'notes.txt').write_text('different')
        with self.assertRaisesRegex(ValueError, 'Conflicting content'):
            cp.discover_packs(root=self.root, paths=[self.source])

    def test_discovery_bounded_depth_and_symlinks(self):
        too_deep = self.root / 'a' / 'b' / 'c' / 'd'
        self.make_pack(path=too_deep)
        self.symlink(self.root / 'link', self.source, directory=True)
        self.assertEqual(cp.discover_packs(root=self.root, paths=[]), [])

    def test_default_user_root(self):
        with mock.patch.dict(os.environ, {'XDG_DATA_HOME': str(self.base)}):
            self.assertEqual(cp.default_pack_root(), self.base / 'summit-form-converter' / 'packs')
        with mock.patch.dict(os.environ, {'XDG_DATA_HOME': str(self.base)}):
            cp.set_enabled('org.example-test', False)
            self.assertFalse(cp.is_enabled(cp.load_pack(self.source)))

    def test_state_validation(self):
        with self.assertRaises(ValueError):
            cp.set_enabled('../bad', False, self.root)
        with self.assertRaises(ValueError):
            cp.set_enabled('org.example', 0, self.root)
        self.root.mkdir()
        (self.root / '.disabled.json').write_text('{}')
        with self.assertRaises(ValueError):
            cp.list_packs(root=self.root)
        (self.root / '.disabled.json').unlink()
        self.symlink(self.root / '.disabled.json', self.source / 'manifest.json')
        with self.assertRaises(ValueError):
            cp.set_enabled('org.example', False, self.root)

    def test_simulated_symlink_guards(self):
        with mock.patch.object(Path, 'is_symlink', return_value=True):
            with self.assertRaises(ValueError):
                cp.load_pack(self.source)
            with self.assertRaises(ValueError):
                cp.remove_pack('org.example', '1.2.3', self.root)
            self.assertEqual(cp.discover_packs(root=self.root, paths=[]), [])
        self.root.mkdir()
        (self.root / '.disabled.json').write_text('[]')
        with mock.patch.object(Path, 'is_symlink', return_value=True):
            with self.assertRaises(ValueError):
                cp.set_enabled('org.example', False, self.root)

    def test_cli_all_commands_and_actionable_error(self):
        def run(*args):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(cp.main(['--root', str(self.root), *map(str, args)]), 0)
            return output.getvalue()
        inspected = json.loads(run('inspect', self.source))
        self.assertEqual(inspected['manifest']['id'], 'org.example-test')
        archive = self.base / 'cli.summitpack'
        run('build', self.source, archive)
        self.assertIn('Installed', run('install', archive))
        self.assertIn('enabled', run('list'))
        run('disable', 'org.example-test')
        self.assertEqual(run('list'), '')
        self.assertIn('disabled', run('list', '--all'))
        run('enable', 'org.example-test')
        self.assertIn('enabled', run('list'))
        run('remove', 'org.example-test', '1.2.3')
        self.assertEqual(run('list'), '')
        error = io.StringIO()
        with contextlib.redirect_stderr(error), self.assertRaises(SystemExit) as exit_status:
            cp.main(['inspect', str(self.base / 'missing')])
        self.assertEqual(exit_status.exception.code, 2)
        self.assertIn('contentpacks:', error.getvalue())


if __name__ == '__main__':
    unittest.main()
