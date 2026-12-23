"""Validated, data-only content packs and their installation CLI.

No pack code is imported or executed. Explicit loads fail closed; discovery logs
invalid packs and continues. Set SUMMIT_PACK_PATH to add development sources.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
import logging
import math
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import tempfile
from typing import Any
import zipfile

import regex

from packinglist import ANY_PACK, BUNDLE_PROFILE_FIELDS, GROUP_HEADINGS, PACKING_LIST_FIELDS, PACKING_LIST_LAYOUT

MAX_MEMBER_SIZE = 4 * 1024 * 1024
MAX_TOTAL_SIZE = 16 * 1024 * 1024
MAX_FILES = 100
MAX_PATTERN_SIZE = 512
MAX_INPUT_SIZE = 65536
REGEX_TIMEOUT = 0.025
CAPABILITIES = frozenset({'pdf.words', 'repeating-blocks', 'numeric-grid', 'geometry-grid',
                          'geometry-grid-v2', 'detail-context', 'grid-subtotals', 'grid-total-columns',
                          'summary-rows', 'supplemental-tallies', 'any-base-pack'})
ALLOWED_SUFFIXES = frozenset({'.json', '.md', '.txt', '.pdf'})
_ID = re.compile(r'[a-z0-9][a-z0-9.-]+\Z')
_FIELD = re.compile(r'[a-z][a-z0-9]*(?:_[a-z0-9]+)*\Z')
_VERSION = re.compile(r'(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\Z')
_RECORD_IDS = {'record_id', 'page', 'review'}
_DETAIL_IDS = {'record_id', 'tally_id', 'page', 'grid_row', 'grid_column',
               'row_label', 'column_label', 'value', 'review'}
_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class Pack:
    root: Path
    manifest: dict
    recognition: dict | None
    extraction: dict | None
    records: dict | None
    details: dict | None
    validation: dict | None
    profile: dict | None
    digest: str

    @property
    def id(self) -> str:
        return self.manifest['id']

    @property
    def version(self) -> str:
        return self.manifest['version']

    @property
    def name(self) -> str:
        return self.manifest['name']


def _pattern(pattern: Any, capture: bool = False):
    if not isinstance(pattern, str) or not pattern or len(pattern) > MAX_PATTERN_SIZE:
        raise ValueError('Regex must be a nonempty string of at most 512 characters')
    try:
        compiled = regex.compile(pattern)
    except (regex.error, OverflowError, RecursionError) as exc:
        raise ValueError(f'Invalid regex {pattern!r}: {exc}') from exc
    if capture and compiled.groups < 1:
        raise ValueError(f'Field regex must contain capture group 1: {pattern!r}')
    return compiled


def search(pattern: str, text: str, full: bool = False):
    """Search untrusted rules with a hard timeout and bounded input.

    Oversized input is rejected rather than silently truncated. The return value
    is a regex Match or None, matching search/fullmatch semantics.
    """
    compiled = _pattern(pattern)
    if not isinstance(text, str) or len(text) > MAX_INPUT_SIZE:
        raise ValueError('Regex input must be text of at most 64K characters')
    try:
        return (compiled.fullmatch if full else compiled.search)(text, timeout=REGEX_TIMEOUT)
    except (TimeoutError, regex.error, RecursionError) as exc:
        raise ValueError(f'Regex failed or exceeded 25ms: {pattern!r}; simplify the rule') from exc


def _object(value, required, optional=(), where='object'):
    if not isinstance(value, dict):
        raise ValueError(f'{where} must be an object')
    missing = set(required) - value.keys()
    unknown = value.keys() - set(required) - set(optional)
    if missing or unknown:
        raise ValueError(f'{where}: missing keys {sorted(missing)}, unknown keys {sorted(unknown)}')
    return value


def _text(value, where):
    if not isinstance(value, str) or not value.strip() or len(value) > 4096:
        raise ValueError(f'{where} must be nonempty text of at most 4096 characters')
    return value


def _identifier(value, version=False):
    matcher = _VERSION if version else _ID
    if (not isinstance(value, str) or not matcher.fullmatch(value) or len(value) > 160
            or value.endswith('.') or '..' in value):
        raise ValueError(f'Invalid {"version (expected x.y.z)" if version else "pack id"}: {value!r}')
    _safe_path(value)
    return value


def _list(value, where):
    if not isinstance(value, list) or len(value) > 256:
        raise ValueError(f'{where} must be an array with at most 256 entries')
    return value


def _boolean(value, where):
    if type(value) is not bool:
        raise ValueError(f'{where} must be boolean')


def _field(value):
    if not isinstance(value, str) or not _FIELD.fullmatch(value):
        raise ValueError(f'Invalid stable snake_case field id: {value!r}')
    return value


def _unique(values, where):
    if len(values) != len(set(values)):
        raise ValueError(f'Duplicate {where}')


def _schema(value, known, required, where):
    _object(value, ('name', 'columns'), ('role',), where=where)
    role = value.get('role', 'main')
    if role not in ('main', 'extra'):
        raise ValueError(f'{where}.role must be main or extra')
    name = _text(value['name'], f'{where}.name')
    if len(name) > 31 or any(c in name for c in '[]:*?/\\') or name.startswith("'") or name.endswith("'"):
        raise ValueError(f'{where}: invalid Excel sheet name')
    ids, labels = [], []
    for col in _list(value['columns'], f'{where}.columns'):
        _object(col, ('id', 'label', 'type'), where=f'{where}.column')
        key = _field(col['id'])
        if key not in known:
            raise ValueError(f'{where}: unknown field {key!r}')
        if col['type'] not in ('text', 'integer'):
            raise ValueError(f'{where}: invalid column type')
        ids.append(key)
        labels.append(_text(col['label'], 'column label').casefold())
    _unique(ids, f'{where} column ids')
    _unique(labels, f'{where} column labels')
    if not required <= set(ids):
        raise ValueError(f'{where}: missing required columns {sorted(required - set(ids))}')


def _validate(documents):
    manifest = documents.get('manifest.json')
    _object(manifest, ('format_version', 'engine_api', 'type', 'id', 'name', 'version',
                       'publisher', 'license'), ('requires',), 'manifest')
    for key in ('format_version', 'engine_api'):
        if type(manifest[key]) is not int or manifest[key] != 1:
            raise ValueError(f'Unsupported {key}: expected 1')
    _identifier(manifest['id'])
    _identifier(manifest['version'], version=True)
    for key in ('name', 'publisher', 'license'):
        _text(manifest[key], key)
    requirements = _list(manifest.get('requires', []), 'requires')
    if any(not isinstance(c, str) or c not in CAPABILITIES for c in requirements):
        raise ValueError(f'Unsupported requires capabilities; supported: {sorted(CAPABILITIES)}')
    _unique(requirements, 'requires capabilities')
    if manifest['type'] == 'profile':
        profile = documents.get('profile.json')
        _object(profile, ('base_pack', 'name', 'columns'),
                ('pdf_layout', 'sheet_role', 'style', 'group_heading', 'tally_sheet'), where='profile')
        role = profile.get('sheet_role', 'main')
        if role not in ('main', 'extra'):
            raise ValueError('profile.sheet_role must be main or extra')
        style = profile.get('style', {})
        _object(style, (), ('accent', 'header_fill', 'header_text', 'group_fill',
                            'row_fill', 'border', 'title', 'subtitle'), where='profile.style')
        for key in ('title', 'subtitle'):
            if key in style and (not isinstance(style[key], str) or len(style[key]) > 120):
                raise ValueError(f'profile.style.{key} must be text up to 120 characters')
        for color, value in style.items():
            if color in ('title', 'subtitle'):
                continue
            if color not in ('accent', 'header_fill', 'header_text', 'group_fill', 'row_fill', 'border') or \
                    not isinstance(value, str) or not re.fullmatch(r'[0-9A-Fa-f]{6}', value):
                raise ValueError(f'Invalid profile style color: {color}')
        if 'pdf_layout' in profile and profile['pdf_layout'] != PACKING_LIST_LAYOUT:
            raise ValueError('Unsupported profile PDF layout')
        if 'group_heading' in profile:
            if 'pdf_layout' not in profile:
                raise ValueError('profile.group_heading needs the packing-list pdf_layout')
            if not isinstance(profile['group_heading'], str) or profile['group_heading'] not in GROUP_HEADINGS:
                raise ValueError(f'profile.group_heading must be one of {list(GROUP_HEADINGS)}')
        if 'tally_sheet' in profile:
            tally = profile['tally_sheet']
            if 'pdf_layout' not in profile:
                raise ValueError('profile.tally_sheet needs the packing-list pdf_layout')
            _object(tally, (), ('name',), where='profile.tally_sheet')
            if 'name' in tally:
                sheet = _text(tally['name'], 'profile.tally_sheet.name')
                if (len(sheet) > 31 or any(c in sheet for c in '[]:*?/\\') or sheet.startswith("'")
                        or sheet.endswith("'") or sheet.casefold() == 'raw extraction'):
                    raise ValueError('Invalid or reserved profile.tally_sheet.name')
        if profile['base_pack'] != ANY_PACK:
            _identifier(profile['base_pack'])
        if (profile['base_pack'] == ANY_PACK) != ('any-base-pack' in requirements):
            raise ValueError('base_pack "*" and the any-base-pack capability must be declared together')
        _text(profile['name'], 'profile.name')
        name = profile['name']
        if (len(name) > 31 or any(c in name for c in '[]:*?/\\') or
                name.startswith("'") or name.endswith("'") or name.casefold() == 'raw extraction'):
            raise ValueError('Invalid or reserved company-profile sheet name')
        fields, labels = [], []
        for col in _list(profile['columns'], 'profile.columns'):
            _object(col, ('field', 'label'), ('mapping',), 'profile column')
            fields.append(_field(col['field']))
            labels.append(_text(col['label'], 'profile label').casefold())
            if 'mapping' in col and (not isinstance(col['mapping'], dict) or
                                    any(not isinstance(k, str) or not isinstance(v, str)
                                        for k, v in col['mapping'].items())):
                raise ValueError('Profile mapping must map strings to strings')
        if not fields:
            raise ValueError('Profile columns must not be empty')
        _unique(fields, 'profile fields')
        _unique(labels, 'profile labels')
        if 'pdf_layout' in profile:
            if set(fields) not in (set(PACKING_LIST_FIELDS), set(BUNDLE_PROFILE_FIELDS)):
                raise ValueError('Packing-list PDF profile must project the packing-list fields')
            if any('mapping' in col for col in profile['columns']):
                raise ValueError('Packing-list PDF profile does not support field mappings')
        if profile['base_pack'] == ANY_PACK and (
                'pdf_layout' not in profile or set(fields) != set(BUNDLE_PROFILE_FIELDS)):
            # Only the bundle fields have a shared meaning across suppliers' packs.
            raise ValueError('base_pack "*" is only for bundle packing-list profiles')
        return
    if manifest['type'] != 'extraction':
        raise ValueError('Pack type must be extraction or profile')
    if 'any-base-pack' in requirements:
        raise ValueError('any-base-pack is a company-profile capability')
    recognition = documents.get('recognition.json')
    _object(recognition, ('all', 'any', 'min_anchors'), where='recognition')
    for key in ('all', 'any'):
        for pattern in _list(recognition[key], f'recognition.{key}'):
            _pattern(pattern)
    if type(recognition['min_anchors']) is not int or recognition['min_anchors'] < 0:
        raise ValueError('min_anchors must be a nonnegative integer')
    extraction = documents.get('extraction.json')
    _object(extraction, ('layout', 'fields'), ('grid', 'summary_rows', 'tally_sheet', 'options'),
            where='extraction')
    options = extraction.get('options', {})
    _object(options, (), ('tally_layout',), where='extraction.options')
    if 'tally_layout' in options:
        option = _object(options['tally_layout'], ('label', 'default', 'choices'), (),
                         where='extraction.options.tally_layout')
        _text(option['label'], 'tally_layout label')
        choices = _list(option['choices'], 'tally_layout choices')
        values = [_object(c, ('value', 'label'), (), 'tally_layout choice')['value'] for c in choices]
        for choice in choices:
            _text(choice['label'], 'tally_layout choice label')
        if set(values) - {'per_bundle', 'single'} or len(set(values)) != len(values) or len(values) < 2:
            raise ValueError('tally_layout choices must be per_bundle and single')
        if option['default'] not in values:
            raise ValueError('tally_layout default must be one of its choices')
        if 'tally_sheet' not in extraction:
            raise ValueError('tally_layout requires a tally_sheet')
    row_mode = 'summary_rows' in extraction
    if row_mode == ('grid' in extraction):
        raise ValueError('Extraction must define exactly one of grid and summary_rows')
    if row_mode != ('summary-rows' in manifest.get('requires', [])):
        raise ValueError('summary_rows and summary-rows capability must be declared together')
    if ('tally_sheet' in extraction) != ('supplemental-tallies' in requirements):
        raise ValueError('tally_sheet and supplemental-tallies capability must be declared together')
    if 'tally_sheet' in extraction and not row_mode:
        raise ValueError('tally_sheet requires summary_rows')
    layout = extraction['layout']
    _object(layout, ('anchor_pattern', 'column_gap_ratio', 'padding', 'line_tolerance'), where='layout')
    _pattern(layout['anchor_pattern'])
    for key in ('column_gap_ratio', 'padding', 'line_tolerance'):
        val = layout[key]
        if (type(val) not in (int, float) or val < 0 or val > 1000000
                or not math.isfinite(val)):
            raise ValueError(f'layout.{key} must be finite and between 0 and 1000000')
    fields, labels, grid_scoped = [], [], set()
    for field in _list(extraction['fields'], 'fields'):
        _object(field, ('id', 'label', 'scope', 'pattern', 'required', 'type', 'inherit'), where='field')
        key = _field(field['id'])
        if key in _RECORD_IDS:
            raise ValueError(f'Field {key!r} shadows a generated record field')
        fields.append(key)
        labels.append(_text(field['label'], 'field label').casefold())
        if field['scope'] not in ('document', 'block', 'grid') or field['type'] not in ('text', 'integer'):
            raise ValueError(f'Invalid scope or type for field {key!r}')
        _pattern(field['pattern'], capture=True)
        _boolean(field['required'], 'field.required')
        _boolean(field['inherit'], 'field.inherit')
        if field['scope'] == 'grid':
            if field['inherit']:
                raise ValueError(f'Grid field {key!r} cannot inherit')
            grid_scoped.add(key)
    _unique(fields, 'field ids')
    _unique(labels, 'field labels')
    if grid_scoped and (row_mode or 'grid-total-columns' not in requirements):
        raise ValueError('Grid-scope fields need grid total columns (capability grid-total-columns)')
    if row_mode:
        _validate_summary_rows(documents, extraction, fields)
        _validate_extraction_checks(documents, fields, row_mode=True)
        return
    grid = extraction['grid']
    _object(grid, ('after_pattern', 'exclude_pattern', 'axis_marker', 'total_pattern', 'count_field', 'id_field'),
            ('geometry',), where='grid')
    if 'geometry' in grid:
        if 'geometry-grid' not in manifest.get('requires', []):
            raise ValueError('grid.geometry requires geometry-grid capability')
        geometry = grid['geometry']
        _object(geometry, ('column_pattern', 'row_pattern', 'total_row_pattern', 'alignment', 'tolerance'),
                ('row_label_zone', 'header_merge_gap', 'header_alignment', 'end_pattern', 'subtotal_rows',
                 'total_columns'), where='grid.geometry')
        extensions = {'row_label_zone', 'header_merge_gap', 'header_alignment', 'end_pattern'} & geometry.keys()
        if extensions and 'geometry-grid-v2' not in requirements:
            raise ValueError('Extended geometry options require geometry-grid-v2')
        if 'row_label_zone' in geometry and type(geometry['row_label_zone']) is not bool:
            raise ValueError('row_label_zone must be boolean')
        if geometry.get('header_alignment', geometry['alignment']) not in ('left', 'center', 'right'):
            raise ValueError('Invalid header_alignment')
        if 'header_merge_gap' in geometry:
            gap = geometry['header_merge_gap']
            if type(gap) not in (int, float) or not math.isfinite(gap) or not 0 < gap <= 20:
                raise ValueError('header_merge_gap must be positive and at most 20 PDF points')
        for key in ('column_pattern', 'row_pattern'):
            _pattern(geometry[key], capture=True)
        _pattern(geometry['total_row_pattern'])
        if 'end_pattern' in geometry:
            _pattern(geometry['end_pattern'])
        if geometry['alignment'] not in ('left', 'center', 'right'):
            raise ValueError('grid.geometry.alignment must be left, center or right')
        tolerance = geometry['tolerance']
        if type(tolerance) not in (int, float) or not math.isfinite(tolerance) or not 0 < tolerance <= 30:
            raise ValueError('grid.geometry.tolerance must be finite, positive and at most 30')
    for key in ('after_pattern', 'exclude_pattern', 'axis_marker', 'total_pattern'):
        _pattern(grid[key])
    for key in ('count_field', 'id_field'):
        if not isinstance(grid[key], str) or grid[key] not in fields:
            raise ValueError(f'grid.{key} must reference an extraction field')
    _schema(documents.get('schemas/records.json'), set(fields) | _RECORD_IDS,
            _RECORD_IDS | {grid['id_field'], grid['count_field']}, 'records')
    subtotal_fields = set()
    subtotal_rows = grid.get('geometry', {}).get('subtotal_rows')
    if subtotal_rows is not None or 'subtotal_rows' in grid.get('geometry', {}):
        if 'grid-subtotals' not in requirements:
            raise ValueError('Named subtotal rows require grid-subtotals')
        if not isinstance(subtotal_rows, list) or not 1 <= len(subtotal_rows) <= 8:
            raise ValueError('grid.geometry.subtotal_rows must contain 1–8 rules')
        total_fields = set()
        for rule in subtotal_rows:
            _object(rule, ('field', 'pattern', 'total_field'), where='grid subtotal rule')
            key, total = rule['field'], rule['total_field']
            if (not isinstance(key, str) or not _FIELD.fullmatch(key)
                    or key in _DETAIL_IDS | set(fields) | {'row_label_raw', 'column_label_raw'}
                    or key in subtotal_fields):
                raise ValueError('Invalid or duplicate grid subtotal field')
            if not isinstance(total, str) or total not in fields or total in total_fields:
                raise ValueError('Grid subtotal must reference a distinct extraction total field')
            _pattern(rule['pattern'])
            subtotal_fields.add(key)
            total_fields.add(total)
    column_fields = _validate_total_columns(grid, fields, grid_scoped, requirements)
    detail_fields = _DETAIL_IDS | subtotal_fields | column_fields
    if 'detail-context' in requirements:
        detail_fields = detail_fields | set(fields) | {'row_label_raw', 'column_label_raw'}
    _schema(documents.get('schemas/details.json'), detail_fields,
            _DETAIL_IDS | subtotal_fields | column_fields, 'details')
    if documents['schemas/records.json']['name'].casefold() == documents['schemas/details.json']['name'].casefold():
        raise ValueError('Records and details sheet names must differ')
    if any(documents[f'schemas/{kind}.json']['name'].casefold() == 'raw extraction'
           for kind in ('records', 'details')):
        raise ValueError('Raw extraction is a reserved sheet name')
    _validate_extraction_checks(documents, fields)


def _validate_total_columns(grid, fields, grid_scoped, requirements):
    """Check `grid.geometry.total_columns`; return the detail fields it adds."""
    geometry = grid.get('geometry', {})
    if 'total_columns' not in geometry:
        if grid_scoped:
            raise ValueError('Grid-scope fields need grid.geometry.total_columns')
        return set()
    if 'grid-total-columns' not in requirements:
        raise ValueError('grid.geometry.total_columns requires grid-total-columns')
    if 'subtotal_rows' in geometry:
        raise ValueError('grid.geometry.total_columns cannot be combined with subtotal_rows')
    rules = geometry['total_columns']
    if not isinstance(rules, list) or not 1 <= len(rules) <= 8:
        raise ValueError('grid.geometry.total_columns must contain 1–8 rules')
    column_fields, totals = set(), set()
    for rule in rules:
        _object(rule, ('field', 'pattern', 'total_field'), ('rounded',), where='grid total column')
        key, total = rule['field'], rule['total_field']
        if (not isinstance(key, str) or not _FIELD.fullmatch(key)
                or key in _DETAIL_IDS | set(fields) | {'row_label_raw', 'column_label_raw'}
                or key in column_fields):
            raise ValueError('Invalid or duplicate grid total-column field')
        if not isinstance(total, str) or total not in fields or total in totals:
            raise ValueError('Grid total column must reference a distinct extraction total field')
        _pattern(rule['pattern'])
        if 'rounded' in rule:
            _boolean(rule['rounded'], 'grid total column rounded')
        column_fields.add(key)
        totals.add(total)
    if any(rule.get('rounded') and rule['total_field'] == grid['count_field'] for rule in rules):
        raise ValueError('The count total column holds whole counts; it cannot be rounded')
    # A grid field is a printed total, so it must name one of these columns; the
    # parent ID is needed before the grid is read, so it cannot come from it.
    if grid_scoped - totals:
        raise ValueError('Each grid-scope field must be the total_field of a total column')
    if grid['id_field'] in grid_scoped:
        raise ValueError('grid.id_field cannot be a grid-scope field')
    return column_fields


def _validate_summary_rows(documents, extraction, fields):
    config = extraction['summary_rows']
    _object(config, ('row_pattern', 'end_pattern', 'row_radius', 'columns'), where='summary_rows')
    for key in ('row_pattern', 'end_pattern'):
        _pattern(config[key])
    radius = config['row_radius']
    if type(radius) not in (int, float) or not 0 < radius <= 72:
        raise ValueError('summary_rows.row_radius must be greater than 0 and at most 72 points')
    columns = config['columns']
    block_fields = {field['id'] for field in extraction['fields'] if field['scope'] == 'block'}
    if not isinstance(columns, dict) or not block_fields or set(columns) != block_fields:
        raise ValueError('summary_rows.columns must map every block field to a range')
    ranges = []
    for bounds in columns.values():
        if (not isinstance(bounds, list) or len(bounds) != 2
                or any(type(v) not in (int, float) or not -10000 <= v <= 10000 for v in bounds)
                or bounds[0] >= bounds[1]):
            raise ValueError('summary_rows column bounds must be ordered offsets in PDF points')
        ranges.append(bounds)
    ranges.sort()
    if any(left[1] > right[0] for left, right in zip(ranges, ranges[1:])):
        raise ValueError('summary_rows columns must not overlap')
    _schema(documents.get('schemas/records.json'), set(fields) | _RECORD_IDS,
            set(fields) | _RECORD_IDS, 'records')
    if documents['schemas/records.json']['name'].casefold() == 'raw extraction':
        raise ValueError('Raw extraction is a reserved sheet name')
    if 'tally_sheet' in extraction:
        tally = extraction['tally_sheet']
        _object(tally, ('name', 'bundle_pattern', 'grid_pattern'), where='tally_sheet')
        name = _text(tally['name'], 'tally_sheet.name')
        if (len(name) > 31 or any(c in name for c in '[]:*?/\\') or
                name.startswith("'") or name.endswith("'") or any(ord(c) < 32 for c in name)):
            raise ValueError('tally_sheet: invalid Excel sheet name')
        if name.casefold() in {'history', 'raw extraction', documents['schemas/records.json']['name'].casefold()}:
            raise ValueError('tally_sheet: reserved or duplicate sheet name')
        # The label alone is enough: the extractor reads the ID that follows
        # it, so OCR variants of the label need no capture group. One is used
        # when present.
        _pattern(tally['bundle_pattern'])
        _pattern(tally['grid_pattern'])
    if 'schemas/details.json' in documents:
        raise ValueError('Summary rows do not have a details schema')


def _validate_extraction_checks(documents, fields, row_mode=False):
    validation = documents.get('validation.json')
    _object(validation, ('unique_fields', 'ambiguous', 'reconcile_count'),
            ('row_totals',) if row_mode else (), where='validation')
    if 'row_totals' in validation:
        rule = validation['row_totals']
        _object(rule, ('pattern', 'fields'), where='row_totals')
        _pattern(rule['pattern'])
        integer_fields = {f['id'] for f in documents['extraction.json']['fields']
                          if f['type'] == 'integer' and f['scope'] == 'block'}
        ids = _list(rule['fields'], 'row_totals.fields')
        if not ids or any(not isinstance(key, str) or key not in integer_fields for key in ids):
            raise ValueError('row_totals.fields must reference integer block fields')
        _unique(ids, 'row_totals fields')
    if row_mode and validation['reconcile_count'] is not False:
        raise ValueError('Grid count reconciliation is not available for summary rows')
    for key in ('unique_fields', 'ambiguous'):
        for rule in _list(validation[key], key):
            _object(rule, ('field', 'message', 'pattern') if key == 'ambiguous' else
                    ('field', 'message'), where=key)
            if not isinstance(rule['field'], str) or rule['field'] not in set(fields) | _RECORD_IDS:
                raise ValueError(f'{key}: unknown field reference')
            _text(rule['message'], 'validation message')
            if key == 'ambiguous':
                _pattern(rule['pattern'])
    _boolean(validation['reconcile_count'], 'reconcile_count')


def _safe_path(name: str) -> str:
    """Portable relative paths only, including on POSIX when reading ZIPs."""
    if not isinstance(name, str) or not name or '\\' in name or '\x00' in name:
        raise ValueError(f'Unsafe pack path: {name!r}')
    parts = name.split('/')
    if any(p in ('', '.', '..') or ':' in p or p.endswith((' ', '.')) or
           any(ord(c) < 32 for c in p) for p in parts):
        raise ValueError(f'Unsafe pack path: {name!r}')
    # Device names are unsafe on Windows, even with an extension.
    reserved = {'con', 'prn', 'aux', 'nul'} | {f'{p}{n}' for p in ('com', 'lpt') for n in range(1, 10)}
    if any(p.split('.')[0].casefold() in reserved or any(c in p for c in '<>"|?*') for p in parts):
        raise ValueError(f'Unsafe Windows pack path: {name!r}')
    return str(PurePosixPath(name))


def _has_symlink(path: Path) -> bool:
    return any(part.is_symlink() for part in (path, *path.parents))


def _inventory(root: Path):
    if _has_symlink(root) or not root.is_dir():
        raise ValueError(f'Pack root must be a real directory: {root}')
    result, names, total = [], set(), 0
    # Bound directory entries too; empty-directory bombs must not evade MAX_FILES.
    entries = 0
    for current, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            entries += 1
            if entries > MAX_FILES * 2:
                raise ValueError('Pack has too many directory entries')
            path = Path(current) / name
            relative = _safe_path(path.relative_to(root).as_posix())
            folded = relative.casefold()
            if folded in names:
                raise ValueError(f'Duplicate case-insensitive pack path: {relative}')
            names.add(folded)
            mode = path.lstat().st_mode
            if stat.S_ISLNK(mode) or not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
                raise ValueError(f'Pack contains a symlink or special file: {relative}')
            if stat.S_ISREG(mode):
                if path.suffix.lower() not in ALLOWED_SUFFIXES:
                    raise ValueError(f'Disallowed pack file: {relative}; only JSON, MD, TXT, PDF allowed')
                size = path.stat().st_size
                total += size
                result.append((relative, path))
                if size > MAX_MEMBER_SIZE or total > MAX_TOTAL_SIZE or len(result) > MAX_FILES:
                    raise ValueError('Pack size limit exceeded (4MiB/file, 16MiB total, 100 files)')
    return sorted(result)


def _json_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f'Duplicate JSON key: {key}')
        result[key] = value
    return result


def _read_json(data, name):
    try:
        return json.loads(data.decode('utf-8'), object_pairs_hook=_json_pairs,
                          parse_constant=lambda value: (_ for _ in ()).throw(ValueError(f'Invalid JSON number: {value}')))
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise ValueError(f'Invalid JSON in {name}: {exc}') from exc


def load_pack(path) -> Pack:
    """Pure directory loader: validate all files and return a content digest."""
    root = Path(path).absolute()
    documents, digest = {}, hashlib.sha256()
    total = 0
    for relative, member in _inventory(root):
        with member.open('rb') as stream:
            data = stream.read(MAX_MEMBER_SIZE + 1)
        total += len(data)
        if len(data) > MAX_MEMBER_SIZE or total > MAX_TOTAL_SIZE:
            raise ValueError('Pack size limit exceeded while reading')
        encoded = relative.encode('utf-8')
        digest.update(len(encoded).to_bytes(4, 'big'))
        digest.update(encoded)
        digest.update(len(data).to_bytes(8, 'big'))
        digest.update(data)
        if member.suffix.lower() == '.json':
            documents[relative] = _read_json(data, relative)
    _validate(documents)
    return Pack(root, documents['manifest.json'], documents.get('recognition.json'),
                documents.get('extraction.json'), documents.get('schemas/records.json'),
                documents.get('schemas/details.json'), documents.get('validation.json'),
                documents.get('profile.json'), digest.hexdigest())


def default_pack_root() -> Path:
    if os.name == 'nt':
        base = Path(os.environ.get('LOCALAPPDATA', Path.home() / 'AppData' / 'Local'))
        return base / 'SummitFormConverter' / 'packs'
    return Path(os.environ.get('XDG_DATA_HOME', Path.home() / '.local' / 'share')) / 'summit-form-converter' / 'packs'


def _state_path(root=None):
    return Path(root if root is not None else default_pack_root()) / '.disabled.json'


def _disabled(root=None):
    path = _state_path(root)
    if not path.exists():
        return set()
    if path.is_symlink() or path.stat().st_size > MAX_MEMBER_SIZE:
        raise ValueError(f'Unsafe disabled state file: {path}')
    values = _read_json(path.read_bytes(), path)
    for value in _list(values, 'disabled pack ids'):
        _identifier(value)
    return set(values)


def is_enabled(pack: Pack, root=None) -> bool:
    return pack.id not in _disabled(root)


def set_enabled(pack_id: str, enabled: bool, root=None):
    _identifier(pack_id)
    _boolean(enabled, 'enabled')
    disabled = _disabled(root)
    (disabled.discard if enabled else disabled.add)(pack_id)
    target = _state_path(root)
    if _has_symlink(target.parent):
        raise ValueError(f'Installed state directory must not contain symlinks: {target.parent}')
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix='.disabled-', dir=target.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(sorted(disabled), stream)
            stream.write('\n')
        os.replace(temp, target)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def _candidates(root):
    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        return
    pending, visited = [(root, 0)], 0
    while pending:
        path, depth = pending.pop()
        visited += 1
        if visited > 10000:
            _LOG.warning('Pack discovery stopped at 10000 directories: %s', root)
            return
        if (path / 'manifest.json').is_file():
            yield path
            continue
        if depth < 3:
            try:
                with os.scandir(path) as entries:
                    for index, entry in enumerate(entries):
                        if index >= 10000:
                            _LOG.warning('Pack discovery directory entry limit: %s', path)
                            break
                        if not entry.name.startswith('.') and entry.is_dir(follow_symlinks=False):
                            pending.append((Path(entry.path), depth + 1))
            except OSError as exc:
                _LOG.warning('Cannot scan pack directory %s: %s', path, exc)


def discover_packs(root=None, paths=None) -> list[Pack]:
    """Discover valid packs, including disabled ones; conflicting identities fail."""
    sources = [Path(root) if root is not None else default_pack_root()]
    sources.extend(Path(p) for p in (paths if paths is not None else
                   os.environ.get('SUMMIT_PACK_PATH', '').split(os.pathsep)) if p)
    if root is None and paths is None:
        # Pack checkouts beside this one: <workspace>/summit_form_converter/src/
        # and <workspace>/sfp-content-packs/packs.
        from appinfo import bundle_root
        workspace = bundle_root().parent
        sources.extend(workspace / name / 'packs' for name in ('sfp_content_packs', 'sfp-content-packs'))
    found = {}
    for source in sources:
        for candidate in _candidates(source):
            try:
                pack = load_pack(candidate)
            except (ValueError, OSError) as exc:
                _LOG.warning('Skipping invalid pack %s: %s', candidate, exc)
                continue
            key = (pack.id, pack.version)
            if key in found and found[key].digest != pack.digest:
                raise ValueError(f'Conflicting content for pack {pack.id} {pack.version}: {found[key].root} and {pack.root}')
            found.setdefault(key, pack)
    return [found[key] for key in sorted(found)]


def list_packs(include_disabled=False, *, root=None, paths=None) -> list[Pack]:
    packs = discover_packs(root=root, paths=paths)
    disabled = set() if include_disabled else _disabled(root)
    return [pack for pack in packs if pack.id not in disabled]


def _extract_zip(source, destination):
    try:
        with zipfile.ZipFile(source) as archive:
            members = archive.infolist()
            if len(members) > MAX_FILES * 2:
                raise ValueError('Archive has too many entries')
            names, total, count = set(), 0, 0
            for member in members:
                raw = member.filename[:-1] if member.is_dir() else member.filename
                name = _safe_path(raw)
                if name.casefold() in names:
                    raise ValueError(f'Duplicate case-insensitive ZIP path: {name}')
                names.add(name.casefold())
                mode = member.external_attr >> 16
                kind = stat.S_IFMT(mode)
                if kind not in (0, stat.S_IFREG, stat.S_IFDIR) or (kind == stat.S_IFDIR) != member.is_dir() and kind:
                    raise ValueError(f'ZIP symlink or special file: {name}')
                if member.flag_bits & 1:
                    raise ValueError(f'Encrypted ZIP member: {name}')
                target = destination.joinpath(*PurePosixPath(name).parts)
                if member.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                if target.suffix.lower() not in ALLOWED_SUFFIXES:
                    raise ValueError(f'Disallowed pack file: {name}')
                count += 1
                total += member.file_size
                if count > MAX_FILES or member.file_size > MAX_MEMBER_SIZE or total > MAX_TOTAL_SIZE:
                    raise ValueError('Archive size limit exceeded')
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member) as stream:
                    data = stream.read(MAX_MEMBER_SIZE + 1)
                if len(data) != member.file_size or len(data) > MAX_MEMBER_SIZE:
                    raise ValueError(f'Archive member size mismatch: {name}')
                target.write_bytes(data)
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, OSError) as exc:
        raise ValueError(f'Cannot unpack archive: {exc}') from exc


def _installed_path(root, pack_id, version):
    root = Path(root if root is not None else default_pack_root())
    _identifier(pack_id)
    _identifier(version, version=True)
    if _has_symlink(root / pack_id / version):
        raise ValueError('Installed pack paths must not be symlinks')
    return root, root / pack_id / version


def install_pack(source, root=None) -> Pack:
    source = Path(source)
    with tempfile.TemporaryDirectory(prefix='summit-pack-') as temp:
        staging = Path(temp) / 'pack'
        staging.mkdir()
        if source.is_dir():
            # Validate before copying so symlinks/special files are never followed.
            original = load_pack(source)
            for relative, member in _inventory(source):
                target = staging / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(member, target)
            pack = load_pack(staging)
            if pack.digest != original.digest:
                raise ValueError('Source pack changed during installation')
        else:
            if source.suffix.lower() != '.summitpack':
                raise ValueError('Install source must be a pack directory or .summitpack ZIP')
            _extract_zip(source, staging)
            pack = load_pack(staging)
        install_root, destination = _installed_path(root, pack.id, pack.version)
        if destination.exists():
            existing = load_pack(destination)
            if existing.digest != pack.digest:
                raise ValueError(f'Pack {pack.id} {pack.version} already installed with different content')
            return existing
        destination.parent.mkdir(parents=True, exist_ok=True)
        # A temporary sibling ensures the final rename is atomic on this filesystem.
        with tempfile.TemporaryDirectory(prefix='.install-', dir=install_root) as local:
            ready = Path(local) / 'pack'
            shutil.copytree(staging, ready)
            load_pack(ready)
            try:
                ready.rename(destination)
            except OSError:
                if destination.is_dir() and load_pack(destination).digest == pack.digest:
                    return load_pack(destination)
                raise ValueError(f'Cannot atomically install pack at {destination}') from None
        return load_pack(destination)


def remove_pack(pack_id, version, root=None):
    _, destination = _installed_path(root, pack_id, version)
    if not destination.is_dir():
        raise ValueError(f'Installed pack not found: {pack_id} {version}')
    shutil.rmtree(destination)


def build_pack(path, output) -> Path:
    pack = load_pack(path)
    output = Path(output)
    if output.suffix.lower() != '.summitpack':
        raise ValueError('Output must end in .summitpack')
    if output.resolve().is_relative_to(pack.root.resolve()):
        raise ValueError('Build output must be outside the pack directory')
    output.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.build-', dir=output.parent)
    os.close(fd)
    try:
        with zipfile.ZipFile(temporary, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            for relative, member in _inventory(pack.root):
                archive.write(member, relative)
        with tempfile.TemporaryDirectory(prefix='summit-build-') as check:
            _extract_zip(temporary, Path(check))
            if load_pack(check).digest != pack.digest:
                raise ValueError('Source pack changed during build')
        os.replace(temporary, output)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return output


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, help='Override installed pack directory')
    commands = parser.add_subparsers(dest='command', required=True)
    listing = commands.add_parser('list')
    listing.add_argument('--all', action='store_true', help='Include disabled packs')
    for verb in ('inspect', 'install'):
        commands.add_parser(verb).add_argument('path', type=Path)
    remove = commands.add_parser('remove')
    remove.add_argument('id')
    remove.add_argument('version')
    for verb in ('enable', 'disable'):
        commands.add_parser(verb).add_argument('id')
    build = commands.add_parser('build')
    build.add_argument('path', type=Path)
    build.add_argument('output', type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == 'list':
            for pack in list_packs(args.all, root=args.root):
                state = 'enabled' if is_enabled(pack, args.root) else 'disabled'
                print(f'{pack.id}\t{pack.version}\t{state}\t{pack.name}')
        elif args.command == 'inspect':
            pack = load_pack(args.path)
            print(json.dumps({'manifest': pack.manifest, 'digest': pack.digest,
                              'root': str(pack.root)}, indent=2))
        elif args.command == 'install':
            pack = install_pack(args.path, root=args.root)
            print(f'Installed {pack.id} {pack.version}: {pack.root}')
        elif args.command == 'remove':
            remove_pack(args.id, args.version, root=args.root)
        elif args.command in ('enable', 'disable'):
            set_enabled(args.id, args.command == 'enable', root=args.root)
        elif args.command == 'build':
            print(build_pack(args.path, args.output))
    except (ValueError, OSError) as exc:
        parser.exit(2, f'contentpacks: {exc}\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
