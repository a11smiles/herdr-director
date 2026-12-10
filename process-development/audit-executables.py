"""Check release entry points and their passing unit-case evidence, including stale results."""

import argparse
import ast
import hashlib
import json
from pathlib import Path
import re
import stat


def is_entry(path, data):
    if path.stat().st_mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH):
        return True
    if data.startswith(b"#!") or path.suffix in (
        ".sh",
        ".command",
        ".mjs",
        ".cjs",
        ".ps1",
        ".bat",
        ".cmd",
    ):
        return True
    if path.suffix == ".py":
        tree = ast.parse(data, filename=str(path))
        return any(
            isinstance(n, ast.Compare)
            and isinstance(n.left, ast.Name)
            and n.left.id == "__name__"
            and any(
                isinstance(v, ast.Constant) and v.value == "__main__"
                for v in n.comparators
            )
            for n in ast.walk(tree)
        )
    return False


def audit(root, bindings, results):
    errors = []
    found = set()
    if not root.is_dir():
        raise ValueError("missing release tree")
    for path in sorted(root.rglob("*")):
        name = path.relative_to(root).as_posix()
        if path.is_symlink():
            errors.append(name + ": symlink not allowed in immutable release payload")
            continue
        if not path.is_file():
            continue
        data = path.read_bytes()
        # Bindings also enumerate interpreter/config-declared entrypoints without a direct-main guard.
        if name not in bindings and not is_entry(path, data):
            continue
        found.add(name)
        cases = bindings.get(name)
        if (
            not isinstance(cases, list)
            or not cases
            or not all(isinstance(c, str) and c for c in cases)
        ):
            errors.append(name + ": missing unit case bindings")
            continue
        evidence = results.get(name, {})
        if evidence.get("sha256") != hashlib.sha256(data).hexdigest():
            errors.append(name + ": missing or stale source evidence")
        if not set(cases) <= set(evidence.get("passed", [])):
            errors.append(name + ": required unit cases did not all pass")
    for name in sorted(set(bindings) - found):
        errors.append(name + ": absent release entry")
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for argument in ("root", "bindings", "results"):
        parser.add_argument(argument, type=Path)
    args = parser.parse_args()
    try:
        errors = audit(
            args.root,
            json.loads(args.bindings.read_text()),
            json.loads(args.results.read_text()),
        )
    except (OSError, ValueError, SyntaxError, TypeError, AttributeError) as error:
        parser.exit(2, str(error) + "\n")
    print(json.dumps({"errors": errors}, indent=2))
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
