#!/bin/sh
# Installs Director from this repository into Herdr: mods/director/ and director/ go to $HERDR_APP_HOME
# (default ~/.config/herdr-app), copying only files that differ. It checks the mod and verifies the signed process
# bundle first, and installs nothing if either fails.
#
# lib/store.js is always saved last, even when it didn't change. Herdr reloads a mod when its files are saved, but
# a reload that doesn't include store.js keeps the previous copy of Director in memory (its data stays held), and
# mods share one 256 MiB engine: a few such installs and the GitHub sync runs out of memory. Saving store.js makes
# Herdr start the mod's engine afresh, so an install never leaves an old copy behind.
#
# Files a release no longer ships are removed from the installed copy, so an upgrade leaves nothing stale behind: all of
# mods/director, and the folders director/ ships (such as director/bin). Nothing else is touched: not director/'s own
# top-level files (config.json and the like), not director/cache, not the signed bundle (replaced whole, below).
#
# The signed process bundle (director/.process, director/process-release.sig and
# director/process-release.allowed-signers) is installed as one unit, never file by file: a copy that mixed old
# and new files, or kept a file the new release dropped, would no longer match its manifest and signature.
# It is staged beside the installed one, verified there, and swapped in first; a failure restores the previous bundle
# and installs nothing else.
#
#   scripts/install.sh [--no-check]
set -eu
repo=$(cd "$(dirname "$0")/.." && pwd)
home=${HERDR_APP_HOME:-$HOME/.config/herdr-app}
check=yes
[ "${1:-}" = "--no-check" ] && check=no
verify="$repo/scripts/verify-process-bundle.py"
if [ $check = yes ]; then
  herdr-app check "$repo/mods/director" >/dev/null 2>&1 || { echo "herdr-app check failed: nothing installed" >&2; herdr-app check "$repo/mods/director" >&2 || true; exit 1; }
fi
python3 -I "$verify" "$repo/director" || { echo "process bundle failed verification: nothing installed" >&2; exit 1; }

is_bundle() { # is_bundle <path relative to director/>
  case "/$1" in /.process/*|/process-release.sig|/process-release.allowed-signers) return 0;; esac
  return 1
}
copy_file() { # copy_file <src> <dst>
  mkdir -p "$(dirname "$2")"
  cp -p "$1" "$2.install-tmp" && mv "$2.install-tmp" "$2"
}

prune_tree() { # prune_tree <release dir> <installed dir> <label>: delete installed files the release does not ship
  [ -d "$2" ] || return 0
  (cd "$2" && find . -type f ! -path '*/__pycache__/*' ! -name '.DS_Store') | while IFS= read -r f; do
    f=${f#./}
    if [ ! -e "$1/$f" ]; then
      rm -f "$2/$f"
      echo "removed $3/$f (no longer shipped)"
    fi
  done
  find "$2" -mindepth 1 -type d -empty -delete 2>/dev/null || true
}

# The signed bundle: stage, verify, swap.
d="$home/director"
mkdir -p "$d"
bundle_current() { # the installed bundle is this release's, whole and verified
  python3 -I "$verify" "$d" >/dev/null 2>&1 \
    && diff -rq -x __pycache__ "$repo/director/.process" "$d/.process" >/dev/null 2>&1 \
    && cmp -s "$repo/director/process-release.sig" "$d/process-release.sig" \
    && cmp -s "$repo/director/process-release.allowed-signers" "$d/process-release.allowed-signers"
}
if bundle_current; then
  echo "director/.process is already this release (verified)"
else
  stage="$d/.process.install-new"
  rm -rf "$stage" "$d/.process.install-old"
  mkdir -p "$stage"
  (cd "$repo/director/.process" && find . -type f ! -path '*/__pycache__/*' ! -name '.DS_Store') | while IFS= read -r f; do
    f=${f#./}
    mkdir -p "$stage/$(dirname "$f")"
    cp -p "$repo/director/.process/$f" "$stage/$f"
  done
  cp -p "$repo/director/process-release.sig" "$d/process-release.sig.install-new"
  cp -p "$repo/director/process-release.allowed-signers" "$d/process-release.allowed-signers.install-new"
  if ! python3 -I "$verify" "$d" "$d/process-release.sig.install-new" "$d/process-release.allowed-signers.install-new" "$stage"; then
    rm -rf "$stage" "$d/process-release.sig.install-new" "$d/process-release.allowed-signers.install-new"
    echo "staged process bundle failed verification: the installed bundle is unchanged" >&2
    exit 1
  fi
  [ -e "$d/.process" ] && mv "$d/.process" "$d/.process.install-old"
  for n in process-release.sig process-release.allowed-signers; do
    [ -e "$d/$n" ] && cp -p "$d/$n" "$d/$n.install-old"
  done
  mv "$stage" "$d/.process"
  mv "$d/process-release.sig.install-new" "$d/process-release.sig"
  mv "$d/process-release.allowed-signers.install-new" "$d/process-release.allowed-signers"
  if python3 -I "$verify" "$d"; then
    rm -rf "$d/.process.install-old" "$d/process-release.sig.install-old" "$d/process-release.allowed-signers.install-old"
    echo "installed director/.process with its manifest and signature (verified)"
  else
    rm -rf "$d/.process"
    [ -e "$d/.process.install-old" ] && mv "$d/.process.install-old" "$d/.process"
    for n in process-release.sig process-release.allowed-signers; do
      [ -e "$d/$n.install-old" ] && mv "$d/$n.install-old" "$d/$n"
    done
    echo "installed process bundle failed verification: the previous bundle was restored" >&2
    exit 1
  fi
fi

(cd "$repo/mods/director" && find . -type f ! -path '*/__pycache__/*' ! -name '.DS_Store') | while IFS= read -r f; do
  f=${f#./}
  [ "$f" = "lib/store.js" ] && continue # saved last, below
  if ! cmp -s "$repo/mods/director/$f" "$home/mods/director/$f" 2>/dev/null; then
    copy_file "$repo/mods/director/$f" "$home/mods/director/$f"
    echo "installed mods/director/$f"
  fi
done
(cd "$repo/director" && find . -type f ! -path '*/__pycache__/*' ! -name '.DS_Store') | while IFS= read -r f; do
  f=${f#./}
  is_bundle "$f" && continue # installed as one unit, below
  if ! cmp -s "$repo/director/$f" "$home/director/$f" 2>/dev/null; then
    copy_file "$repo/director/$f" "$home/director/$f"
    echo "installed director/$f"
  fi
done
prune_tree "$repo/mods/director" "$home/mods/director" mods/director
for sub in "$repo"/director/*/; do
  name=$(basename "$sub")
  is_bundle "$name/" && continue
  prune_tree "$repo/director/$name" "$home/director/$name" "director/$name"
done

dst="$home/mods/director/lib/store.js"
mkdir -p "$(dirname "$dst")"
cp "$repo/mods/director/lib/store.js" "$dst.install-tmp" && mv "$dst.install-tmp" "$dst"
echo "saved mods/director/lib/store.js last (a fresh engine for the mod)"
