#!/bin/sh
# Wrap a previously tested PyInstaller Linux onedir bundle in a user installer.
#   sh packaging/linux/build-portable.sh /path/to/dist/SummitFormConverter [output-dir]
# Does not freeze the app itself or install system dependencies. An existing
# archive of the same name is kept unless SUMMIT_PORTABLE_OVERWRITE=1.
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
APP=$(CDPATH= cd -- "${1:?Path to the PyInstaller SummitFormConverter directory}" && pwd)
OUT=${2:-$ROOT/dist}
VERSION=$(cd "$ROOT/src" && python3 -c 'import appinfo; print(appinfo.__version__)')
ARCH=$(uname -m)
GLIBC=$(getconf GNU_LIBC_VERSION | awk '{print $2}')
NAME="SummitFormConverter-$VERSION-linux-$ARCH-glibc$GLIBC"
mkdir -p "$OUT"
OUT=$(CDPATH= cd -- "$OUT" && pwd)
ARCHIVE="$OUT/$NAME.tar.xz"
[ ! -e "$ARCHIVE" ] || [ "${SUMMIT_PORTABLE_OVERWRITE:-0}" = 1 ] || {
  echo "Refusing to overwrite $ARCHIVE (set SUMMIT_PORTABLE_OVERWRITE=1 to replace it)" >&2; exit 1; }
[ -x "$APP/SummitFormConverter" ] || { echo 'Missing frozen executable.' >&2; exit 1; }
[ -f "$APP/_internal/LICENSE" ] || { echo 'Frozen bundle is missing its licence.' >&2; exit 1; }
STAGE=$(mktemp -d "${SUMMIT_PORTABLE_TMPDIR:-$OUT}/.portable-build.XXXXXX")
trap 'rm -rf -- "$STAGE"' EXIT HUP INT TERM
mkdir -p "$STAGE/$NAME/app"
cp -R "$APP/." "$STAGE/$NAME/app/"
cp "$ROOT/packaging/linux/install.sh" "$ROOT/packaging/linux/uninstall.sh" "$STAGE/$NAME/"
cp "$ROOT/packaging/summit-form-converter.png" "$ROOT/LICENSE" "$ROOT/NOTICE" "$ROOT/TRADEMARKS.md" "$STAGE/$NAME/"
printf '%s\n' 'Summit Form Converter for Linux' '' 'Arch users: prefer the summit-form-converter AUR package.' \
 'Other distributions: extract this archive, then run: sh install.sh' \
 'No root required. Projects/settings/packs are not changed by install or uninstall.' \
 "Requires $ARCH Linux with glibc $GLIBC or later and a desktop with Qt platform libraries." \
 'Tesseract (including English data) and Ghostscript remain optional system installs.' \
 'GPL-3.0-or-later. Official content packs are separate and not bundled.' \
 'Corresponding source: use the matching source tarball supplied with this download.' > "$STAGE/$NAME/INSTALL.txt"
chmod +x "$STAGE/$NAME/install.sh" "$STAGE/$NAME/uninstall.sh"
# Compress inside the staging directory and move the result into place, so an
# interrupted build never leaves a partial archive that later builds refuse.
tar -C "$STAGE" -cJf "$STAGE/$NAME.tar.xz" "$NAME"
mv -f "$STAGE/$NAME.tar.xz" "$ARCHIVE"
sha256sum "$ARCHIVE"
