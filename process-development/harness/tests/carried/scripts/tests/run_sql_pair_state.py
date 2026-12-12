"""Run the project-owned tests, preserving arguments and exit status.

A missing or unreadable implementation reports one diagnostic and exits 2.
"""
import os
import runpy
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__)))))
MOVED = os.path.join(ROOT, ".process", "project", "tests", "run_sql_pair_state.py")

if not os.path.isfile(MOVED):
    print("run_sql_pair_state.py: the moved runner %s is not a file" % MOVED, file=sys.stderr)
    sys.exit(2)
if not os.access(MOVED, os.R_OK):
    print("run_sql_pair_state.py: the moved runner %s can't be read" % MOVED, file=sys.stderr)
    sys.exit(2)
runpy.run_path(MOVED, run_name="__main__")
