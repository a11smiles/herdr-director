"""Rehearse the owner's journey with the shipped programs and no live service.

A person types `start` in an ordinary Herdr session of a neutral project. The Director takes over that session, reads
the backlog from a fake tracker, and starts the next three issues, each with its own architect. Each architect asks for
its team (plan reviewer, developer, conformance reviewer, QA) through its private mailbox, and finished pull requests
reach the train's inventory. The broker, `director-start`, `director-session`, `process-director` and `process-worker`
are the real programs; only `gh`, `hc` and `herdr-app` are recording fakes and the workers' work is played by the test.
"""
import datetime
from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
from pathlib import Path
import subprocess
import time
import unittest
from unittest.mock import patch

import kit
from rehearsal_fixture import Rehearsal, SLUG, short_root
import hashlib

SOURCE = Path(list(kit.__path__)[0])
START = SOURCE.parent / "director/bin/director-start"
CUTOFF = dict(issue=5, since="2026-01-01T00:00:00+00:00")
SPACE = "issue-" + hashlib.sha256(SLUG.casefold().encode()).hexdigest()[:32] + "-"


def launches(rehearsal):
    """Every worker launch the broker asked Herdr for, with the labels that identify its receipt."""
    rows = []
    for call in rehearsal.calls("run"):
        argv = call["argv"]
        labels = dict(argv[i + 1].split("=", 1) for i, item in enumerate(argv) if item == "--label")
        if "process.action" not in labels:
            continue
        parent = argv[argv.index("--parent") + 1]
        tab = labels["herdr.tab"]
        issue = int(labels["herdr.space"].rsplit("-", 1)[1])
        role = tab.removeprefix("agent-").rsplit("-", 2)[0]
        rows.append(dict(issue=issue, role=role, action=labels["process.action"], parent=parent, space=labels["herdr.space"],
                         tab=tab, project=labels["process.project"]))
    return rows


class Journey(unittest.TestCase):
    def setUp(self):
        self.temp = short_root()
        self.addCleanup(self.temp.cleanup)
        self.rehearsal = Rehearsal(self.temp.name, SOURCE)
        self.addCleanup(self.rehearsal.end_strays)

    def type_start(self):
        rh = self.rehearsal
        return rh.run([START, "--claude-prompt"], {}, cwd=rh.project, input=json.dumps(dict(prompt="start", cwd=str(rh.project))))

    def start_log(self):
        rh = self.rehearsal
        key = hashlib.sha256(json.dumps([str(rh.project.resolve()), "t1"]).encode()).hexdigest()
        return rh.kit / "state/start-requests" / (key + ".log")

    def test_start_launches_three_architects_whose_teams_deliver_to_the_train(self):
        rh = self.rehearsal.install(managed=True)
        rh.serve()
        self.addCleanup(rh.stop)

        # (1) The person types start in an ordinary project session. The hook hands the request to a detached helper.
        reply = self.type_start()
        self.assertEqual(reply.returncode, 0, reply.stderr)
        answer = json.loads(reply.stdout)
        self.assertFalse(answer.pop("continue"))
        self.assertEqual(answer.keys(), {"stopReason"})
        # The hook opens a visible session that follows the start to its result.
        self.assertRegex(answer["stopReason"],
                         r"^Director start submitted for project in t1\. Progress and the result are in Herdr session t\w+\.$")
        state = rh.wait(lambda s: sum(a["stage"] == "issue-team" and a["status"] == "launched" for a in s["actions"].values()) == 3 and s,
                        "three launched architects", 400)

        # (2) That session became the project Director; start also switched on dispatch, the train and the timers.
        self.assertEqual(state["owner"], dict(machine="host", terminal="t1"))
        self.assertEqual(state["directorLaunch"]["state"], "launched")
        self.assertEqual(state["directorLaunch"]["terminal"], "t1")
        self.assertTrue(state["directorLaunch"]["caller"])
        self.assertEqual(rh.terminals()["t1"]["labels"]["process.director"], state["directorLaunch"]["id"])
        config = json.loads(rh.config.read_text())
        self.assertEqual([config[key] for key in ("dispatchEnabled", "trainEnabled", "sessionTimersEnabled")], [True, True, True])

        # (3) Selection took the backlog by status, parent, filing time and number, and stopped at the cap of three.
        seen = []
        for line in (rh.root / "gh-calls.log").read_text().splitlines():
            if " -f item=ITEM_" in line:
                number = int(line.split(" -f item=ITEM_")[1].split()[0])
                if number not in seen:
                    seen.append(number)
        self.assertEqual(seen, [12, 11, 21])
        architects = launches(rh)
        self.assertEqual([row["role"] for row in architects], ["application-architect"] * 3)
        # The first group is launched concurrently, so only the group is fixed; the next parent follows it.
        self.assertEqual({row["issue"] for row in architects[:2]}, {11, 12})
        self.assertEqual(architects[2]["issue"], 21)
        self.assertEqual({row["parent"] for row in architects}, {"t1"})
        for row in architects:
            self.assertEqual(row["space"], SPACE + str(row["issue"]))
            self.assertEqual(row["project"], SLUG)
            lead = state["actions"][row["action"]]
            self.assertEqual((lead["stage"], lead["issue"], lead["epoch"]), ("issue-team", row["issue"], state["epoch"]))
            self.assertEqual(state["issueTeams"][str(row["issue"])], row["action"])
        self.assertEqual(sorted(state["tasks"]), ["11", "12", "21"])
        action = rh.wait(lambda s: (s.get("directorBootstrap") or {}).get("action", {}).get("next") == "reconcile-existing-action" and
                         s["directorBootstrap"]["action"], "the Director to wait at the cap", 120)
        self.assertTrue(action["observed"])
        self.assertEqual(len(launches(rh)), 3)
        self.assertEqual(sorted(rh.journal()["tasks"]), ["11", "12", "21"])

        # (4) Each architect acknowledges, then asks for its specialists. Only the registered next role is accepted.
        # The three architects work at the same time, as they do live.
        with ThreadPoolExecutor(max_workers=3) as pool:
            for job in [pool.submit(self.deliver, rh, issue) for issue in (12, 11, 21)]:
                job.result()

        # (5) The tabs, in the order they were launched for each issue, with the roles and receipts the broker registered.
        every = launches(rh)
        for issue in (12, 11, 21):
            mine = [row for row in every if row["issue"] == issue]
            roles = ["application-architect", "plan-reviewer", "developer", "plan-reviewer", "qa-analyst"]
            self.assertEqual([row["role"] for row in mine], roles)
            lead = state["actions"][mine[0]["action"]]
            final = rh.journal()
            stages = [final["actions"][row["action"]]["stage"] for row in mine]
            self.assertEqual(stages, ["issue-team", "plan", "development", "conformance", "qa"])
            self.assertEqual({row["parent"] for row in mine[1:]}, {rh.terminals_for(lead["id"])})
            for row in mine[1:]:
                self.assertEqual(final["actions"][row["action"]]["architectRequest"]["lead"], lead["id"])
                self.assertEqual(row["space"], SPACE + str(issue))
        self.assertEqual(len(every), 15)

        # (6) Finished pull requests reach the train: the hourly build collects the Ready inventory in PR order.
        rh.set_ready({21: 101, 12: 102, 11: 103})
        binding_path = rh.project
        from kit.runtime.config import private_configuration, project_binding
        from kit.runtime.job_cli import collect_due, schedules
        from kit.runtime.tracker import query
        from kit.runtime.train_candidates import train_inventory
        with patch.dict(os.environ, rh.env):
            cfg = private_configuration(rh.config)
            binding = project_binding(binding_path)
            inventory = train_inventory(binding, "Ready", read=query)
            self.assertEqual([row["pr"] for row in inventory["candidates"]], [101, 102, 103])
            self.assertEqual([row["issues"] for row in inventory["candidates"]], [[21], [12], [11]])
            now = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=3)
            # A build within the lead of a promotion slot leaves its train alone: the clock is moved off those hours.
            from kit.runtime.train_slots import next_promotion
            def build_at(instant):
                return instant.replace(minute=17, second=0, microsecond=0) - datetime.timedelta(hours=instant.minute < 17)
            while next_promotion(binding, build_at(now))[1] - build_at(now) < datetime.timedelta(hours=2):
                now += datetime.timedelta(hours=1)
            collected = collect_due(cfg, rh.store, now, job_name="train-build", since=now - datetime.timedelta(hours=4))
        self.assertEqual(len(collected), 1)
        self.assertEqual(collected[0]["job"], "train-build")
        self.assertEqual(sorted(collected[0]["issues"]), [11, 12, 21])
        self.assertEqual(collected[0]["state"], "reserved")
        plan = schedules(binding)["jobs"]
        self.assertEqual(plan["train-build"]["minutes"], [17])
        self.assertEqual(plan["train-promotion"], {"group": "train", "oncePerWallTime": True, "times": ["01:30", "13:30"]})
        self.assertEqual(binding["project"]["train"]["promotions"], ["01:30", "13:30"])

    def deliver(self, rh, issue, whole=True):
        """Play the architect of `issue` and the specialists it requests, using the real worker and Director commands."""
        state = rh.journal()
        lead = next(a for a in state["actions"].values() if a["issue"] == issue and a["stage"] == "issue-team")
        ok = rh.run([rh.kit / "bin/process-worker", "ack"], rh.worker_env(lead, lead["terminal"]))
        self.assertEqual(ok.returncode, 0, ok.stderr)
        rh.wait(lambda s: s["actions"][lead["id"]]["status"] == "acknowledged", "architect acknowledgment")
        mailbox = rh.mailbox(lead)
        def ask(role):
            return rh.run([rh.kit / "bin/process-director", "dispatch-role", str(issue), role], mailbox)
        refused = ask("developer")
        self.assertEqual(refused.returncode, 5, refused.stderr)
        self.assertEqual(json.loads(refused.stdout), dict(reason="requested role differs from the registered next stage"))

        def request(role):
            result = ask(role)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            return json.loads(result.stdout)

        # Refinement is the architect's own stage: it runs in the architect's tab and opens no new terminal.
        refinement = request("application-architect")
        self.assertEqual((refinement["stage"], refinement["terminal"]), ("refinement", lead["terminal"]))
        grant = rh.area(lead["id"]) / "grant/team-stages" / refinement["id"]
        own = dict(PROCESS_WORKER_GRANT=str(grant / "grant"), PROCESS_WORKER_OUTBOX=str(rh.area(lead["id"]) / "stage-out" / refinement["id"]),
                   HC_TERMINAL_ID=lead["terminal"])
        self.assertEqual(rh.run([rh.kit / "bin/process-worker", "ack"], own).returncode, 0)
        rh.wait(lambda s: s["actions"][refinement["id"]]["status"] == "acknowledged", "refinement acknowledgment")
        criterion = state["tasks"][str(issue)]["criteria"][0]
        draft = dict(issue=issue, previous=None, resources=dict(sql=False, heavy=False),
                     text="## Criterion 1\n%s\nRun the check and compare the result.\n## Scope\n- `src/feature_%d.py`\n" % (criterion, issue))
        (rh.root / ("draft-%d.json" % issue)).write_text(json.dumps(draft))
        done = rh.run([rh.kit / "bin/process-worker", "settle", "approved", rh.root / ("draft-%d.json" % issue)], own)
        self.assertEqual(done.returncode, 0, done.stderr)
        rh.wait(lambda s: s["actions"][refinement["id"]]["status"] == "settled", "refinement settlement")

        def specialist(role, expected):
            row = request(role)
            self.assertEqual(row["stage"], expected)
            env = rh.worker_env(row, row["terminal"])
            self.assertEqual(rh.run([rh.kit / "bin/process-worker", "ack"], env).returncode, 0)
            rh.wait(lambda s: s["actions"][row["id"]]["status"] == "acknowledged", expected + " acknowledgment")
            return row, env

        review, env = specialist("codex-plan-reviewer", "plan")
        if not whole:
            return
        self.assertEqual(rh.run([rh.kit / "bin/process-worker", "settle", "approved"], env).returncode, 0)
        rh.wait(lambda s: s["actions"][review["id"]]["status"] == "settled", "plan verdict")
        # A managed board starts the Task (status In Progress, plan record published) before development may launch.
        gate = rh.wait(lambda s: s["tasks"][str(issue)].get("started") or
                       (s["tasks"][str(issue)].get("publicationError") and dict(error=s["tasks"][str(issue)]["publicationError"])),
                       "the task-start gate", 150)
        if "error" in gate:
            evidence = rh.root / "head.pr-evidence" / gate["error"]["detail"]
            text = evidence.read_text() if evidence.exists() else "(no evidence)"
            for log in re.findall(r"log ([0-9a-f]{64})", text):
                text += "\n--- %s\n" % log + "".join(p.read_text()[-2500:] for p in rh.root.rglob(log) if p.is_file())
            self.fail("task start failed: %s %s" % (gate, text[-4000:]))
        developer, env = specialist("developer", "development")
        checkout = rh.area(developer["id"]) / "checkout"
        def commit(*args):
            result = subprocess.run(["git", "-c", "user.name=dev", "-c", "user.email=dev@example.test", *args], cwd=checkout,
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout.strip()
        (checkout / "src").mkdir()
        (checkout / ("src/feature_%d.py" % issue)).write_text("VALUE = %d\n" % issue)
        commit("add", "src/feature_%d.py" % issue)
        commit("commit", "-q", "-m", "Add feature %d\n\nRefs #%d\nLane: Standard\n" % (issue, issue))
        head = commit("rev-parse", "HEAD")
        commit("notes", "--ref=agent", "add", "-m", json.dumps(dict(schemaVersion=1, agent={}, session={}, lines={})), head)
        done = rh.run([rh.kit / "bin/process-worker", "settle", "approved"], env, cwd=checkout)
        self.assertEqual(done.returncode, 0, done.stderr)
        settled = rh.wait(lambda s: s["actions"][developer["id"]]["status"] == "settled" and s, "development settlement")
        self.assertEqual(settled["actions"][developer["id"]]["head"], head)
        self.assertEqual(settled["tasks"][str(issue)]["stage"], "conformance")
        conformance, env = specialist("codex-plan-reviewer", "conformance")
        # The approval records the change's risk: the reviewer confirms the matrix floor its grant holds.
        floor = json.loads((Path(env["PROCESS_WORKER_GRANT"]) / "risk-evidence.json").read_text())["floor"]
        verdict = rh.area(conformance["id"]) / "risk.json"
        verdict.write_text(json.dumps(dict(risk=dict(level=floor, rationale="One new module with no sensitive path."))))
        bare = rh.run([rh.kit / "bin/process-worker", "settle", "approved"], env)
        self.assertIn("a conformance approval records the change's risk", bare.stderr + bare.stdout)
        self.assertEqual(rh.run([rh.kit / "bin/process-worker", "settle", "approved", verdict], env).returncode, 0)
        rh.wait(lambda s: s["actions"][conformance["id"]]["status"] == "settled", "conformance verdict")
        qa, _ = specialist("codex-qa-analyst", "qa")
        self.assertEqual(qa["inputHead"], head)

    def test_a_backlog_with_every_gap_is_started_and_delivered_to_qa(self):
        """Todo Tasks with no Lane line that are older than the process: start opens three teams and each delivers."""
        def damage(board):
            for row in board["issues"]:
                if row["type"] == "Task":
                    row.update(status="Todo", body=row["body"].replace("\nLane: Standard\n", ""))
        rh = self.rehearsal.install(managed=True, dirty=damage, cutoff=dict(issue=99, since="2027-01-01T00:00:00+00:00"))
        rh.serve()
        self.addCleanup(rh.stop)
        self.assertEqual(self.type_start().returncode, 0)
        state = rh.wait(lambda s: sum(a["stage"] == "issue-team" and a["status"] == "launched" for a in s["actions"].values()) == 3 and s,
                        "three launched architects", 400)
        issues = sorted(a["issue"] for a in state["actions"].values() if a["stage"] == "issue-team")
        with ThreadPoolExecutor(max_workers=3) as pool:
            for job in [pool.submit(self.deliver, rh, issue) for issue in issues]:
                job.result()
        final = rh.journal()
        for issue in issues:
            stages = [final["actions"][row["action"]]["stage"] for row in launches(rh) if row["issue"] == issue]
            self.assertEqual(stages, ["issue-team", "plan", "development", "conformance", "qa"])

    def test_a_project_that_asks_to_hold_its_existing_backlog_gets_it_held(self):
        """Opt-in safety setting: with holdExistingBacklog the cutover records the newest issue, so older Tasks need a scope decision."""
        rh = self.rehearsal.install(hold=True)
        rh.serve()
        self.addCleanup(rh.stop)
        self.assertEqual(self.type_start().returncode, 0)
        action = rh.wait(lambda s: (s.get("directorBootstrap") or {}).get("action"), "the first queue decision", 200)
        self.assertEqual(action["next"], "reconcile-existing-task-history")
        self.assertEqual(action["count"], 6)
        self.assertEqual(rh.journal()["scopeIntake"]["issue"], 32)
        self.assertEqual(launches(rh), [])
        self.assertEqual(rh.journal().get("tasks", {}), {})

    def test_open_director_launches_the_project_session_with_its_launch_receipt(self):
        rh = self.rehearsal.install()
        rh.serve()
        self.addCleanup(rh.stop)
        opened = rh.run([rh.kit / "bin/process-broker", "open-director", "--config", rh.config], {})
        self.assertEqual(opened.returncode, 0, opened.stderr)
        launch = json.loads(opened.stdout)
        self.assertEqual((launch["state"], launch["machine"]), ("launched", "host"))
        row = rh.terminals()[launch["terminal"]]
        self.assertEqual(row["labels"]["process.director"], launch["id"])
        self.assertTrue(row["labels"]["herdr.space"] and row["labels"]["herdr.tab"])
        self.assertEqual(row["cwd"], str(rh.project))
        self.assertFalse(row["keep"])
        self.assertEqual(row["argv"][:2], ["docker", "run"])
        self.assertIn("start", row["argv"][-1])
        again = json.loads(rh.run([rh.kit / "bin/process-broker", "open-director", "--config", rh.config], {}).stdout)
        self.assertEqual(again["terminal"], launch["terminal"])
        self.assertEqual(len(rh.calls("run")), 1 + len([c for c in rh.calls("run") if "--help" in c["argv"]]))


if __name__ == "__main__":
    unittest.main()
