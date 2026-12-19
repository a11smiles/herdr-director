"""Importing this loads every runtime module once, before any test replaces a name.

A runtime module that is first loaded while a test has replaced something (the clock, subprocess.run, a function of
another module) keeps the replacement for good: as the default of its own functions, or as the name it imported. Every
later test in the same run then meets that replacement, so which tests pass depends on their order. A test file that
replaces names of the runtime imports this module first.
"""
import importlib
import pkgutil

import kit.runtime

for _found in pkgutil.iter_modules(kit.runtime.__path__):
    try:
        importlib.import_module("kit.runtime." + _found.name)
    except Exception:  # a module this host cannot load takes no part in the tests either
        pass
