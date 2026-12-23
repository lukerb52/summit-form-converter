#!/usr/bin/env python3
"""Read-only release preflight; Python 3.11+, standard library only.

Passing is a technical preflight, not legal approval or platform certification.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path, PurePosixPath
import re
import stat
import sys
import zipfile

try:
    import tomllib
except ImportError:
    tomllib = None


PRIVATE_SUFFIXES = {'.pdf', '.summitfc', '.csv', '.tsv', '.xls', '.xlsx', '.ods'}
PRIVATE_DIRS = {'.summitfc', 'project_tmp', '.scratch', 'fixtures', 'samples',
                'customer', 'customers', 'customer_outputs', 'outputs'}


def unsafe_name(name: str) -> bool:
    """Reject ambiguous/nonportable paths even though nothing is extracted."""
    return (not name or name.startswith('/') or '\\' in name
            or bool(re.match(r'^[A-Za-z]:', name))
            or any(ord(c) < 32 or ord(c) == 127 for c in name)
            or any(p in {'.', '..'} for p in name.rstrip('/').split('/'))
            or '//' in name)


def private_name(name: str) -> bool:
    path = PurePosixPath(name.lower())
    return (path.suffix in PRIVATE_SUFFIXES
            or any(part in PRIVATE_DIRS or part.endswith('.summitfc')
                   for part in path.parts)
            or any(token in path.name for token in ('customer', 'private', 'confidential')))


def pending(value: object) -> bool:
    return (not isinstance(value, str) or not value.strip()
            or any(word in value.lower() for word in ('pending', 'unknown', 'tbd', 'unlicensed')))


GPL3_IDS = {'GPL-3.0-or-later', 'GPL-3.0-only'}


def source_dir(metadata: dict) -> str:
    """Folder holding the top-level modules (setuptools package-dir ''); '' = project root."""
    package_dir = metadata.get('tool', {}).get('setuptools', {}).get('package-dir', {})
    folder = package_dir.get('', '') if isinstance(package_dir, dict) else ''
    return folder.strip('/') if isinstance(folder, str) else ''


def gpl3_text(text: str) -> bool:
    """True for the GNU GPL version 3 text itself, not merely a file named LICENSE."""
    text = ' '.join(text.split())
    return ('GNU GENERAL PUBLIC LICENSE Version 3, 29 June 2007' in text
            and 'TERMS AND CONDITIONS' in text and 'END OF TERMS AND CONDITIONS' in text)


def check_release(root: Path, *, public: bool = False, artifact: Path | None = None,
                  packs_root: Path | None = None) -> dict:
    findings = []

    def add(code, message, *, legal=False, warning=False):
        severity = 'warning' if warning or (legal and not public) else 'error'
        findings.append({'code': code, 'severity': severity, 'message': message})

    if tomllib is None:
        add('python_version', 'Run release_check.py with Python 3.11+ (tomllib required).')
        metadata = {}
    else:
        try:
            metadata = tomllib.loads((root / 'pyproject.toml').read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc:
            add('project_metadata', str(exc))
            metadata = {}
    project = metadata.get('project', {})
    license_value = project.get('license')
    if isinstance(license_value, dict):
        license_value = license_value.get('text') or license_value.get('file')
    if pending(license_value):
        add('application_license_metadata', 'Application license metadata is missing or unresolved; owner decision required.', legal=True)
    elif str(license_value).strip() not in GPL3_IDS:
        add('application_license_metadata', f'Application license {license_value!r} is not GPL-3.0; PyQt6 is used under GPL terms.', legal=True)
    license_files = [p for pattern in ('LICENSE', 'LICENSE.*', 'COPYING', 'COPYING.*')
                     for p in root.glob(pattern) if p.is_file()]
    if not any(p.stat().st_size for p in license_files):
        add('application_license_file', 'No nonempty application LICENSE/COPYING file found. Do not assign one without authority.', legal=True)
    elif str(license_value).strip() in GPL3_IDS and not any(
            gpl3_text(p.read_text(encoding='utf-8', errors='replace')) for p in license_files):
        add('application_license_file', 'Metadata says GPL-3.0 but no LICENSE/COPYING contains the GPLv3 text.', legal=True)
    modules = metadata.get('tool', {}).get('setuptools', {}).get('py-modules', [])
    if not modules:
        add('declared_modules', 'No setuptools py-modules declaration found.')
    modules_root = root / source_dir(metadata)
    for module in modules:
        if not (modules_root / (module.replace('.', '/') + '.py')).is_file():
            add('missing_module', f'Declared module missing: {module}')
    packs_root = packs_root if packs_root is not None else root.parent / 'sfp-content-packs' / 'packs'
    manifests = sorted(packs_root.rglob('manifest.json')) if packs_root.is_dir() else []
    if not manifests:
        add('pack_inventory', f'No pack manifests found at {packs_root}; inventory must be reviewed.', legal=True)
    for manifest in manifests:
        try:
            data = json.loads(manifest.read_text(encoding='utf-8'))
            if not isinstance(data, dict):
                raise ValueError('manifest must be an object')
            if pending(data.get('license')):
                add('pack_license', f'{manifest}: unresolved license {data.get("license")!r}; not cleared for public distribution.', legal=True)
        except (OSError, ValueError) as exc:
            add('pack_manifest', f'{manifest}: {exc}')
    add('pyqt_review', 'RELEASE_CHECKLIST.md requires explicit PyQt GPL/commercial and bundled dependency review; this tool cannot approve it.', warning=True)
    if artifact is None:
        add('artifact_missing', 'No wheel/ZIP inspected; supply --artifact for distribution preflight.', warning=not public)
    else:
        inspect_artifact(artifact, modules, add)
    return {'mode': 'public' if public else 'private-alpha',
            'ok': not any(f['severity'] == 'error' for f in findings),
            'artifact': str(artifact) if artifact else None,
            'findings': findings,
            'limitations': 'No legal approval, content-level privacy guarantee, or native Windows/Linux certification. Complete RELEASE_CHECKLIST.md.'}


def inspect_tarball(path: Path, add) -> None:
    """Source-release checks: names/types only (never extracted), one top-level dir."""
    import tarfile
    try:
        contents = {}
        with tarfile.open(path) as archive:
            members = []
            for member in archive:
                members.append(member)
                if len(members) > 10000:
                    add('archive_limits', 'Archive has more than 10000 entries.')
                    return
                relative = member.name.split('/', 1)[1] if '/' in member.name else ''
                if member.isfile() and (relative in ('LICENSE', 'pyproject.toml')
                                        or PurePosixPath(relative).name == 'appinfo.py'):
                    if member.size > 1024 * 1024:
                        add('archive_limits', f'Archive metadata is too large: {member.name}')
                        return
                    stream = archive.extractfile(member)
                    if stream:
                        contents[relative] = stream.read(1024 * 1024).decode('utf-8', 'replace')
    except (OSError, tarfile.TarError, EOFError) as exc:
        add('artifact_read', f'{path}: {exc}')
        return
    tops = set()
    for member in members:
        name = member.name
        tops.add(name.split('/', 1)[0])
        if unsafe_name(name):
            add('archive_path', f'Unsafe archive path: {name!r}')
        if member.issym() or member.islnk() or member.isdev():
            add('archive_symlink', f'Links/devices forbidden in source archive: {name!r}')
        if private_name(name):
            add('private_artifact', f'Potential private sample/project/customer output: {name!r}')
        if PurePosixPath(name).name == 'manifest.json':
            add('pack_in_app_artifact', f'Content-pack manifest inside the source archive: {name!r}.')
    if len(tops) != 1:
        add('archive_layout', f'Source archive must have one top-level directory, found {sorted(tops)}.')
    metadata = {}
    if tomllib is not None and 'pyproject.toml' in contents:
        try:
            metadata = tomllib.loads(contents['pyproject.toml'])
        except ValueError as exc:
            add('source_metadata', f'Source archive pyproject.toml is unreadable: {exc}')
    folder = source_dir(metadata)
    prefix = f'{folder}/' if folder else ''
    appinfo = prefix + 'appinfo.py'
    names = {m.name.split('/', 1)[1] for m in members if '/' in m.name}
    for required in ('LICENSE', 'pyproject.toml', prefix + 'main.py', appinfo):
        if required not in names:
            add('source_archive', f'Source archive is missing {required}.')
    if not gpl3_text(contents.get('LICENSE', '')):
        add('source_license', 'Source archive does not contain the GPLv3 licence text.', legal=True)
    if appinfo in contents:
        import ast
        try:
            tree = ast.parse(contents[appinfo])
            version = next(ast.literal_eval(node.value) for node in tree.body
                           if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == '__version__'
                                                                   for target in node.targets))
            if tops != {f'summit-form-converter-{version}'}:
                add('source_version', 'Source archive directory does not match its embedded application version.')
        except (SyntaxError, ValueError, StopIteration, TypeError):
            add('source_version', 'Cannot read a literal application version from source archive.')


def inspect_artifact(path: Path, modules: list, add) -> None:
    """Inspect central directory and bounded manifest bytes, never extract/run files."""
    if str(path).lower().endswith(('.tar.gz', '.tgz', '.tar')):
        inspect_tarball(path, add)
        return
    try:
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            if len(entries) > 10000:
                add('archive_limits', 'Archive has more than 10000 entries.')
                return
            names = set()
            for entry in entries:
                name = entry.filename
                if name in names:
                    add('archive_duplicate', f'Duplicate archive member: {name!r}')
                names.add(name)
                if unsafe_name(name):
                    add('archive_path', f'Unsafe archive path: {name!r}')
                if stat.S_ISLNK(entry.external_attr >> 16):
                    add('archive_symlink', f'Archive symlink forbidden: {name!r}')
                if entry.flag_bits & 1:
                    add('archive_encrypted', f'Encrypted member cannot be inspected: {name!r}')
                if private_name(name):
                    add('private_artifact', f'Potential private sample/project/customer output: {name!r}')
                if PurePosixPath(name).name == 'manifest.json':
                    # The GPL application must not ship proprietary packs inside it.
                    add('pack_in_app_artifact', f'Content-pack manifest inside the application artifact: {name!r}. '
                        'Distribute packs separately under their own licence.')
                    if entry.file_size > 1024 * 1024 or entry.flag_bits & 1:
                        add('archive_manifest', f'Cannot safely inspect manifest: {name!r}')
                        continue
                    try:
                        data = json.loads(archive.read(entry))
                        if not isinstance(data, dict):
                            raise ValueError('manifest must be an object')
                        if pending(data.get('license')):
                            add('pack_license', f'Archive manifest {name!r} has unresolved license.', legal=True)
                    except (ValueError, OSError, RuntimeError) as exc:
                        add('archive_manifest', f'{name!r}: {exc}')
            if path.suffix.lower() == '.whl':
                for module in modules:
                    expected = module.replace('.', '/') + '.py'
                    if expected not in names:
                        add('wheel_module', f'Wheel missing declared module: {expected}')
                licence_members = [n for n in names if '.dist-info/' in n and
                                   PurePosixPath(n).name.upper().startswith(('LICENSE', 'COPYING'))]
                if not licence_members:
                    add('wheel_license', 'Wheel does not include the application licence file.', legal=True)
                elif not any(gpl3_text(archive.read(n).decode('utf-8', 'replace')) for n in licence_members):
                    add('wheel_license', 'Wheel licence file is not the GPLv3 text.', legal=True)
                metadata_name = next((n for n in names if n.endswith('.dist-info/METADATA')), None)
                if metadata_name:
                    metadata_text = archive.read(metadata_name).decode('utf-8', 'replace')
                    if not any(f'License-Expression: {i}' in metadata_text for i in GPL3_IDS):
                        add('wheel_license', 'Wheel METADATA lacks a GPL-3.0 License-Expression.', legal=True)
    except (OSError, zipfile.BadZipFile, RuntimeError, NotImplementedError) as exc:
        add('artifact_read', f'{path}: {exc}')


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1],
                        help='Checkout to check (default: the one holding this packaging/ folder)')
    parser.add_argument('--packs-root', type=Path, help='Pack manifest inventory directory')
    parser.add_argument('--artifact', type=Path, help='Wheel or ZIP to inspect without extraction')
    parser.add_argument('--public', action='store_true', help='Fail on unresolved application/pack licenses')
    parser.add_argument('--json', action='store_true', help='Emit structured JSON')
    args = parser.parse_args(argv)
    report = check_release(args.root, public=args.public, artifact=args.artifact, packs_root=args.packs_root)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"{report['mode']}: {'PASS' if report['ok'] else 'FAIL'} (technical preflight only)")
        for item in report['findings']:
            print(f"{item['severity'].upper()} [{item['code']}] {item['message']}")
        print(report['limitations'])
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
