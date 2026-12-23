"""Smoke-test a frozen Summit build (run with any Python; drives the .exe).

1. The extraction worker runs inside the frozen exe and extracts a real table
   from a generated PDF (proves the worker flag, pdfplumber and pdfminer data).
2. The command line (summit-cli.exe on Windows, the same binary on Linux) lists
   its tools, converts a CSV without a window, and serves MCP on stdio.
3. The GUI starts offscreen, stays alive for a few seconds, then is stopped.
Exits non-zero on failure.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

exe = Path(sys.argv[1]).resolve()
assert exe.is_file(), exe
env = dict(os.environ, QT_QPA_PLATFORM='offscreen')
for key in ('PYTHONPATH', 'PYTHONHOME', 'VIRTUAL_ENV'):
    env.pop(key, None)
if os.name == 'nt':
    windows = os.environ.get('SystemRoot', r'C:\Windows')
    env['PATH'] = str(Path(windows) / 'System32') + os.pathsep + windows

selftest = subprocess.run([str(exe), '--summit-selftest'], env=env, capture_output=True, text=True, timeout=120)
print(selftest.stdout)
if selftest.returncode != 0:
    print(selftest.stderr[-2000:], file=sys.stderr)
    sys.exit('FAIL: in-bundle self-test')
print('ok   in-bundle self-test')

with tempfile.TemporaryDirectory() as tmp:
    pdf = Path(tmp) / 'table.pdf'
    try:
        import fitz
        doc = fitz.open()
        page = doc.new_page()
        rows = [('Item', 'Qty', 'Price'), ('Boards', '12', '4.50'), ('Nails', '5', '0.20'), ('Glue', '2', '3.10')]
        for r, row in enumerate(rows):
            for c, value in enumerate(row):
                page.insert_text((72 + c * 120, 100 + r * 22), value, fontsize=11)
        doc.save(pdf)
    except ImportError:
        sys.exit('frozen_smoke needs PyMuPDF in the driving Python to build a test PDF')

    reply = Path(tmp) / 'worker-result.json'
    result = subprocess.run([str(exe), '--summit-extract-worker', str(pdf), 'csv', 'generic',
                             '--summit-worker-result', str(reply)],
                            env=env, capture_output=True, text=True, timeout=180)
    print('worker exit', result.returncode)
    print(result.stdout[-1500:])
    print(result.stderr[-1500:], file=sys.stderr)
    payload = json.loads(reply.read_text()) if reply.is_file() else {}
    if result.returncode != 0 or not isinstance(payload.get('output'), str):
        sys.exit(f'FAIL: frozen extraction worker: {payload}')
    output = Path(payload['output'])
    text = output.read_text(encoding='utf-8-sig')
    if 'Boards' not in text or 'Nails' not in text:
        sys.exit(f'FAIL: extracted table missing rows:\n{text}')
    print('ok   frozen extraction worker produced the table')

    if os.environ.get('SUMMIT_SMOKE_OCR') == '1':
        # Rasterize the generated table, so the second test has no text layer.
        pixmap = doc[0].get_pixmap(matrix=fitz.Matrix(3, 3))
        scan = fitz.open()
        page = scan.new_page(width=doc[0].rect.width, height=doc[0].rect.height)
        page.insert_image(page.rect, pixmap=pixmap)
        scanned = Path(tmp) / 'scanned-table.pdf'
        scan.save(scanned)
        scan.close()
        reply = Path(tmp) / 'ocr-result.json'
        result = subprocess.run([str(exe), '--summit-extract-worker', str(scanned), 'csv', 'generic', '-', 'table', '300',
                                 '--summit-worker-result', str(reply)], env=env,
                                capture_output=True, text=True, timeout=300)
        payload = json.loads(reply.read_text()) if reply.is_file() else {}
        if result.returncode or not isinstance(payload.get('output'), str):
            sys.exit(f'FAIL: frozen scanned-table OCR: {payload}, {result.stderr[-1000:]}')
        text = Path(payload['output']).read_text(encoding='utf-8-sig')
        if 'Boards' not in text or 'Nails' not in text:
            sys.exit(f'FAIL: scanned-table OCR lost expected rows:\n{text}')
        print('ok   frozen scanned-table OCR (real Tesseract)')
    doc.close()

    # The console twin shares _internal; a window program cannot print on Windows.
    cli = exe.with_name('summit-cli.exe') if os.name == 'nt' else exe
    if not cli.is_file():
        sys.exit(f'FAIL: no command-line executable at {cli}')
    listed = subprocess.run([str(cli), 'tools', '--core'], env=env, capture_output=True, text=True,
                            timeout=120)
    try:
        tools = [tool['name'] for tool in json.loads(listed.stdout)]
    except ValueError:
        tools = []
    if listed.returncode or 'extract' not in tools:
        sys.exit(f'FAIL: {cli.name} tools: {listed.stdout[-500:]} {listed.stderr[-1000:]}')
    table = Path(tmp) / 'table.csv'
    table.write_text('Item,Qty\nBoards,12\nNails,5\n', encoding='utf-8')
    out = Path(tmp) / 'converted'
    converted = subprocess.run([str(cli), 'convert', str(table), '--out', str(out), '--export', 'xlsx,json',
                                '--default-settings'], env=env, capture_output=True, text=True, timeout=180)
    if converted.returncode or not (out / 'table.xlsx').is_file() or not (out / 'table.report.json').is_file():
        sys.exit(f'FAIL: {cli.name} convert: {converted.stdout[-500:]} {converted.stderr[-1500:]}')
    print(f'ok   {cli.name} lists its tools and converts a CSV without a window')

    # MCP over stdio, as an agent app starts it: handshake, the tool list, a page image.
    messages = [
        {'jsonrpc': '2.0', 'id': 0, 'method': 'server/discover', 'params': {}},
        {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize',
         'params': {'protocolVersion': '2025-11-25', 'capabilities': {}, 'clientInfo': {'name': 'smoke'}}},
        {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
        {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'},
        {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call',
         'params': {'name': 'open_document', 'arguments': {'path': pdf.name}}},
        {'jsonrpc': '2.0', 'id': 4, 'method': 'tools/call', 'params': {'name': 'view_pages', 'arguments': {}}},
    ]
    served = subprocess.run([str(cli), 'mcp', '--root', tmp, '--default-settings'], env=env,
                            input=''.join(json.dumps(m) + '\n' for m in messages), capture_output=True,
                            text=True, timeout=180, encoding='utf-8')
    try:
        replies = {reply.get('id'): reply for reply in map(json.loads, served.stdout.splitlines())}
    except ValueError:
        sys.exit(f'FAIL: {cli.name} mcp wrote something that is not a protocol message: {served.stdout[:500]}')
    pages = replies.get(4, {}).get('result', {})
    if (served.returncode or replies.get(0, {}).get('error', {}).get('code') != -32601
            or 'view_pages' not in [tool['name'] for tool in replies.get(2, {}).get('result', {}).get('tools', [])]
            or pages.get('isError') or 'image' not in [block['type'] for block in pages.get('content', [])]):
        sys.exit(f'FAIL: {cli.name} mcp: {served.stdout[-800:]} {served.stderr[-1500:]}')
    print(f'ok   {cli.name} mcp serves its tools and page images')

process = subprocess.Popen([str(exe)], env=env)
time.sleep(12)
if process.poll() is not None:
    sys.exit(f'FAIL: GUI exited early with code {process.returncode}')
process.terminate()
try:
    process.wait(15)
except subprocess.TimeoutExpired:
    process.kill()
print('ok   frozen GUI started and stayed running')
