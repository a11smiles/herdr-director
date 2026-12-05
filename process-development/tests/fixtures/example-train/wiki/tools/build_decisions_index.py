"""Rebuild the example project's decision table from its sample records."""
import argparse
from pathlib import Path


def main():
    options = argparse.ArgumentParser()
    mode = options.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true")
    mode.add_argument("--check", action="store_true")
    args = options.parse_args()
    folder = Path("wiki/decisions")
    index = folder / "Decisions.md"
    original = index.read_text()
    lines = original.splitlines(keepends=True)
    first = lines.index("|---|---|---|---|\n") + 1
    end = first
    while end < len(lines) and lines[end].startswith("|"):
        end += 1
    rows = []
    for path in sorted(folder.glob("ADR-*.md")):
        fields = dict(line[2:].split(": ", 1) for line in path.read_text().splitlines()
                      if line.startswith("- ") and ": " in line)
        number = "-".join(path.stem.split("-")[:2])
        rows.append(f"| [{number}]({path.name}) | {fields['Topic']} | {fields['Status']} | {fields['Last changed']} |\n")
    expected = "".join(lines[:first] + rows + lines[end:])
    if args.write:
        index.write_text(expected)
    return int(args.check and original != expected)


if __name__ == "__main__":
    raise SystemExit(main())
