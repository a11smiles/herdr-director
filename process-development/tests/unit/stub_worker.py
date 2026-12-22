"""A test double for a role's turn: it does what a worker does at the process boundary and nothing else. It reads its
grant, writes the role's result in the real format and settles through the grant's own `process-worker` (the receipt is signed
by the rehearsal's test key, which is the journal's only allowed signer). Each role is scripted by what its grant shows."""
import json
import subprocess


class StubWorker:
    def __init__(self, rehearsal):
        self.rh = rehearsal

    def env(self, action):
        return self.rh.worker_env(action, action["terminal"])

    def call(self, action, *command):
        done = self.rh.run([self.rh.kit / "bin/process-worker" if False else self.rh.area(action["id"]) / "grant/process-worker", *command],
                           self.env(action))
        if done.returncode:
            raise AssertionError("process-worker %s refused: %s %s" % (" ".join(map(str, command)), done.stdout, done.stderr))
        return done

    def ack(self, action):
        self.call(action, "ack")
        self.rh.wait(lambda s: s["actions"][action["id"]]["status"] == "acknowledged", "acknowledgment of " + action["stage"])

    def settle(self, action, verdict="approved", report=None):
        path = []
        if report is not None:
            file = self.rh.root / ("report-%s.json" % action["id"][:12])
            file.write_text(json.dumps(report))
            path = [file]
        self.call(action, "settle", verdict, *path)
        self.rh.wait(lambda s: s["actions"][action["id"]]["status"] == "settled", "settlement of " + action["stage"])

    def packet(self, action):
        return json.loads((self.rh.area(action["id"]) / "grant/packet.json").read_text())

    # -- roles ------------------------------------------------------------------------------------------------------
    def requirement_review(self, action):
        """The analyst's coverage assessment of a Requirement whose every written criterion is owned by one of its Tasks."""
        context = self.packet(action)["context"]
        root, tasks = context["requirement"], context["tasks"]
        items = [root, *tasks]
        owners = [dict(task=t["number"], criterion=1) for t in tasks]
        report = dict(digest=context["digest"],
                      outcomes=[dict(issue=i["number"], results=[i["title"] + " works"]) for i in items],
                      criteria=[dict(criterion=n, expected="The " + text[:60].rstrip(". ") + " result is observable",
                                     implementation=[owners[(n - 1) % len(owners)]], verification=[owners[(n - 1) % len(owners)]],
                                     existing=dict(implementation=[], verification=[]))
                                for n, text in enumerate(root["criteria"], 1)],
                      questions=[], gaps=[], conflicts=[])
        self.ack(action)
        self.settle(action, "approved", report)
        return report
