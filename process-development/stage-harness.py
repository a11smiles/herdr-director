"""Assemble the maintainer harness root used by the adoption suite and the release tools.

The harness is developed in this repository. Its tools and tests expect one root that holds `kit/` (the shared runtime),
`tests/`, `register/`, `audit/`, `packaging/`, `integration/` and the release scripts side by side. This script builds that
root from the checkout, never from an installed copy: `kit/` is a copy of the repository's `.process/`, `tests/` is
`process-development/tests` overlaid with `process-development/harness/tests`, and `integration/` is the adoption rehearsal
fixtures plus a copy of the repository's own Director sources.

    python3 process-development/stage-harness.py DESTINATION

DESTINATION must not exist. A file `.harness-origin` in the root names the checkout it was built from.
"""
import argparse
from pathlib import Path
import shutil
import sys

SOURCE = Path(__file__).resolve().parent
REPOSITORY = SOURCE.parent
JUNK = shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store")


def stage(destination):
    root = Path(destination).resolve()
    if root.exists():
        raise ValueError("destination already exists: " + str(root))
    root.mkdir(parents=True)
    shutil.copytree(REPOSITORY / ".process", root / "kit", ignore=JUNK)
    shutil.copytree(SOURCE / "tests", root / "tests", ignore=JUNK)
    shutil.copytree(SOURCE / "harness/tests", root / "tests", ignore=JUNK, dirs_exist_ok=True)
    # The harness's unit tests are exactly its own files plus the ones it shares unchanged with the repository's unit
    # lane (listed in harness/tests/unit-from-repo.txt); the repository's other unit tests are not part of it.
    shared = (SOURCE / "harness/tests/unit-from-repo.txt").read_text().split()
    for path in (root / "tests/unit").iterdir():
        if path.is_file() and not (SOURCE / "harness/tests/unit" / path.name).exists() and path.name not in shared:
            path.unlink()
    for name in ("audit", "register"):
        shutil.copytree(SOURCE / "harness" / name, root / name, ignore=JUNK)
    shutil.copytree(SOURCE / "packaging", root / "packaging")
    shutil.copytree(SOURCE / "harness/integration", root / "integration", ignore=JUNK)
    director = root / "integration/herdr-director"
    director.mkdir()
    shutil.copytree(REPOSITORY / "director", director / "director", ignore=JUNK)
    shutil.copytree(REPOSITORY / ".process", director / ".process", ignore=JUNK)
    shutil.copytree(REPOSITORY / "mods", director / "mods", ignore=JUNK)
    shutil.copytree(REPOSITORY / "tests", director / "tests", ignore=JUNK)
    shutil.copy2(REPOSITORY / "README.md", director / "README.md")
    for script in SOURCE.glob("*.py"):
        if script.name != "run-tests.py":
            shutil.copy2(script, root / script.name)
    (root / ".harness-origin").write_text(str(REPOSITORY) + "\n")
    return root


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("destination", type=Path)
    try:
        print(stage(parser.parse_args().destination))
    except (ValueError, OSError) as error:
        sys.exit(str(error))
