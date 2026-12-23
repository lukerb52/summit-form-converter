"""Prepare an AUR upload directory from a release archive and its REAL public URL.

  python packaging/prepare_aur.py --archive dist/summit-form-converter-1.0.0.tar.gz \
      --source-url https://YOUR-HOST/releases/v1.0.0/summit-form-converter-1.0.0.tar.gz \
      --homepage https://YOUR-HOST/summit --output dist/aur

Does not publish, upload, install packages, or modify the template. The output
must be new; makepkg --printsrcinfo generates .SRCINFO on your Arch machine.
"""
import argparse
import hashlib
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
from urllib.parse import urlsplit


def public_url(value):
    parsed = urlsplit(value)
    host = (parsed.hostname or '').lower()
    if (parsed.scheme != 'https' or not host or parsed.username or parsed.password or parsed.fragment
            or host == 'localhost' or host.endswith(('.invalid', '.local'))):
        raise argparse.ArgumentTypeError('Use an HTTPS public URL without credentials, fragments or placeholders.')
    return value


def prepare(archive, source_url, homepage, output, makepkg='makepkg'):
    archive, output = Path(archive), Path(output)
    match = re.fullmatch(r'summit-form-converter-(\d+\.\d+\.\d+)\.tar\.gz', archive.name)
    if not match:
        raise ValueError('Expected summit-form-converter-X.Y.Z.tar.gz')
    version = match.group(1)
    with tarfile.open(archive) as source:
        top = {member.name.split('/', 1)[0] for member in source.getmembers()}
    if top != {f'summit-form-converter-{version}'}:
        raise ValueError('Archive directory/version does not match the filename')
    if output.exists():
        raise ValueError(f'Refusing to overwrite {output}')
    text = (Path(__file__).parent / 'aur' / 'PKGBUILD').read_text()
    text = re.sub(r'^pkgver=.*$', f'pkgver={version}', text, flags=re.M)
    # URL values are safely quoted as literal Bash strings, not interpolated code.
    quote = lambda value: "'" + value.replace("'", "'\\''") + "'"
    text = re.sub(r'^url=.*$', 'url=' + quote(public_url(homepage)), text, flags=re.M)
    text = re.sub(r'^source=.*$', 'source=(' + quote(f'summit-form-converter-{version}.tar.gz::{public_url(source_url)}') + ')', text, flags=re.M)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    text = re.sub(r'^sha256sums=.*$', "sha256sums=('" + digest + "')", text, flags=re.M)
    output.mkdir(parents=True)
    (output / 'PKGBUILD').write_text(text)
    try:
        result = subprocess.run([makepkg, '--printsrcinfo'], cwd=output, capture_output=True, text=True, timeout=30)
        if result.returncode:
            raise RuntimeError(result.stderr.strip())
        (output / '.SRCINFO').write_text(result.stdout)
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(f'PKGBUILD prepared. Generate .SRCINFO on Arch: cd {output} && makepkg --printsrcinfo > .SRCINFO\n({exc})')
    print(f'Prepared {output}: version {version}, SHA256 {digest}. No publication performed.')
    return digest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', required=True, type=Path)
    parser.add_argument('--source-url', required=True, type=public_url)
    parser.add_argument('--homepage', required=True, type=public_url)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args(argv)
    prepare(args.archive, args.source_url, args.homepage, args.output)


if __name__ == '__main__':
    main()
