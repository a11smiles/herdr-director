"""Load every runtime module before a test replaces the clock.

A function written `def f(..., clock=time.time)` takes its default when its module is first loaded. A module loaded
for the first time while a test has `time.time` replaced keeps that replacement as its clock for the rest of the run,
in every later test: a rehearsal that then runs the process on its own clock finds parts of it standing still. A test
that replaces `time.time` calls this first, so nothing is loaded under the replacement."""
import importlib
import pkgutil


def load_runtime():
    import kit.runtime
    for found in pkgutil.iter_modules(kit.runtime.__path__):
        try:
            importlib.import_module("kit.runtime." + found.name)
        except Exception:  # a module this host cannot load takes no part
            pass
