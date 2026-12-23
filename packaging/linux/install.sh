#!/bin/sh
# Per-user Linux installer. No root, no system Python changes, no content packs.
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
DATA=${XDG_DATA_HOME:-"$HOME/.local/share"}
BIN=${HOME}/.local/bin
TARGET="$DATA/summit-form-converter/application"
DESKTOP="$DATA/applications/summit-form-converter.desktop"
ICON="$DATA/icons/hicolor/256x256/apps/summit-form-converter.png"
MARKER=.summit-portable-install
[ "${1:-}" != --help ] || { echo "Install Summit for the current user (no sudo). Programs go in $TARGET; settings, projects and content packs are not changed."; exit 0; }
[ -f "$ROOT/app/SummitFormConverter" ] || { echo 'Missing app/SummitFormConverter. Extract the entire download before running install.sh.' >&2; exit 1; }
[ ! -L "$TARGET" ] || { echo "Refusing symlink destination: $TARGET" >&2; exit 1; }
if [ -e "$TARGET" ] && { [ ! -f "$TARGET/$MARKER" ] || [ ! -f "$TARGET/.summit-portable-files" ]; }; then
    echo "Refusing to replace an unrecognised directory: $TARGET" >&2; exit 1
fi
if [ -e "$BIN/summit-form-converter" ] || [ -L "$BIN/summit-form-converter" ]; then
    [ -L "$BIN/summit-form-converter" ] && [ "$(readlink "$BIN/summit-form-converter")" = "$TARGET/SummitFormConverter" ] || {
        echo "Another Summit installation owns $BIN/summit-form-converter; uninstall it first." >&2; exit 1;
    }
fi
mkdir -p "$(dirname "$TARGET")" "$BIN" "$(dirname "$DESKTOP")" "$(dirname "$ICON")"
STAGE="$TARGET.new.$$"
BACKUP="$TARGET.old.$$"
[ ! -e "$STAGE" ] && [ ! -e "$BACKUP" ] || { echo 'Staging directory collision; retry.' >&2; exit 1; }
cleanup() {
    if [ -d "$BACKUP" ] && [ ! -e "$TARGET" ]; then mv "$BACKUP" "$TARGET"; fi
    rm -rf -- "$STAGE"
}
trap cleanup EXIT HUP INT TERM
mkdir "$STAGE"
cp -R "$ROOT/app/." "$STAGE/"
cp "$ROOT/uninstall.sh" "$STAGE/uninstall.sh"
printf '%s\n' 'Summit portable application files only; do not store projects here.' > "$STAGE/$MARKER"
chmod +x "$STAGE/SummitFormConverter" "$STAGE/uninstall.sh"
(cd "$STAGE" && find . \( -type f -o -type l \) ! -name .summit-portable-files -print) > "$STAGE/.summit-portable-files"
# Preserve anything the user added to the program directory. Such files are not
# added to our ownership list and will also survive an uninstall.
if [ -d "$TARGET" ]; then
    (cd "$TARGET" && find . \( -type f -o -type l \) -print) | while IFS= read -r file; do
        case "$file" in ./.summit-portable-files|./.summit-portable-install) continue ;; esac
        if ! grep -Fx -- "$file" "$TARGET/.summit-portable-files" >/dev/null && [ ! -e "$STAGE/$file" ]; then
            mkdir -p "$(dirname "$STAGE/$file")"
            cp -P "$TARGET/$file" "$STAGE/$file"
        fi
    done
    mv "$TARGET" "$BACKUP"
fi
if ! mv "$STAGE" "$TARGET"; then
    [ ! -d "$BACKUP" ] || mv "$BACKUP" "$TARGET"
    exit 1
fi
ln -sfn "$TARGET/SummitFormConverter" "$BIN/summit-form-converter"
cp "$ROOT/summit-form-converter.png" "$ICON"
# Quote executable paths for Desktop Entry syntax (spaces/quotes/backslashes).
ESCAPED=$(printf '%s' "$TARGET/SummitFormConverter" | sed 's/\\/\\\\/g;s/"/\\"/g;s/`/\\`/g;s/\$/\\$/g;s/%/%%/g')
cat > "$DESKTOP" <<EOF
[Desktop Entry]
Type=Application
Name=Summit Form Converter
Comment=Convert PDF tables, scans and CSVs into editable data
Exec="$ESCAPED" %f
Icon=summit-form-converter
Terminal=false
Categories=Office;Spreadsheet;
MimeType=application/pdf;text/csv;
EOF
[ ! -d "$BACKUP" ] || rm -rf -- "$BACKUP"
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$(dirname "$DESKTOP")" || true
printf 'Installed Summit. Launch it from your application menu or run:\n  "%s"\n' "$BIN/summit-form-converter"
printf 'Uninstall:\n  "%s/uninstall.sh"\n' "$TARGET"
