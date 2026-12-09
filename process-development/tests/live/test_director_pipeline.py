"""Live acceptance against an onboarded project with two independent Planned Tasks.

DIRECTOR_E2E_CONFIG names the broker registration. DIRECTOR_E2E_TERMINAL is an
ordinary project Herdr terminal. Run this module with unittest. By default the
test sends exactly one 'start'. DIRECTOR_E2E_OBSERVE=1 attaches to a start
already issued by the operator. The test never names an issue to the Director,
calls dispatch, settles an action, or changes tracker status.
"""
import json
import os
from pathlib import Path
import subprocess
import time
import unittest


def read_json(*argv):
    return json.loads(subprocess.check_output(argv, text=True, timeout=45))


class DirectorPipeline(unittest.TestCase):
    def test_one_start_produces_work_in_two_independent_issue_sessions(self):
        config = Path(os.environ["DIRECTOR_E2E_CONFIG"])
        origin = os.environ["DIRECTOR_E2E_TERMINAL"]
        settings = json.loads(config.read_text())
        broker = Path.home()/".process/bin/process-broker"
        def snapshot():
            return read_json(broker, "state", "--config", config)["state"]

        project = settings["project"]
        terminal = read_json("hc","get","--json",origin)
        self.assertEqual(Path(terminal["cwd"]).resolve(),Path(settings["worktree"]).resolve())
        self.assertEqual(terminal["state"],"live")
        director_space = terminal["labels"]["herdr.space"]
        observe_only = os.environ.get("DIRECTOR_E2E_OBSERVE")=="1"
        if not observe_only:
            prior = snapshot()
            self.assertFalse(prior.get("owner"), "The test needs an unclaimed project for a new start")
            subprocess.run(["hc","send",origin,"start"],check=True,timeout=20)
        seconds = int(os.environ.get("DIRECTOR_E2E_SECONDS","1800"))
        deadline = time.monotonic()+seconds
        spaces = {}
        tabs = {}
        epoch = None
        progress = {}
        owned = set()
        stages = ("refinement","plan","development","qa")
        while True:
            state = snapshot()
            owner = state.get("owner") or {}
            if owner.get("terminal")==origin:
                if epoch is None:
                    epoch = state["epoch"]
                self.assertEqual(state["epoch"],epoch,"Director relaunched during the test")
                self.assertEqual(state["project"],project)
                for issue, task in state.get("tasks",{}).items():
                    if (task.get("registrationOrigin") and task.get("scope_evidence")
                            and (observe_only or issue not in prior.get("tasks",{}))):
                        owned.add(int(issue))
                rows = read_json("hc","ls","--all","--json","--label","process.project="+project)
                by_address = {r["address"]:r for r in rows["terminals"]}
                for action in state["actions"].values():
                    issue,stage = action["issue"],action["stage"]
                    if action["epoch"]!=epoch or issue not in owned or stage not in stages:
                        continue
                    receipt = action["id"]
                    worker = action.get("terminal")
                    if receipt not in tabs and worker in by_address:
                        row = read_json("hc","get","--json",worker)
                        labels = row["labels"]
                        self.assertEqual(labels["process.action"],receipt)
                        self.assertEqual(labels["process.project"],project)
                        group = labels["herdr.space"]
                        self.assertNotEqual(group,director_space)
                        self.assertEqual(spaces.setdefault(issue,group),group)
                        self.assertEqual(len(set(spaces.values())),len(spaces))
                        role = settings["targets"][stage]["role"]
                        for prefix in ("codex-","claude-","copilot-"):
                            role = role.removeprefix(prefix)
                        self.assertEqual(row["name"],f"{role}-{issue}")
                        self.assertNotIn(labels["herdr.tab"],[item[1] for item in tabs.values()])
                        self.assertNotIn(worker,[item[0] for item in tabs.values()])
                        tabs[receipt] = (worker,labels["herdr.tab"])
                    if receipt not in tabs or action["status"]!="settled" or action["disposition"]!="approved":
                        continue
                    self.assertTrue(action.get("acknowledgedAt"))
                    work = progress.setdefault(issue,{})
                    task = state["tasks"][str(issue)]
                    if stage=="refinement" and action.get("assessment"):
                        work[stage] = action["assessment"]
                    if stage=="plan" and action.get("plan")==task.get("approvedPlan") and action.get("plan"):
                        work[stage] = action["plan"]
                    if stage=="development" and action.get("head") and action["head"]!=action.get("inputHead"):
                        work[stage] = action["head"]
                    if stage=="qa" and action.get("assessment") and action.get("inputHead")==work.get("development") and work.get("development"):
                        work[stage] = action["assessment"]
                if sum(all(stage in work for stage in stages) for work in progress.values())>=2:
                    print(json.dumps(dict(epoch=epoch,issues=progress,sessions=spaces,tabs=tabs),sort_keys=True))
                    return
            if time.monotonic()>=deadline:
                self.fail(json.dumps(dict(owner=owner,epoch=epoch,
                    bootstrap=(state.get("directorBootstrap") or {}).get("action"),
                    selected=sorted(owned),sessions=spaces,tabs=tabs,work=progress),sort_keys=True))
            time.sleep(min(3,max(0,deadline-time.monotonic())))
