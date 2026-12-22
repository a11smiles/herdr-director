"""Test-only instrument for the broker's serve loop, loaded through PYTHONPATH of the rehearsal's broker. It changes nothing: it
writes one line per `service_actions` tick ("tick") and one per service poll ("<service name>") to $PASS_PROBE_LOG, each with
the wall time, so a test can count the broker passes between two journal events."""
import importlib.abc
import importlib.machinery
import os
import sys
import time

LOG = os.environ.get("PASS_PROBE_LOG")


def note(name):
    with open(LOG, "a") as file:
        file.write("%.3f %s\n" % (time.time(), name))


def wrap(module):
    if module.__name__ == "runtime.transport":
        original = module.AgentChannel.service_actions
        def service_actions(self):
            note("tick")
            return original(self)
        module.AgentChannel.service_actions = service_actions
    elif module.__name__ == "runtime.task_publication":
        original = module.TaskPublication.advance
        def advance(self, *args, **kwargs):
            note("run:" + self.lane)
            try:
                return original(self, *args, **kwargs)
            finally:
                note("end:" + self.lane)
        module.TaskPublication.advance = advance
    elif module.__name__ == "runtime.broker_cli":
        original = module.ServeServices.guarded
        def guarded(self, name, run):
            note(name)
            return original(self, name, run)
        module.ServeServices.guarded = guarded


class Finder(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        if name not in ("runtime.transport", "runtime.broker_cli", "runtime.task_publication"):
            return None
        sys.meta_path.remove(self)
        try:
            spec = importlib.util.find_spec(name)
        finally:
            sys.meta_path.insert(0, self)
        loader = spec.loader
        class Loader(importlib.abc.Loader):
            def create_module(self, spec):
                return loader.create_module(spec)
            def exec_module(self, module):
                loader.exec_module(module)
                wrap(module)
        spec.loader = Loader()
        return spec


if LOG and "serve" in sys.argv:
    import importlib.util
    sys.meta_path.insert(0, Finder())
