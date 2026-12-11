#!/usr/bin/env python3
"""Fail unless the files git tracks under each bundle folder are exactly the signed manifest's entries.
Usage: check-process-tracked.py [<manifest> <bundle folder>...]
Defaults: director/.process/release-manifest.json against .process and director/.process."""
import json, os, subprocess, sys

sys.dont_write_bytecode = True

MANIFEST = "release-manifest.json"


def compare(tracked, entries):
    """Return (extra, missing): tracked files the manifest lacks, and manifest files that are not tracked."""
    tracked, entries = set(tracked) - {MANIFEST}, set(entries)
    return sorted(tracked - entries), sorted(entries - tracked)


def tracked_under(folder):
    out = subprocess.run(["git", "ls-files", "-z", "--", folder], capture_output=True, check=True, timeout=60).stdout
    names = [p for p in out.decode("utf-8", "surrogateescape").split("\0") if p]
    prefix = folder.rstrip("/") + "/"
    return [n[len(prefix):] for n in names if n.startswith(prefix)]


def main(argv):
    manifest = argv[0] if argv else os.path.join("director", ".process", MANIFEST)
    folders = argv[1:] or [".process", os.path.join("director", ".process")]
    with open(manifest, "rb") as f:
        entries = json.load(f)["files"]
    failed = False
    for folder in folders:
        extra, missing = compare(tracked_under(folder), entries)
        if extra or missing:
            failed = True
            print(f"{folder}: tracked files differ from the manifest: extra {extra[:5]}, missing {missing[:5]}")
    if not failed:
        print("Tracked process files match the manifest.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
