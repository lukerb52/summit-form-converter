"""Write packaging/windows/version_info.txt numbers from appinfo.__version__."""
import re
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root / 'src'))
import appinfo  # noqa: E402

parts = [int(p) for p in re.findall(r'\d+', appinfo.__version__)[:3]]
parts += [0] * (4 - len(parts))
tuple_text = '(' + ', '.join(map(str, parts)) + ')'
path = root / 'packaging' / 'windows' / 'version_info.txt'
# Bytes in and out: text mode would rewrite the checkout's line endings in the
# platform's (CRLF under Windows Python, Wine included) and dirty the work tree.
original = path.read_bytes().decode('utf-8')
text = re.sub(r'filevers=\([^)]*\)', f'filevers={tuple_text}', original)
text = re.sub(r'prodvers=\([^)]*\)', f'prodvers={tuple_text}', text)
text = re.sub(r"(StringStruct\('(?:File|Product)Version', ')[^']*(')", rf"\g<1>{appinfo.__version__}\g<2>", text)
if text != original:
    path.write_bytes(text.encode('utf-8'))
print(f'version_info.txt -> {appinfo.__version__} {tuple_text}')
