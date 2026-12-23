#!/bin/sh
# Remove only files installed by the portable installer; keep all user data.
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
DATA=${XDG_DATA_HOME:-"$HOME/.local/share"}
EXPECTED="$DATA/summit-form-converter/application"
[ "$ROOT" = "$EXPECTED" ] && [ -f "$ROOT/.summit-portable-install" ] && [ ! -L "$EXPECTED" ] || {
    echo 'Refusing to uninstall: this is not the managed portable application directory.' >&2; exit 1;
}
if [ "${1:-}" != --yes ]; then
    printf 'Remove the Summit application? Projects, settings and packs will be kept. [y/N] '
    read -r reply
    case "$reply" in y|Y|yes|YES) ;; *) echo 'Cancelled.'; exit 0 ;; esac
fi
LINK="$HOME/.local/bin/summit-form-converter"
if [ -L "$LINK" ] && [ "$(readlink "$LINK")" = "$ROOT/SummitFormConverter" ]; then rm -- "$LINK"; fi
DESKTOP="$DATA/applications/summit-form-converter.desktop"
if [ -f "$DESKTOP" ] && grep -F 'summit-form-converter/application/SummitFormConverter' "$DESKTOP" >/dev/null; then
    rm -- "$DESKTOP"
fi
rm -f -- "$DATA/icons/hicolor/256x256/apps/summit-form-converter.png"
[ -f "$ROOT/.summit-portable-files" ] || { echo 'Missing installation file list; refusing deletion.' >&2; exit 1; }
while IFS= read -r file; do
    case "$file" in ./*) ;; *) echo "Skipping unsafe entry: $file" >&2; continue ;; esac
    case "$file" in *'/../'*|*'/./'*|*'/..') echo "Skipping unsafe entry: $file" >&2; continue ;; esac
    parent=${file%/*}
    safe=yes
    while [ "$parent" != . ] && [ "$parent" != "$file" ]; do
        if [ -L "$ROOT/$parent" ]; then safe=no; break; fi
        next=${parent%/*}
        [ "$next" != "$parent" ] || break
        parent=$next
    done
    if [ "$safe" = yes ]; then rm -f -- "$ROOT/$file"; fi
done < "$ROOT/.summit-portable-files"
rm -f -- "$ROOT/.summit-portable-files" "$ROOT/.summit-portable-install"
find "$ROOT" -depth -type d -empty -exec rmdir -- {} \;
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$DATA/applications" || true
printf '%s\n' 'Summit application removed. Your projects, settings, content packs and unknown files were kept.'
