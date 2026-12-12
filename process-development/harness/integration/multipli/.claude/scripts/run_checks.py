"""Compatibility entry for the kit's check runner."""
import os

_path = os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", ".process", "scripts", "run_checks.py")
__file__ = os.path.realpath(_path)
with open(__file__, "rb") as _source:
    exec(compile(_source.read(), __file__, "exec"), globals())
