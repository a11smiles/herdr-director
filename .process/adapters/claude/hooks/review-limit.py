"""Apply the native review admission policy before Claude runs a governed command."""
import json
from pathlib import Path
import runpy
import subprocess
import sys


def main():
    native=runpy.run_path(str(Path(__file__).resolve().parents[3]/"scripts/plan_review.py"))
    try:
        native["hook_admission"](json.load(sys.stdin))
    except native["Refused"] as error:
        raise ValueError(str(error)) from error


if __name__=="__main__":
    try:
        main()
    except (ValueError,KeyError,OSError,RuntimeError,subprocess.SubprocessError) as error:
        print(str(error),file=sys.stderr)
        sys.exit(2)
