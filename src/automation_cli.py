"""Summit from a terminal: convert documents unattended, call one automation tool,
or serve the tools to an agent app over MCP.

    summit-form-converter convert IN… --out DIR [--pack auto] [--profile ID]
        [--recognition auto|whole|table|florence] [--resolution auto|DPI]
        [--export xlsx,pdf,csv,json,packing-list-pdf,packing-list-xlsx] [--project] [--overwrite]
    summit-form-converter tool NAME [--args JSON] [--open FILE] [--root DIR]… [--save FILE]
        [--images DIR] [--overwrite]
    summit-form-converter tools [--core]
    summit-form-converter mcp [--root DIR]… [--window] [--read-only] [--overwrite]
    summit-form-converter agent --provider P --model M --task "…" IN… --out DIR
        [--mode autopilot|propose] [--pdf-view whole|on-request|text] [--max-steps N]
        [--send-to-cloud] [--export LIST] [--overwrite]
    summit-form-converter agent --provider P [--model M] --test | --list-models | --store-key

On Windows the same commands run with ``summit-cli.exe``, the console twin of
SummitFormConverter.exe (a window program has no console to print to).

``convert`` uses no AI: it extracts each document as Summit's Scan options step
would, exports through the Export step's writers, and writes ``<name>.report.json``
next to the outputs (the pack chosen and why, warnings, cells marked ✓ to
double-check, totals that do not reconcile). Exit status: 0 clean, 2 done but a
person should review, 1 failed. ``tool`` calls any automation tool once and
prints its JSON result. ``mcp`` is the MCP server (``mcp_server``). ``agent`` lets
a language model do a task on each document (``llm_agent``), unattended: it
writes the model's files, Summit's own exports, a .summitfc with the model's
changes (✓-marked) or proposals for review in the window, and
``<name>.report.json`` (the run, its transcript, and what still needs a person).
A cloud provider needs --send-to-cloud, the user's consent to what is sent. None
of them ever writes over an input file, or replaces an existing output unless
--overwrite is given.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

EXPORTS = {'xlsx': 'xlsx', 'pdf': 'pdf', 'csv': 'csv', 'json': 'json',
           'packing-list-pdf': 'packing_list_pdf', 'packing-list-xlsx': 'packing_list_xlsx'}
OUTPUT_NAMES = {'xlsx': '{stem}.xlsx', 'pdf': '{stem}.pdf', 'csv': '{stem}.zip', 'json': '{stem}.json',
                'packing_list_pdf': '{stem} packing list.pdf', 'packing_list_xlsx': '{stem} packing list.xlsx'}
CLEAN, FAILED, NEEDS_REVIEW = 0, 1, 2


def _parser():
    parser = argparse.ArgumentParser(
        prog='summit-form-converter',
        description='Summit Form Converter without a window: convert documents, or call one tool.')
    commands = parser.add_subparsers(dest='command', required=True, metavar='COMMAND')

    convert = commands.add_parser(
        'convert', help='Extract and export documents (no AI).',
        description='Extract each PDF as the Scan options step would (or open a CSV or project), then '
                    'export it. Writes <name>.report.json beside the outputs. Exit status: 0 clean, '
                    '2 needs review (cells marked to double-check, open checks), 1 failed.')
    convert.add_argument('inputs', nargs='+', metavar='IN', help='PDF, CSV or .summitfc files.')
    convert.add_argument('--out', required=True, metavar='DIR', help='Folder for the outputs (created if missing).')
    convert.add_argument('--pack', default='auto', help='auto (default), generic, or an extraction pack id.')
    convert.add_argument('--profile', default='none', help='A company profile id, or none (default).')
    convert.add_argument('--recognition', default='auto', choices=['auto', 'whole', 'table', 'florence'],
                         help='Text recognition for scans (default auto).')
    convert.add_argument('--resolution', default='auto', help='Scan resolution: auto (default) or a DPI.')
    convert.add_argument('--reread', action=argparse.BooleanOptionalAction, default=None,
                         help='Re-read uncertain words with Tesseract (default: your Scan options setting).')
    convert.add_argument('--tally-layout', help='For packs with bundle tallies: their layout.')
    convert.add_argument('--export', default='xlsx', metavar='LIST',
                         help='Comma-separated outputs: ' + ', '.join(EXPORTS) + ' (default xlsx).')
    convert.add_argument('--no-highlight', action='store_true',
                         help='Do not shade cells marked to double-check in xlsx and pdf.')
    convert.add_argument('--project', action='store_true', help='Also save a .summitfc project.')
    convert.add_argument('--overwrite', action='store_true', help='Replace outputs that already exist.')
    convert.add_argument('--timeout', type=int, default=3600, metavar='SECONDS',
                         help='Give up on one extraction after this long (default 3600).')
    convert.add_argument('--default-settings', action='store_true',
                         help='Start from Summit\'s default settings instead of a copy of yours.')

    tool = commands.add_parser(
        'tool', help='Call one automation tool and print its JSON result.',
        description='Call one automation tool on a document and print the JSON result. Files are '
                    'read and written only inside --root folders (default: the current folder).')
    tool.add_argument('name', help='Tool name (see: tools).')
    tool.add_argument('--args', default='{}', metavar='JSON',
                      help='The tool\'s arguments as a JSON object, or @FILE to read them from a file.')
    tool.add_argument('--open', '--project', dest='open', metavar='FILE',
                      help='Open this PDF, CSV or .summitfc first.')
    tool.add_argument('--root', action='append', default=[], metavar='DIR',
                      help='A folder files may be read from and written to (repeatable).')
    tool.add_argument('--save', metavar='FILE.summitfc', help='Save the document afterwards if the tool changed it.')
    tool.add_argument('--images', metavar='DIR',
                      help='Write the images a tool renders (view_pages, view_region) into DIR.')
    tool.add_argument('--overwrite', action='store_true', help='Allow replacing existing output files.')
    tool.add_argument('--default-settings', action='store_true',
                      help='Start from Summit\'s default settings instead of a copy of yours.')

    tools = commands.add_parser('tools', help='List the tools and their JSON schemas.')
    tools.add_argument('--core', action='store_true', help='Only the small set for small local models.')

    mcp = commands.add_parser(
        'mcp', help='Serve the tools to an agent app (MCP over stdio).',
        description='Run Summit as an MCP server on stdin/stdout for Claude Code, Claude Desktop, Codex, '
                    'Cursor, VS Code, LM Studio and other MCP clients (see AUTOMATION.md). Files are read '
                    'and written only inside --root folders and the folders the client shares.')
    mcp.add_argument('--root', action='append', default=[], metavar='DIR',
                     help='A folder files may be read from and written to (repeatable).')
    mcp.add_argument('--window', action='store_true',
                     help='Show the Summit window the agent drives, so you can watch and take over. '
                          'Closing it ends the session.')
    mcp.add_argument('--read-only', action='store_true',
                     help='Only look and extract: no edits, no files written.')
    mcp.add_argument('--overwrite', action='store_true',
                     help='Allow replacing existing files without asking.')
    mcp.add_argument('--call-seconds', type=int, default=None, metavar='N',
                     help='Most a tool call waits for an extraction before it returns a job to wait '
                          'for (default 45; keep it under the client\'s tool timeout).')
    mcp.add_argument('--default-settings', action='store_true',
                     help='Start from Summit\'s default settings instead of a copy of yours.')
    _agent_parser(commands)
    return parser


def _agent_parser(commands):
    import llm_providers  # standard library only: cheap to import for --help
    agent = commands.add_parser(
        'agent', help='Let a language model do a task on documents, unattended.',
        description='Open each document (and extract a PDF, as convert does), then let a language model work on '
                    'the task through Summit\'s tools. Writes the model\'s files, the --export outputs, a .summitfc '
                    'with the model\'s changes (marked to double-check) or proposals, and <name>.report.json. '
                    'Exit status: 0 clean, 2 needs review, 1 failed. A cloud provider needs --send-to-cloud.')
    agent.add_argument('inputs', nargs='*', metavar='IN', help='PDF, CSV or .summitfc files.')
    agent.add_argument('--task', help='What to do, in plain words.')
    agent.add_argument('--task-file', metavar='FILE', help='Read the task from a text file.')
    agent.add_argument('--out', metavar='DIR', help='Folder for the outputs (created if missing).')
    agent.add_argument('--provider', default='ollama', choices=list(llm_providers.PRESETS),
                       help='Who runs the model (default ollama, on this machine).')
    agent.add_argument('--model', help='The model, as the provider names it.')
    agent.add_argument('--base-url', metavar='URL', help='The provider\'s address (needed for azure and custom).')
    agent.add_argument('--api-key-env', metavar='NAME',
                       help='Read the API key from this environment variable (default: the provider\'s own, '
                            'e.g. OPENAI_API_KEY, or the system keychain).')
    agent.add_argument('--auth', choices=['auto', 'key', 'sign-in'], default='auto',
                       help='auto (default): the API key when there is one, else a sign-in; or say which.')
    agent.add_argument('--header', action='append', default=[], metavar='"NAME: VALUE"',
                       help='An extra HTTP header for the provider (repeatable).')
    agent.add_argument('--mode', choices=['autopilot', 'propose'], default='autopilot',
                       help='autopilot (default): the model applies its changes, each marked to double-check; '
                            'propose: its changes are stored as proposals for a person to apply in the window.')
    agent.add_argument('--pdf-view', choices=['whole', 'on-request', 'text'], default='whole',
                       help='What the model sees: every page as an image with its text (whole, default), '
                            'pages only when it asks (on-request), or page text only (text).')
    agent.add_argument('--max-steps', type=int, metavar='N', help='Most model replies a document (default 200; '
                       '20 with --mode propose).')
    agent.add_argument('--max-minutes', type=float, metavar='N', help='Most minutes a document (default 30).')
    agent.add_argument('--max-tokens', type=int, metavar='N', help='Token budget a document (default 2000000).')
    agent.add_argument('--max-output-tokens', type=int, default=8192, metavar='N',
                       help='Longest reply the model may write (default 8192).')
    agent.add_argument('--context', type=int, metavar='TOKENS',
                       help='The model\'s context window (default: the provider\'s usual one; Ollama: 32768).')
    agent.add_argument('--tool-calls', choices=llm_providers.TOOL_CALLS, default='auto',
                       help='native tool calls, json-text for models without them, or auto (default: what '
                            '--test found, else native, falling back to json-text).')
    agent.add_argument('--tools', choices=['auto', 'all', 'core'], default='auto',
                       help='Every tool, or the small core set (default: core for json-text, else all).')
    agent.add_argument('--no-extract', dest='extract', action='store_false',
                       help='Leave extraction to the model (default: Summit extracts each PDF first).')
    agent.add_argument('--pack', default='auto', help='For that first extraction: auto (default), generic, or a pack id.')
    agent.add_argument('--profile', default='none', help='A company profile id, or none (default).')
    agent.add_argument('--recognition', default='auto', choices=['auto', 'whole', 'table', 'florence'])
    agent.add_argument('--resolution', default='auto', help='Scan resolution: auto (default) or a DPI.')
    agent.add_argument('--timeout', type=int, default=3600, metavar='SECONDS',
                       help='Give up on that extraction after this long (default 3600).')
    agent.add_argument('--export', default='xlsx', metavar='LIST',
                       help='What Summit exports after the run: ' + ', '.join(EXPORTS) + ' or none (default xlsx).')
    agent.add_argument('--send-to-cloud', action='store_true',
                       help='Agree that a cloud provider receives the pages (images and text), tables and review '
                            'notes of each document. Required for one; local providers send nothing away.')
    agent.add_argument('--overwrite', action='store_true', help='Replace outputs that already exist.')
    agent.add_argument('--default-settings', action='store_true',
                       help='Start from Summit\'s default settings instead of a copy of yours.')
    agent.add_argument('--quiet', action='store_true', help='Print only one line a document.')
    agent.add_argument('--verbose', action='store_true', help='Also print the model\'s words as they arrive.')
    agent.add_argument('--test', action='store_true',
                       help='Test the connection: is it reachable, does the model call tools, does it read images? '
                            'Remembers the answer for the model and prints it.')
    agent.add_argument('--list-models', action='store_true', help='List the provider\'s models.')
    agent.add_argument('--store-key', action='store_true',
                       help='Read an API key from the terminal and keep it in the system keychain (needs the '
                            'keyring package).')
    agent.add_argument('--sign-in', action='store_true',
                       help='Sign in to the provider in your browser instead of using an API key, and keep the '
                            'token for this session (--keychain stays signed in past it).')
    agent.add_argument('--sign-out', action='store_true', help='Forget this provider\'s sign-in.')
    agent.add_argument('--signed-in', action='store_true',
                       help='Say who is signed in to the provider, where the token is kept and when it runs out.')
    agent.add_argument('--keychain', action='store_true',
                       help='With --sign-in: stay signed in on this computer — the system keychain when '
                            'the keyring package is there, else a file only you can read.')
    agent.add_argument('--paste-code', action='store_true',
                       help='With --sign-in: print the address and read the code back, for a machine with no '
                            'browser of its own.')


def _print_json(value):
    print(json.dumps(value, indent=2, ensure_ascii=False))


def _status(report):
    if report['errors']:
        return FAILED
    if report.get('open_checks') or report.get('marked_cells'):
        return NEEDS_REVIEW
    return CLEAN


def _convert_one(session, path, out, kinds, options):
    report = {'input': str(path), 'outputs': [], 'errors': []}

    def step(name, **arguments):
        result = session.call(name, arguments)
        if not result['ok']:
            report['errors'].append(f'{name}: {result["error"]}')
        return result

    if not step('open_document', path=str(path), discard_unsaved=True)['ok']:
        return report
    if path.suffix.casefold() == '.pdf':
        scan = {'pack': options.pack, 'profile': options.profile, 'recognition': options.recognition,
                'resolution': options.resolution, 'timeout_seconds': options.timeout, 'discard_unsaved': True}
        if options.reread is not None:
            scan['reread'] = options.reread
        if options.tally_layout:
            scan['tally_layout'] = options.tally_layout
        if not step('extract', **scan)['ok']:
            return report
    if any(kind.startswith('packing_list_') for kind in kinds) and not (
            (session.window.extraction_bundle or {}).get('profile') or {}).get('sheet'):
        step('make_packing_list')
    for kind in kinds:
        target = out / OUTPUT_NAMES[kind].format(stem=path.stem)
        arguments = {'format': kind, 'path': str(target), 'overwrite': options.overwrite}
        if options.no_highlight:
            arguments['highlight_checks'] = False
        result = step('export', **arguments)
        if result['ok']:
            report['outputs'].append(result['path'])
    if options.project:
        result = step('save_project', path=str(out / f'{path.stem}.summitfc'), overwrite=options.overwrite)
        if result['ok']:
            report['outputs'].append(result['path'])
    status = session.call('summit_status')
    for key in ('pack', 'profile', 'extracted_with', 'summary_text', 'warnings', 'tables', 'open_checks'):
        if key in status:
            report[key] = status[key]
    matches = session.call('list_packs').get('document_matches')
    if matches:
        report['recognition'] = matches
    checks = session.call('list_checks', {'limit': 500})
    if checks['ok']:
        report['marked_cells'] = checks['marked_total']
        report['marked'] = checks['marked']
        report['review'] = checks['review']
        report['totals_not_reconciled'] = [item['message'] for item in checks['review']
                                           if item.get('kind') == 'reconciliation']
    return report


def convert(options):
    from automation_session import HeadlessSession
    try:
        kinds = [EXPORTS[name.strip()] for name in options.export.split(',') if name.strip()]
    except KeyError as error:
        print(f'Unknown export {error.args[0]!r}; use {", ".join(EXPORTS)}.', file=sys.stderr)
        return FAILED
    out = Path(options.out).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    inputs = [Path(name).expanduser().resolve() for name in options.inputs]
    roots = sorted({path.parent for path in inputs} | {out}, key=str)
    worst = CLEAN
    with HeadlessSession(roots=roots, allow_overwrite=options.overwrite,
                         user_settings=not options.default_settings) as session:
        for path in inputs:
            if path.is_file():
                report = _convert_one(session, path, out, kinds, options)
            else:
                report = {'input': str(path), 'outputs': [], 'errors': [f'{path} does not exist.']}
            code = _status(report)
            report['status'] = {CLEAN: 'clean', FAILED: 'failed', NEEDS_REVIEW: 'needs review'}[code]
            try:
                target = session.writable(out / f'{path.stem}.report.json', overwrite=options.overwrite)
                target.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding='utf-8')
            except Exception as error:
                report['errors'].append(f'report: {error}')
                code = FAILED
            worst = FAILED if FAILED in (worst, code) else max(worst, code)
            line = f'{report["status"]}: {path.name}'
            if report['outputs']:
                line += ' -> ' + ', '.join(Path(output).name for output in report['outputs'])
            if code == NEEDS_REVIEW:
                line += (f' ({report.get("marked_cells", 0)} cell(s) marked to double-check, '
                         f'{report.get("open_checks", 0)} open check(s))')
            print(line)
            for error in report['errors']:
                print(f'  {error}', file=sys.stderr)
    return worst


def run_tool(options):
    from automation_session import HeadlessSession
    import automation_tools
    try:
        text = options.args
        if text.startswith('@'):
            text = Path(text[1:]).expanduser().read_text(encoding='utf-8')
        arguments = json.loads(text)
    except (OSError, ValueError) as error:
        print(f'--args must be a JSON object (or @file): {error}', file=sys.stderr)
        return FAILED
    if not isinstance(arguments, dict):
        print('--args must be a JSON object.', file=sys.stderr)
        return FAILED
    roots = options.root or [str(Path.cwd())]
    with HeadlessSession(roots=roots, allow_overwrite=options.overwrite,
                         user_settings=not options.default_settings) as session:
        if options.open:
            opened = session.call('open_document', {'path': str(Path(options.open).expanduser().resolve())})
            if not opened['ok']:
                _print_json(opened)
                return FAILED
        result, pictures = automation_tools.call_with_images(session, options.name, arguments)
        if pictures:
            result['images'] = _save_images(pictures, options)
        if result['ok'] and options.save and result.get('changed', True) and session.window.unsaved_changes:
            saved = session.call('save_project', {'path': str(Path(options.save).expanduser().resolve()),
                                                  'overwrite': options.overwrite})
            result['saved'] = saved.get('path') if saved['ok'] else None
            if not saved['ok']:
                result['save_error'] = saved['error']
        _print_json(result)
        return CLEAN if result['ok'] and not result.get('save_error') else FAILED


def _save_images(pictures, options):
    """Write rendered images into --images DIR (never replacing a file); their descriptions."""
    described = [picture.describe() for picture in pictures]
    if not options.images:
        return described
    folder = Path(options.images).expanduser().resolve()
    folder.mkdir(parents=True, exist_ok=True)
    for number, (picture, entry) in enumerate(zip(pictures, described), 1):
        suffix = '.png' if picture.mime == 'image/png' else '.jpg'
        target, copy = folder / f'{options.name}-{number}{suffix}', 2
        while target.exists():
            target, copy = folder / f'{options.name}-{number} ({copy}){suffix}', copy + 1
        target.write_bytes(picture.data)
        entry['path'] = str(target)
    return described


def run_mcp(options):
    import mcp_server
    output = mcp_server.claim_stdout()  # before anything can print
    from automation_session import HeadlessSession
    with HeadlessSession(roots=options.root, visible=options.window, allow_overwrite=options.overwrite,
                         user_settings=not options.default_settings, read_only=options.read_only,
                         actor={'by': 'mcp'}, prompts='calls' if options.window else 'always') as session:
        server = mcp_server.Server(session, output, window=options.window,
                                   call_seconds=options.call_seconds if options.call_seconds is not None
                                   else mcp_server.CALL_SECONDS)
        import signal
        try:
            signal.signal(signal.SIGTERM, lambda *_: setattr(server, 'closing', True))
        except (ValueError, AttributeError):
            pass
        code = server.serve(sys.stdin.buffer)
        window = session.window
        if options.window and server.input_ended and window is not None and window.isVisible():
            # The agent app went away: the window is the person's until they close it.
            from PyQt6.QtWidgets import QApplication
            QApplication.instance().exec()
        return code


# -- agent ------------------------------------------------------------------------------

def _provider(options):
    import os
    import llm_providers as llm
    headers = {}
    for header in options.header:
        name, colon, value = header.partition(':')
        if not colon or not name.strip():
            raise llm.ProviderError(f'--header takes "NAME: VALUE", not {header!r}.', kind='config')
        headers[name.strip()] = value.strip()
    key = None
    if options.api_key_env:
        key = os.environ.get(options.api_key_env, '').strip()
        if not key:
            raise llm.ProviderError(f'${options.api_key_env} is not set.', kind='auth')
    return llm.make_provider(options.provider, options.model or '', base_url=options.base_url, key=key,
                             headers=headers, context=options.context, tool_calls=options.tool_calls,
                             auth=getattr(options, 'auth', 'auto'))


def _store_key(options):
    import getpass
    import llm_providers as llm
    name = llm.PRESETS[options.provider].name
    try:
        key = (getpass.getpass(f'API key for {name} (not shown): ') if sys.stdin.isatty()
               else sys.stdin.readline())
        where = llm.store_key(options.provider, key, keychain=True)
    except (llm.ProviderError, EOFError, KeyboardInterrupt) as error:
        print(str(error) or 'No key was stored.', file=sys.stderr)
        return FAILED
    print(f'Kept the key for {name} in {where}.')
    return CLEAN


def _sign_in(options):
    """--sign-in / --sign-out / --signed-in: a provider's own sign-in, in the browser."""
    import llm_providers as llm
    preset = llm.PRESETS[options.provider]
    if options.sign_out:
        llm.forget_tokens(options.provider)
        print(f'Signed out of {preset.name}.')
        return CLEAN
    if options.signed_in:
        who = llm.signed_in(options.provider)
        if not who:
            offers = llm.oauth_for(options.provider)
            print(f'Nobody is signed in to {preset.name}.'
                  + (f' {offers.name} with --sign-in.' if offers and offers.works else ''))
            return FAILED
        _print_json(who)
        return CLEAN
    try:
        attempt = llm.start_sign_in(options.provider, keychain=options.keychain,
                                    open_browser=not options.paste_code,
                                    listen=False if options.paste_code else None)
    except llm.ProviderError as error:
        print(error, file=sys.stderr)
        return FAILED
    offers = llm.oauth_for(options.provider)
    print(f'{offers.name}.\n{offers.note}\n')
    print(f'Open this in your browser if it did not open itself:\n  {attempt.url}\n')
    try:
        if attempt.listens:
            print(f'Waiting for {preset.name} to send the code back to {attempt.redirect} …')
            who = attempt.wait()
        else:
            code = input('Paste the code the page shows, then press Enter: ')
            who = attempt.finish(code)
    except (llm.ProviderError, EOFError, KeyboardInterrupt) as error:
        attempt.cancel()
        print(str(error) or 'The sign-in was stopped.', file=sys.stderr)
        return FAILED
    minutes = f", for about {who['expires_in'] // 60} minutes" if who.get('expires_in') else ''
    print(f'Signed in to {preset.name}'
          + (f" as {who['account']}" if who.get('account') else '')
          + f". The token is kept in {who['where']}{minutes}"
          + ('; it refreshes itself.' if who.get('refreshes') else '.'))
    return CLEAN


def _agent_printer(options):
    """One line a tool call on stderr (and the model's words with --verbose)."""
    if options.quiet:
        return None

    def show(entry):
        kind = entry['type']
        if kind == 'text' and options.verbose:
            sys.stderr.write(entry['text'])
            sys.stderr.flush()
        elif kind == 'assistant' and options.verbose and entry.get('text'):
            sys.stderr.write('\n')
        elif kind == 'tool':
            state = 'proposed' if entry.get('proposed') else 'ok' if entry['ok'] else 'failed'
            print(f'  [{entry["step"]}] {entry["name"]}: {state}: {entry["summary"][:200]}', file=sys.stderr)
        elif kind in ('fallback', 'compacted') and options.verbose:
            print(f'  note: {entry.get("detail") or "older tool results were shortened to fit"}', file=sys.stderr)
        elif kind == 'stop' and entry['status'] != 'done':
            print(f'  stopped: {entry["reason"]}', file=sys.stderr)
    return show


def _agent_status(report):
    run = report.get('run') or {}
    if not run or run.get('status') == 'failed' or report['errors']:
        return FAILED
    needs = report.get('needs_person') or {}
    if (run.get('status') == 'stopped' or needs.get('marked_cells') or needs.get('open_checks')
            or needs.get('pending_proposals')):
        return NEEDS_REVIEW
    return CLEAN


def _output(session, out, name, overwrite):
    """``out/name``, or a free name beside it when that is taken (unless overwriting)."""
    return out / name if overwrite else session.free_name(out, name)


def _agent_one(session, provider, path, out, kinds, options, task):
    """Open, extract, let the model work, export and save one document: (report, provider)."""
    import llm_agent
    report = {'input': str(path), 'task': task, 'provider': provider.describe(), 'mode': options.mode,
              'pdf_view': options.pdf_view, 'outputs': [], 'errors': []}

    def step(name, **arguments):
        result = session.call(name, arguments)
        if not result['ok']:
            report['errors'].append(f'{name}: {result["error"]}')
        return result

    if not step('open_document', path=str(path), discard_unsaved=True)['ok']:
        return report, provider
    if path.suffix.casefold() == '.pdf' and options.extract:
        scan = {'pack': options.pack, 'profile': options.profile, 'recognition': options.recognition,
                'resolution': options.resolution, 'timeout_seconds': options.timeout, 'discard_unsaved': True}
        extracted = session.call('extract', scan)
        if not extracted['ok']:  # the model may still read the staged pages and try other options
            report['extract_error'] = extracted['error']
            task = f'{task}\n\n(Summit\'s first extraction of this PDF failed: {extracted["error"]})'
    limits = llm_agent.default_limits(options.mode)
    if options.max_steps:
        limits.steps = options.max_steps
    if options.max_minutes:
        limits.seconds = options.max_minutes * 60
    if options.max_tokens:
        limits.tokens = options.max_tokens
    agent = llm_agent.Agent(
        session, provider, mode=options.mode, pdf_view=options.pdf_view, limits=limits, output_folder=out,
        approve=lambda kind, _question: kind == 'overwrite' and options.overwrite,
        on_event=_agent_printer(options), tools=options.tools, tool_calls=options.tool_calls,
        max_output_tokens=options.max_output_tokens)
    try:
        result = agent.run(task)
    except KeyboardInterrupt:
        agent.stop()
        raise
    report['run'] = result.as_dict()
    report['outputs'].extend(result.files)
    window = session.window
    if kinds and (window.extraction_bundle is not None or window.rows):
        if any(kind.startswith('packing_list_') for kind in kinds) and not (
                (window.extraction_bundle or {}).get('profile') or {}).get('sheet'):
            step('make_packing_list')
        for kind in kinds:
            target = _output(session, out, OUTPUT_NAMES[kind].format(stem=path.stem), options.overwrite)
            exported = step('export', format=kind, path=str(target), overwrite=options.overwrite)
            if exported['ok']:
                report['outputs'].append(exported['path'])
    if window.extraction_bundle is not None or window.rows:
        target = _output(session, out, f'{path.stem}.summitfc', options.overwrite)
        saved = step('save_project', path=str(target), overwrite=options.overwrite)
        if saved['ok']:
            report['outputs'].append(saved['path'])
    report['needs_person'] = llm_agent.needs_person(session)
    report['transcript'] = agent.transcript
    return report, agent.provider


def run_agent(options):
    import llm_providers as llm
    if options.store_key:
        return _store_key(options)
    if options.sign_in or options.sign_out or options.signed_in:
        return _sign_in(options)
    try:
        provider = _provider(options)
    except llm.ProviderError as error:
        print(error, file=sys.stderr)
        return FAILED
    if options.list_models:
        try:
            _print_json(provider.list_models())
            new = provider.new_models()
        except llm.ProviderError as error:
            print(error, file=sys.stderr)
            return FAILED
        if new:
            print(f'New since this Summit was released, so they may not integrate fully: {", ".join(new)}.',
                  file=sys.stderr)
        return CLEAN
    if options.test:
        report = llm.test_connection(provider)
        _print_json(report)
        return CLEAN if report.get('reachable') and not report.get('error') else FAILED
    task = options.task
    if options.task_file:
        try:
            task = Path(options.task_file).expanduser().read_text(encoding='utf-8')
        except OSError as error:
            print(f'--task-file: {error}', file=sys.stderr)
            return FAILED
    problems = [message for missing, message in (
        (not (task or '').strip(), 'Say what to do with --task (or --task-file).'),
        (not options.inputs, 'Name at least one document.'),
        (not options.out, 'Give a folder for the outputs with --out.'),
        (not provider.model, f'Choose a model with --model (agent --provider {options.provider} --list-models).'))
        if missing]
    if problems:
        print('\n'.join(problems), file=sys.stderr)
        return FAILED
    try:
        kinds = [EXPORTS[name.strip()] for name in options.export.split(',')
                 if name.strip() and name.strip() != 'none']
    except KeyError as error:
        print(f'Unknown export {error.args[0]!r}; use {", ".join(EXPORTS)} or none.', file=sys.stderr)
        return FAILED
    where = provider.where
    if where == 'cloud' and not options.send_to_cloud:
        print(f'{provider.label} runs in the cloud ({provider.base_url}). For each document Summit would send '
              'it:\n' + '\n'.join(f'  - {item}' for item in llm.CLOUD_SENDS)
              + '\nAdd --send-to-cloud to agree, or use a provider on this machine (ollama, lmstudio, llamacpp, '
                'vllm, localai, jan).', file=sys.stderr)
        return FAILED
    if where == 'network' and not options.quiet:
        print(f'Note: {provider.base_url} is on your network, not this machine: each document\'s pages and tables '
              'go there.', file=sys.stderr)
    from automation_session import HeadlessSession
    out = Path(options.out).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    inputs = [Path(name).expanduser().resolve() for name in options.inputs]
    roots = [out] + sorted({path.parent for path in inputs} - {out}, key=str)
    worst = CLEAN
    with HeadlessSession(roots=roots, allow_overwrite=options.overwrite,
                         user_settings=not options.default_settings) as session:
        for path in inputs:
            if path.is_file():
                report, provider = _agent_one(session, provider, path, out, kinds, options, task)
            else:
                report = {'input': str(path), 'outputs': [], 'errors': [f'{path} does not exist.']}
            code = _agent_status(report)
            report['status'] = {CLEAN: 'clean', FAILED: 'failed', NEEDS_REVIEW: 'needs review'}[code]
            try:
                target = _output(session, out, f'{path.stem}.report.json', options.overwrite)
                target = session.writable(target, overwrite=options.overwrite)
                target.write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str), encoding='utf-8')
            except Exception as error:
                report['errors'].append(f'report: {error}')
                code = FAILED
            worst = FAILED if FAILED in (worst, code) else max(worst, code)
            run, needs = report.get('run') or {}, report.get('needs_person') or {}
            line = f'{report["status"]}: {path.name}'
            if report['outputs']:
                line += ' -> ' + ', '.join(Path(output).name for output in report['outputs'])
            if run:
                line += (f' ({len(run["changes"])} change(s), {needs.get("pending_proposals", 0)} proposal(s) '
                         f'pending, {needs.get("marked_cells", 0)} cell(s) marked to double-check, '
                         f'{run["tokens"]["input"] + run["tokens"]["output"]} tokens)')
                if run['status'] != 'done':
                    line += f'; {run["status"]}: {run["reason"]}'
            print(line)
            for error in report['errors']:
                print(f'  {error}', file=sys.stderr)
    return worst


def main(argv=None):
    if hasattr(sys.stdout, 'reconfigure'):
        try:  # a Windows console may not be UTF-8; never fail on a ✓
            sys.stdout.reconfigure(errors='replace')
            sys.stderr.reconfigure(errors='replace')
        except (OSError, ValueError):
            pass
    options = _parser().parse_args(argv)
    if options.command == 'tools':
        import automation_tools
        _print_json(automation_tools.definitions(core_only=options.core))
        return CLEAN
    if options.command == 'convert':
        return convert(options)
    if options.command == 'mcp':
        return run_mcp(options)
    if options.command == 'agent':
        return run_agent(options)
    return run_tool(options)


if __name__ == '__main__':
    raise SystemExit(main())
