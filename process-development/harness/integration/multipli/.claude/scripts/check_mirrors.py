"""Thin wrapper: check_mirrors.py moved to .process/scripts. Kept until the integration PR repoints its callers."""
import os
import runpy

runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".process", "scripts",
                            "check_mirrors.py"), run_name="__main__")
