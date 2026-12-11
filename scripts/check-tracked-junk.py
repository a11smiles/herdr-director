#!/usr/bin/env python3
"""Fail when git tracks build or editor junk (bytecode caches, .DS_Store and similar).
Usage: check-tracked-junk.py [<repository folder>]"""
import os, subprocess, sys

sys.dont_write_bytecode = True

JUNK_DIRS = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".ipynb_checkpoints", "node_modules"}
JUNK_NAMES = {".DS_Store", "Thumbs.db", "desktop.ini"}
JUNK_SUFFIXES = (".pyc", ".pyo", ".swp", ".swo", "~")


def junk(paths):
    """Return the subset of repository-relative paths that are build or editor junk."""
    found = []
    for path in paths:
        parts = path.split("/")
        if JUNK_DIRS.intersection(parts[:-1]) or parts[-1] in JUNK_NAMES or parts[-1].endswith(JUNK_SUFFIXES):
            found.append(path)
    return found


def tracked(repository):
    out = subprocess.run(["git", "-C", repository, "ls-files", "-z"], capture_output=True, check=True, timeout=60).stdout
    return [p for p in out.decode("utf-8", "surrogateescape").split("\0") if p]


if __name__ == "__main__":
    bad = junk(tracked(sys.argv[1] if len(sys.argv) > 1 else os.getcwd()))
    if bad:
        print("Tracked build or editor junk (remove with `git rm --cached`):", *bad, sep="\n  ")
        sys.exit(1)
    print("No tracked build or editor junk.")
