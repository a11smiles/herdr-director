"""The broker process of a detached check against a stub runtime: the journal is one file and the review queue another, nothing
else is read. The test runs it as the `process-broker` of a kit root of its own (see test_review_on_demand_detached)."""
import json
import os
import runpy
import sys
from pathlib import Path

JOB = "completed-work-review"


class Store:
    """The journal as one file: its tip and its state."""
    def __init__(self, path):
        self.path = str(path)

    def read(self):
        data = json.loads(Path(self.path).read_text())
        return data["tip"], data["state"]

    def append(self, base, state):
        try:
            from kit.runtime.journal import Conflict
        except ImportError:
            from runtime.journal import Conflict
        data = json.loads(Path(self.path).read_text())
        if data["tip"] != base:
            raise Conflict()
        temporary = f"{self.path}.{os.getpid()}"
        Path(temporary).write_text(json.dumps(dict(tip=base + 1, state=state)))
        os.replace(temporary, self.path)
        return base + 1


def main():
    sys.path.insert(0, os.environ["STUB_KIT"])
    from runtime import broker_cli, job_cli

    class Runtime:
        def __init__(self, args):
            self.cfg = json.loads(Path(args.config).read_text())
            self.store = Store(os.environ["STUB_JOURNAL"])
            self.config = args.config

    broker_cli.BrokerRuntime = Runtime
    job_cli.schedules = lambda binding: dict(jobs={JOB: dict(group="train", minutes=[0, 30])})
    job_cli.project_binding = lambda worktree: dict(slug="o/r", project={})
    job_cli.review_inventory = lambda binding, archive=None: json.loads(Path(os.environ["STUB_QUEUE"]).read_text())
    if not os.environ.get("STUB_REAL_WINDOW"):
        job_cli.collect_now.__kwdefaults__["director_window"] = lambda cfg, state: dict(sinceMs=0)
    raise SystemExit(broker_cli.main())


if __name__ == "__main__":
    main()
