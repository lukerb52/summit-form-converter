"""Score language models driving Summit on the reference scans (opt-in: needs a model).

usage:
  tools/ai_eval.py --list                                   # the tasks and what they check
  tools/ai_eval.py --model qwen2.5vl:7b                     # Ollama, on this machine
  tools/ai_eval.py --provider anthropic --model claude-sonnet-4-5 --send-to-cloud
  tools/ai_eval.py --model llama3.2-vision --model openai:gpt-5 --out runs --send-to-cloud

Each task names a reference document, how Summit extracts it first, what to ask the
model, and the truth read off the printed page by eye (as `.agentty/olympic_eval.py`
does). Summit extracts, the model works through its tools, and the run is scored on
what it fixed, what it broke, what it left alone, whether every cell it wrote carries
a ✓ mark (hard rule 8), and what it cost in tool errors, tokens and time. Nothing is
compared that the truth does not cover; an edit elsewhere is reported, never guessed at.

Own tasks go in a JSON file (`--tasks FILE`), a list of objects shaped like TASKS below:
truth is either rows keyed by a column ("rows") or, for a whole document, "reconciles".
At 300 DPI with its own pack Summit already reads all 30 Olympic numbers right, so that
task mostly asks whether a model leaves correct cells alone; `"recognition": "whole"` in
a task file (whole-page OCR, needs `ocrmypdf`) turns it into a repair test.
"""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]           # this checkout
WORKSPACE = ROOT.parent                              # holds the content-pack checkout too
sys.path.insert(0, str(ROOT / 'src'))
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
for name in ('sfp-content-packs', 'sfp_content_packs'):
    if (WORKSPACE / name / 'packs').is_dir():
        os.environ.setdefault('SUMMIT_PACK_PATH', str(WORKSPACE / name / 'packs'))
        REFERENCE = WORKSPACE / name / 'reference_pdfs'
        break
else:
    REFERENCE = WORKSPACE / 'sfp-content-packs' / 'reference_pdfs'

# Read off reference_pdfs/input/packing_list/olympic.pdf by eye: pack no -> pieces, footage.
OLYMPIC = {'4526BF': ('113', '661'), '93240DE': ('220', '837'), '94810DE': ('210', '832'),
           '94819DE': ('221', '839'), '94830DE': ('217', '837'), '94836DE': ('211', '833'),
           '94841DE': ('213', '836'), '94895DE': ('217', '833'), '94898DE': ('214', '1,055'),
           '94912DE': ('216', '1,054'), '94925DE': ('205', '1,285'), '94942DE': ('205', '1,040'),
           '98281DE': ('209', '1,049'), '98312DE': ('214', '1,056'), '98329DE': ('219', '1,068')}

TASKS = [
    {'id': 'olympic-pack-totals',
     'document': 'input/packing_list/olympic.pdf',
     'extract': {'pack': 'org.summit.olympic-packing-slip-tally', 'recognition': 'table', 'resolution': '300'},
     'task': 'Check every pack\'s Pieces and Footage on the Packs sheet against the printed slip: zoom '
             'into the cell on the page (view_region) before you decide, and use the slip\'s own total of '
             '14,115 board feet as a cross-check. Correct only what OCR misread, and leave a number that '
             'is already right alone. Leave anything you cannot read blank with a reason instead of '
             'guessing.',
     'truth': {'sheet': 'Packs', 'key': 'Pack No', 'columns': ['Pieces', 'Footage'],
               'rows': {pack: dict(zip(('Pieces', 'Footage'), values)) for pack, values in OLYMPIC.items()}}},
    {'id': 'goodfellow-checks',
     'document': 'input/packing_list/Goodfellow.pdf',
     'extract': {'pack': 'org.summit.goodfellow-tallies', 'recognition': 'table', 'resolution': '300'},
     'task': 'Work through the cells Summit marked for checking on this scan (list_checks). For each one, '
             'look at the spot on the page it was read from (cell_evidence, then view_region) and correct '
             'the value if OCR misread it; leave it blank with a reason if the scan cannot be read. Then '
             'check each table against its printed totals and say which still do not reconcile.',
     'truth': {'reconciles': True}},
]


# -- reading the document ----------------------------------------------------------------

def _grids(session):
    """Every table as plain rows: {name: [[cell, …], …]}, row 0 being the heading."""
    session.call('summit_status', {})  # syncs the shown table into the bundle
    window = session.window
    bundle = window.extraction_bundle
    if bundle:
        return {name: [list(row) for row in rows] for name, rows in bundle.get('sheets', {}).items()}
    return {'Data': [list(row) for row in window.rows]} if window.rows else {}


def _same(left, right):
    """Cells a person would call the same number: 1,055 is 1055 is '1055 '."""
    clean = (str(left).replace(',', '').replace(' ', '').casefold(),
             str(right).replace(',', '').replace(' ', '').casefold())
    return clean[0] == clean[1]


def _truth_cells(grids, truth):
    """[(sheet, row, column, wanted)] for the truth's rows, plus the rows it could not find."""
    sheet = truth.get('sheet')
    rows = grids.get(sheet) or []
    if not rows:
        return [], sorted(truth.get('rows', {}))
    head = [str(cell).strip().casefold() for cell in rows[0]]
    key = head.index(str(truth['key']).strip().casefold()) if str(truth['key']).strip().casefold() in head else None
    if key is None:
        return [], sorted(truth.get('rows', {}))
    wanted, missing = [], []
    for name, values in truth.get('rows', {}).items():
        found = [r for r in range(1, len(rows)) if key < len(rows[r]) and _same(rows[r][key], name)]
        if not found:
            missing.append(name)
            continue
        for column, value in values.items():
            index = head.index(column.strip().casefold()) if column.strip().casefold() in head else None
            if index is None:
                missing.append(f'{name}.{column}')
            else:
                wanted.append((sheet, found[0], index, value))
    return wanted, sorted(missing)


def _changed(before, after):
    """Cells whose value changed: [(sheet, row, column)]. Reshaped tables are reported, not diffed."""
    changed, reshaped = [], []
    for sheet, rows in after.items():
        old = before.get(sheet)
        if old is None or len(old) != len(rows):
            reshaped.append(sheet)
            continue
        for r, row in enumerate(rows):
            if len(old[r]) != len(row):
                reshaped.append(sheet)
                break
            changed.extend((sheet, r, c) for c, value in enumerate(row) if str(value) != str(old[r][c]))
    return changed, sorted(set(reshaped))


def _unmarked(session, changed):
    """Changed cells with no ✓ mark: hard rule 8 says every cell a tool writes gets one."""
    import exporters
    bundle = session.window.extraction_bundle or {}
    return [f'{sheet}!r{row}c{column}' for sheet, row, column in changed
            if row and not exporters.cell_needs_recheck(bundle, sheet, row - 1, column)]


# -- one task, one model -----------------------------------------------------------------

def _score(task, before, after, session, result):
    """What the model got right, wrong and left, against the task's truth."""
    import llm_agent
    truth = task.get('truth') or {}
    cells, missing = _truth_cells(after, truth)
    changed, reshaped = _changed(before, after)
    score = {'truth_cells': len(cells), 'rows_not_found': missing, 'reshaped_tables': reshaped,
             'fixed': 0, 'broken': 0, 'missed': 0, 'already_right': 0, 'wrong': []}
    for sheet, row, column, wanted in cells:
        old = before.get(sheet, [[]] * (row + 1))[row][column] if row < len(before.get(sheet, [])) else ''
        new = after[sheet][row][column]
        was, now = _same(old, wanted), _same(new, wanted)
        score['already_right'] += was and now
        score['fixed'] += now and not was
        score['broken'] += was and not now
        score['missed'] += not now and not was
        if not now:
            score['wrong'].append({'cell': f'{sheet}!r{row}c{column}', 'wanted': wanted, 'got': new,
                                   'was': old})
    scored = {(sheet, row, column) for sheet, row, column, _ in cells}
    score['edits_outside_the_truth'] = [f'{sheet}!r{row}c{column}' for sheet, row, column in changed
                                        if (sheet, row, column) not in scored]
    score['unmarked_changes'] = _unmarked(session, changed)
    needs = llm_agent.needs_person(session)
    score['needs_person'] = {key: needs[key] for key in
                             ('marked_cells', 'open_checks', 'pending_proposals') if key in needs}
    score['totals_not_reconciled'] = len(needs.get('totals_not_reconciled') or [])
    if truth.get('reconciles'):
        score['reconciles'] = not needs.get('totals_not_reconciled')
    score['changes'] = len(result.changes)
    score['tool_errors'] = result.tool_errors
    return score


def _run_task(task, provider, options, out):
    """Open, extract, let the model work, then score it: one report dict."""
    from automation_session import HeadlessSession
    import llm_agent
    document = REFERENCE / task['document']
    report = {'task': task['id'], 'document': str(document), 'model': provider.describe(),
              'mode': options.mode, 'pdf_view': options.pdf_view, 'asked': []}
    if not document.is_file():
        report['error'] = f'{document} is not here: the reference documents are private and not in the repo.'
        return report
    folder = out / task['id']
    folder.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    with HeadlessSession(roots=[folder, document.parent], allow_overwrite=True) as session:
        opened = session.call('open_document', {'path': str(document), 'discard_unsaved': True})
        if not opened['ok']:
            report['error'] = opened['error']
            return report
        scan = dict(task.get('extract') or {}, discard_unsaved=True, timeout_seconds=options.timeout)
        if options.resolution:
            scan['resolution'] = options.resolution
        extracted = session.call('extract', scan)
        report['extract'] = {'ok': extracted['ok'], 'summary': extracted.get('summary') or extracted.get('error')}
        report['extract_seconds'] = round(time.monotonic() - started, 1)
        if not extracted['ok']:
            report['error'] = extracted['error']
            return report
        before = _grids(session)
        limits = llm_agent.default_limits(options.mode)
        for name, value in (('steps', options.max_steps), ('seconds', options.max_minutes and
                                                           options.max_minutes * 60),
                            ('tokens', options.max_tokens)):
            if value:
                setattr(limits, name, value)

        def approve(kind, question):  # nothing is asked within the boundaries; record the rest
            report['asked'].append({'kind': kind, 'question': question})
            return True

        agent = llm_agent.Agent(session, provider, mode=options.mode, pdf_view=options.pdf_view, limits=limits,
                                output_folder=folder, approve=approve, tools=options.tools,
                                tool_calls=options.tool_calls, on_event=_printer(options))
        model_started = time.monotonic()
        result = agent.run(task['task'])
        report['run'] = result.as_dict()
        report['run_seconds'] = round(time.monotonic() - model_started, 1)
        if options.mode == 'propose':  # score what it meant to do, as a person who agrees would
            applied = 0
            for proposal in llm_agent.pending_proposals(session.window):
                try:
                    llm_agent.apply_proposal(session, proposal)
                    applied += 1
                except Exception as error:  # a proposal that no longer fits the table
                    report.setdefault('proposal_errors', []).append(str(error))
            report['proposals_applied'] = applied
        report['score'] = _score(task, before, _grids(session), session, result)
        if options.keep:
            saved = session.call('save_project', {'path': str(folder / f'{document.stem}.summitfc'),
                                                  'overwrite': True})
            report['project'] = saved.get('path') or saved.get('error')
    return report


def _printer(options):
    if options.quiet:
        return None

    def show(entry):
        if entry['type'] == 'tool':
            state = 'proposed' if entry.get('proposed') else 'ok' if entry['ok'] else 'failed'
            print(f'    [{entry["step"]}] {entry["name"]}: {state}: {entry["summary"][:120]}', file=sys.stderr)
        elif entry['type'] == 'text' and options.verbose:
            sys.stderr.write(entry['text'])
            sys.stderr.flush()
        elif entry['type'] == 'stop' and entry['status'] != 'done':
            print(f'    stopped: {entry["reason"]}', file=sys.stderr)
    return show


# -- the models asked for ------------------------------------------------------------------

def _providers(options, parser):
    """One provider a --model: MODEL for --provider, or PRESET:MODEL for another."""
    import llm_providers as llm
    made = []
    for wanted in options.model:
        preset, colon, model = wanted.partition(':')
        if not colon or preset not in llm.PRESETS:
            preset, model = options.provider, wanted
        try:
            provider = llm.make_provider(preset, model, base_url=options.base_url, context=options.context,
                                         tool_calls=options.tool_calls,
                                         key=os.environ.get(options.api_key_env or '') or None)
        except llm.ProviderError as error:
            parser.error(str(error))
        if provider.where == 'cloud' and not options.send_to_cloud:
            parser.error(f'{provider.label} runs in the cloud ({provider.base_url}). Each document would send '
                         'it:\n' + '\n'.join(f'  - {item}' for item in llm.CLOUD_SENDS)
                         + '\nAdd --send-to-cloud to agree, or evaluate a model on this machine.')
        made.append(provider)
    return made


def _line(report):
    score, run = report.get('score') or {}, report.get('run') or {}
    if report.get('error'):
        return f'  {report["task"]}: failed: {report["error"][:140]}'
    tokens = run.get('tokens') or {}
    return (f'  {report["task"]}: fixed {score["fixed"]}, broke {score["broken"]}, left {score["missed"]}, '
            f'kept {score["already_right"]} of {score["truth_cells"]} checked cell(s)'
            + (f', reconciles {score["reconciles"]}' if 'reconciles' in score else '')
            + f'; {score["changes"]} change(s), {len(score["unmarked_changes"])} unmarked, '
              f'{score["tool_errors"]} tool error(s), {run.get("steps", 0)} step(s), '
              f'{tokens.get("input", 0) + tokens.get("output", 0)} tokens, {report.get("run_seconds", 0)} s'
            + ('' if run.get('status') == 'done' else f'; {run.get("status")}: {run.get("reason")}'))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--model', action='append', default=[], metavar='MODEL',
                        help='A model to score, repeatable: NAME for --provider, or PRESET:NAME.')
    parser.add_argument('--provider', default='ollama', help='Who runs a bare --model (default ollama).')
    parser.add_argument('--base-url', metavar='URL', help='The provider\'s address (azure and custom need one).')
    parser.add_argument('--api-key-env', metavar='NAME', help='Read the API key from this variable instead.')
    parser.add_argument('--context', type=int, metavar='TOKENS', help='The model\'s context window.')
    parser.add_argument('--tool-calls', default='auto', help='native, json-text or auto (default).')
    parser.add_argument('--tools', choices=['auto', 'all', 'core'], default='auto',
                        help='Every tool, or the small core set (default: core for json-text, else all).')
    parser.add_argument('--mode', choices=['autopilot', 'propose'], default='autopilot',
                        help='autopilot (default), or propose: its proposals are applied, then scored.')
    parser.add_argument('--pdf-view', choices=['whole', 'on-request', 'text'], default='whole')
    parser.add_argument('--task', action='append', default=[], metavar='ID', help='Only this task, repeatable.')
    parser.add_argument('--tasks', metavar='FILE', help='A JSON file of tasks to use instead of the built-in ones.')
    parser.add_argument('--list', action='store_true', help='Print the tasks and stop.')
    parser.add_argument('--out', metavar='DIR', help='Keep the runs here (default: a temporary folder).')
    parser.add_argument('--keep', action='store_true', help='Also save a .summitfc of each run for the window.')
    parser.add_argument('--resolution', help='Override every task\'s scan resolution (auto or a DPI).')
    parser.add_argument('--timeout', type=int, default=3600, metavar='SECONDS', help='Give up on an extraction.')
    parser.add_argument('--max-steps', type=int, metavar='N', help='Most model replies a task.')
    parser.add_argument('--max-minutes', type=float, metavar='N', help='Most minutes a task.')
    parser.add_argument('--max-tokens', type=int, metavar='N', help='Token budget a task.')
    parser.add_argument('--send-to-cloud', action='store_true', help='Agree that a cloud model sees the pages.')
    parser.add_argument('--quiet', action='store_true', help='Only the result lines.')
    parser.add_argument('--verbose', action='store_true', help='Also print the model\'s words as they arrive.')
    options = parser.parse_args(argv)
    tasks = json.loads(Path(options.tasks).read_text('utf-8')) if options.tasks else TASKS
    if options.task:
        tasks = [task for task in tasks if task['id'] in options.task]
        if not tasks:
            parser.error(f'No task named {", ".join(options.task)}; --list shows them.')
    if options.list:
        for task in tasks:
            truth = task.get('truth') or {}
            checks = (f'{len(truth["rows"])} row(s) of {truth["sheet"]}' if truth.get('rows')
                      else 'the printed totals' if truth.get('reconciles') else 'nothing')
            print(f'{task["id"]}: {task["document"]} (checks {checks})\n    {task["task"][:160]}')
        return 0
    if not options.model:
        parser.error('Name a model with --model (e.g. --model qwen2.5vl:7b for Ollama).')
    from PyQt6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    providers = _providers(options, parser)
    temporary = None if options.out else tempfile.TemporaryDirectory()
    out = Path(options.out).expanduser().resolve() if options.out else Path(temporary.name)
    out.mkdir(parents=True, exist_ok=True)
    reports = []
    try:
        for provider in providers:
            print(f'{provider.label} ({provider.where}):')
            for task in tasks:
                report = _run_task(task, provider, options, out / provider.model.replace('/', '_').replace(':', '_'))
                reports.append(report)
                print(_line(report))
        summary = {'reports': reports}
        if options.out:
            (out / 'ai_eval.json').write_text(json.dumps(summary, indent=2, ensure_ascii=False, default=str),
                                              encoding='utf-8')
            print(f'Wrote {out / "ai_eval.json"}.')
    finally:
        if temporary:
            temporary.cleanup()
    failed = [report for report in reports if report.get('error') or (report.get('run') or {}).get(
        'status') == 'failed']
    unmarked = [report for report in reports if (report.get('score') or {}).get('unmarked_changes')]
    if unmarked:
        print(f'{len(unmarked)} run(s) changed a cell without a ✓ mark: that breaks hard rule 8.', file=sys.stderr)
    return 1 if failed or unmarked else 0


if __name__ == '__main__':
    raise SystemExit(main())
