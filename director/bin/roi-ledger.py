"""Incrementally refresh ROI history without discarding sessions whose source logs have expired."""
import json
import os
import subprocess
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path


def merge_day(source, destination):
    if not destination.exists():
        source.replace(destination)
        return
    rows = {}
    for path in (destination, source):
        for line in path.read_text().splitlines():
            row = json.loads(line)
            rows[row["harness"], row["session"], row["day"]] = line
    source.write_text("".join(line + "\n" for line in rows.values()))
    source.replace(destination)


def refresh(collector, directory, first, today):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=directory) as scratch:
        staging = Path(scratch)
        marker = directory / ".roi-through"
        since = first
        if marker.is_file():
            through = date.fromisoformat(marker.read_text().strip())
            if through <= today:
                since = max(first, min(through, today - timedelta(days=1)))
        index = directory / ".index.json"
        if index.is_file():
            os.link(index, staging / index.name)
        subprocess.run(["bash", collector, "--out-dir", staging, "--since", since.isoformat(),
                        "--until", today.isoformat()], check=True, stdout=subprocess.DEVNULL)
        for day in sorted(staging.glob("*.jsonl")):
            merge_day(day, directory / day.name)
        (staging / index.name).replace(index)
        stamp = staging / marker.name
        stamp.write_text(today.isoformat())
        stamp.replace(marker)
        return since.isoformat()


if __name__ == "__main__":
    os.umask(0o077)
    print(refresh(Path(sys.argv[1]), Path(sys.argv[2]), date.fromisoformat(sys.argv[3]),
                  date.fromisoformat(sys.argv[4])))
