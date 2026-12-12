"""The hook library's one loader (#483, TD-16): load(name) returns a new module object for lib/<name>.py.

Only the names in MODULES load. The path is resolved beside this file's real path, never from sys.path, and the
module is never registered in sys.modules. Bytecode is off first, so no lib/__pycache__ is written.
"""
import importlib.util
import os
import sys

MODULES = ("hookio", "times", "agreement", "shell", "rows", "board")


def load(name):
    """lib/<name>.py as a new module object; a name outside MODULES raises ValueError."""
    if name not in MODULES:
        raise ValueError("library: %r isn't in MODULES" % (name,))
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location(name, os.path.join(os.path.dirname(os.path.realpath(__file__)),
                                                                     name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
