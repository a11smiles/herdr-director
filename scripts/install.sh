#!/bin/sh
# Installs Director from this repository into Herdr: mods/director/ and director/ go to $HERDR_APP_HOME
# (default ~/.config/herdr-app), copying only files that differ. It checks the mod first and installs nothing if
# the check fails.
#
# lib/store.js is always saved last, even when it didn't change. Herdr reloads a mod when its files are saved, but
# a reload that doesn't include store.js keeps the previous copy of Director in memory (its data stays held), and
# mods share one 256 MiB engine: a few such installs and the GitHub sync runs out of memory. Saving store.js makes
# Herdr start the mod's engine afresh, so an install never leaves an old copy behind.
#
#   scripts/install.sh [--no-check]
set -eu
repo=$(cd "$(dirname "$0")/.." && pwd)
home=${HERDR_APP_HOME:-$HOME/.config/herdr-app}
check=yes
[ "${1:-}" = "--no-check" ] && check=no
if [ $check = yes ]; then
  herdr-app check "$repo/mods/director" >/dev/null 2>&1 || { echo "herdr-app check failed: nothing installed" >&2; herdr-app check "$repo/mods/director" >&2 || true; exit 1; }
fi
copied=0
for part in mods/director director; do
  (cd "$repo/$part" && find . -type f ! -path '*/__pycache__/*' ! -name '.DS_Store') | while IFS= read -r f; do
    f=${f#./}
    src="$repo/$part/$f"; dst="$home/$part/$f"
    [ "$part/$f" = "mods/director/lib/store.js" ] && continue # saved last, below
    if ! cmp -s "$src" "$dst" 2>/dev/null; then
      mkdir -p "$(dirname "$dst")"
      cp -p "$src" "$dst.install-tmp" && mv "$dst.install-tmp" "$dst"
      echo "installed $part/$f"
    fi
  done
done
dst="$home/mods/director/lib/store.js"
mkdir -p "$(dirname "$dst")"
cp "$repo/mods/director/lib/store.js" "$dst.install-tmp" && mv "$dst.install-tmp" "$dst"
echo "saved mods/director/lib/store.js last (a fresh engine for the mod)"
