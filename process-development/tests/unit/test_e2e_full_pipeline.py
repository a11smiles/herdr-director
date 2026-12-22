"""One Task from selection to Merged through the real broker, every external party stubbed (GitHub by tests/github_stub.py, Herdr by the
rehearsal's recording `hc`, each role by StubWorker). Each hand-off between a turn settling and the next turn being reserved is
timed and counted in broker ticks; the table is printed at the end of the run."""
import json
import os
import re
import shutil
import tempfile
from unittest.mock import patch
import time
import unittest
from pathlib import Path

import kit
from pipeline_fixture import PipelineRehearsal
from stub_worker import StubWorker
from rehearsal_fixture import SLUG, short_root

SOURCE = Path(list(kit.__path__)[0])
ISSUE = 11
READY = "o5"           # the Ready option of the pipeline board (pipeline_fixture.STATUSES)


def one_task(board):
    """A backlog of one Requirement and one Task: the journey of a single Task, not the selection among several."""
    board["issues"] = [r for r in board["issues"] if r["number"] in (10, ISSUE)]


class Handoffs:
    """The table the run prints: for each hand-off, the seconds and the broker passes between a settle and the next reservation."""
    def __init__(self, rh):
        self.rh, self.rows = rh, []

    def record(self, name, settled_at, next_id):
        seen = self.rh.seen.get(next_id) if next_id else None
        deadline = time.time() + 120
        while next_id and (self.rh.seen.get(next_id) is None) and time.time() < deadline:
            time.sleep(.1)
        seen = self.rh.seen.get(next_id, {}) if next_id else {}
        at = seen.get("reserved", time.time())
        counts = self.rh.passes(settled_at, at)
        self.rows.append((name, at - settled_at, counts.get("tick", 0), counts, self.rh.lane_runs(settled_at, at)))

    def until(self, name, since, condition, seconds=180):
        """Wait for the journal to satisfy `condition` (a step the process owns); the row is its seconds and broker ticks since `since`."""
        state = self.rh.wait(lambda s: condition(s) and s, name, seconds)
        at = time.time()
        counts = self.rh.passes(since, at)
        self.rows.append((name, at - since, counts.get("tick", 0), counts, self.rh.lane_runs(since, at)))
        return state

    def table(self):
        lines = ["%-34s %8s %7s  %s" % ("hand-off", "seconds", "ticks", "service polls")]
        for name, seconds, ticks, counts, runs in self.rows:
            services = ", ".join("%s=%d" % kv for kv in sorted(counts.items()) if kv[0] != "tick" and kv[0] in
                                 ("run:all", "run:main", "run:steps", "run:starts", "run:publish"))
            lines.append("%-34s %8.1f %7d  %s  %s" % (name, seconds, ticks, services, "; ".join(runs)))
        return "\n".join(lines)


class Pipeline(unittest.TestCase):
    def setUp(self):
        self.temp = short_root()
        # last of all: a job the broker detached can still write its evidence after the root was removed (the runner fails a run that leaves it)
        self.addCleanup(lambda: (time.sleep(3), shutil.rmtree(self.temp.name, ignore_errors=True)))
        # the review queue keeps its claims in <temporary folder>/<project digest>/process (a folder named by a 64-digit hash)
        self.addCleanup(lambda: [shutil.rmtree(e.path, ignore_errors=True) for e in os.scandir(tempfile.gettempdir())
                                 if re.fullmatch("[0-9a-f]{64}", e.name) and e.is_dir()])
        self.addCleanup(self.temp.cleanup)
        self.rh = rh = PipelineRehearsal(self.temp.name, SOURCE)
        self.addCleanup(rh.end_strays)
        rh.install(managed=True, dirty=one_task)
        rh.serve()
        self.addCleanup(rh.stop)
        rh.watch()
        rh.automated_reviewer()
        self.addCleanup(rh.unwatch)
        self.worker = StubWorker(rh)
        self.hand = Handoffs(rh)
        self.addCleanup(lambda: print("\n" + self.hand.table()))
        self.addCleanup(lambda: print("GitHub calls the stub refused:", [json.loads(l) for l in (rh.root / "gh-refused.jsonl").read_text().splitlines() if "/parent" not in l][:8]
                                      if (rh.root / "gh-refused.jsonl").exists() else None))

    def start(self):
        rh = self.rh
        from test_start_to_train_rehearsal import START
        reply = rh.run([START, "--claude-prompt"], {}, cwd=rh.project, input=json.dumps(dict(prompt="start", cwd=str(rh.project))))
        self.assertEqual(reply.returncode, 0, reply.stderr)
        done = set()
        def reviewed(s):
            for a in s["actions"].values():
                if a["stage"] == "requirement-review" and a["status"] == "launched" and a["id"] not in done:
                    done.add(a["id"])
                    self.worker.requirement_review(a)
            lead = [a for a in s["actions"].values() if a["stage"] == "issue-team" and a["status"] == "launched"]
            return lead[0] if lead else None
        return rh.wait(reviewed, "the launched architect", 240)

    def test_one_task_goes_from_selection_to_ready(self):
        rh, worker = self.rh, self.worker
        lead = self.start()
        self.assertEqual(lead["issue"], ISSUE)
        # architect -> plan review -> development -> conformance
        refinement = worker.architect(lead)
        settled = time.time()
        review = worker.plan_review(lead)
        self.hand.record("architect plan -> plan review", settled, review["id"])
        self.hand.until("plan review -> task started", worker.settled_at, lambda s: s["tasks"][str(ISSUE)].get("started"))
        developer, head = worker.developer(lead)
        self.hand.until("development -> conformance stage", worker.settled_at, lambda s: s["tasks"][str(ISSUE)]["stage"] == "conformance")
        conformance = worker.conformance(lead, head)
        stage = lambda s: s["tasks"][str(ISSUE)]["stage"]
        state = self.hand.until("conformance -> next stage", worker.settled_at, lambda s: stage(s) != "conformance")
        qa = worker.qa(lead, head)
        self.hand.until("QA -> completion stage", worker.settled_at, lambda s: stage(s) == "completion")
        completion = worker.completion(lead, head)
        state = self.hand.until("completion -> publish", worker.settled_at, lambda s: stage(s) != "completion")
        print("stage after completion:", stage(state))
        state = self.hand.until("publish -> next", time.time(), lambda s: stage(s) != "publish-task-pr", 200)
        print("stage after publish:", stage(state), [w[:2] for w in rh.gh.writes() if w[0] not in ("ISSUE EDIT", "PROJECT ITEM-EDIT")])
        # from here the broker launches the next turns itself: answer each with its stub role and record what the Task's stage does
        handlers = dict(security=worker.security, **{"delivery-review": worker.delivery_review})
        idle, job_started, ready_at, delivered_at, job_at = 0, False, None, None, None
        done, seen, started, leads, stages = set(), [], time.time(), {lead["id"]}, []
        while time.time() - started < 900:
            s = rh.journal()
            now = (stage(s), sorted((a["stage"], a["status"]) for a in s["actions"].values() if a["issue"] == ISSUE and a["status"] in ("launched", "reserved")))
            if not seen or seen[-1][1:] != now:
                seen.append((round(time.time() - started), *now))
            for a in s["actions"].values():
                if a["issue"] != ISSUE:
                    continue
                if a["stage"] == "issue-team" and a["status"] == "launched" and a["id"] not in leads:
                    leads.add(a["id"])
                    worker.begin(a, rh.worker_env(a, a["terminal"]))
                    lead = a
                if a["status"] == "launched" and a["id"] not in done and a["stage"] in handlers:
                    done.add(a["id"])
                    handlers[a["stage"]](a)
            if lead["id"] != leads and lead["id"] in leads and s["actions"][lead["id"]]["status"] == "acknowledged":
                try:
                    what, head = worker.step_lead(lead, head)
                except AssertionError:
                    s = rh.journal()
                    print("STEP FAILED; actions of the Task:", [(a["stage"], a["status"], a.get("disposition"), a.get("head", "")[:8]) for a in s["actions"].values() if a["issue"] == ISSUE])
                    print("stages so far:", seen, stages)
                    log = (rh.root / "broker.err").read_text().splitlines()
                    print("broker log tail:\n" + "\n".join(log[-14:]))
                    print("broker log, thread lines:\n" + "\n".join(l[:400] for l in log if "thread" in l.lower() or "resolve" in l.lower()))
                    print("stub writes:", [w for w in rh.gh.writes()][-12:])
                    raise
                if what:
                    stages.append((round(time.time() - started), what, head[:8]))
                    print("lead asked for", what, "->", stage(rh.journal()), flush=True)
            if stage(s) in ("ready", "train", "merged"):
                break
            if stage(s) == "complete" and delivered_at is None:
                delivered_at = time.time()
            idle = idle + 1 if stage(s) == "complete" and not now[1] else 0
            if idle == 20 and not job_started:                                  # the half hour strikes: the schedule's own start of the review job
                job_started = True
                from kit.runtime.config import private_configuration
                from kit.runtime.job_cli import collect_now
                import datetime as dt
                with patch.dict(os.environ, rh.env):
                    rows = collect_now(private_configuration(rh.config), rh.store, dt.datetime.now(dt.timezone.utc), "completed-work-review")
                self.assertEqual((rows[0]["started"], rows[0]["issues"]), (True, [ISSUE]), rows)
                job_at = time.time()
                idle = 0
            if job_started and ready_at is None and any(w[0] == "MUTATION" and w[2].get("variables", {}).get("option") == READY for w in rh.gh.writes()):
                ready_at = time.time()
                counts = rh.passes(job_at, ready_at)
                review = next(a for a in rh.journal()["actions"].values() if a["stage"] == "delivery-review")
                reserved = rh.seen[review["id"]]["reserved"]
                for name, begin, end in (("review job started -> reviewer reserved", job_at, reserved), ("reviewer settled -> Ready written", worker.settled_at, ready_at)):
                    counts = rh.passes(begin, end)
                    self.hand.rows.append((name, end - begin, counts.get("tick", 0), counts, rh.lane_runs(begin, end)))
                break
            time.sleep(1)
        print("stages after publish:", seen)
        print("turns the relaunched architect asked for:", stages)
        print("broker log tail:\n" + "\n".join((rh.root / "broker.err").read_text().splitlines()[-14:]))
        # -- what the run did, stage by stage ---------------------------------------------------------------------------------
        self.assertIsNotNone(ready_at, "the delivery review did not set Ready")
        writes = rh.gh.writes()
        def count(kind, needle=""):
            return len([w for w in writes if w[0] == kind and needle in str(w[1]) + str(w[2])])
        self.assertEqual(count("PR CREATE"), 1)                                   # one pull request, opened through the real open-pr script
        self.assertGreaterEqual(count("POST", "requested_reviewers"), 2)         # the code review asked for the first head and again for the correction
        self.assertEqual(count("MUTATION", "resolveReviewThread"), 1)            # the one comment resolved once, after its correction
        self.assertEqual(len(rh.reviews), 2)                            # the automated reviewer read two heads
        verdicts = [w for w in writes if w[0] == "ISSUE COMMENT"]
        self.assertEqual(len(verdicts), 1)
        self.assertIn("verdict=Ready", verdicts[0][2]["body"])                    # the delivery verdict marker, on the published head
        status = [w[2]["variables"]["option"] for w in writes if w[0] == "MUTATION" and "updateProjectV2ItemFieldValue" in str(w[2])]
        self.assertEqual(status[-1], READY)
        states = [row[1] for row in seen]
        for expected in ("development", "completion", "publish-task-pr", "verify-task-completion", "complete"):
            self.assertIn(expected, states)
        # -- the owner's bar: a process-owned hand-off needs one broker pass, and under a minute ------------------------------
        # Known slow, reported with the constant that paces each: the start waits two 15 s lane passes (task_publication.py:1474); the
        # published verdict waits on the review service's retry and poll back-offs (scheduled_review.py:247, :291). Each is bounded loosely.
        slow = {"plan review -> task started": 120, "reviewer settled -> Ready written": 400,
                "review job started -> reviewer reserved": 180}
        for name, seconds, ticks, counts, runs in self.hand.rows:
            if name in slow:
                self.assertLess(seconds, slow[name], name)
            else:
                self.assertLess(seconds, 60, "%s took %.1f s" % (name, seconds))



class Schedule(unittest.TestCase):
    @unittest.expectedFailure
    def test_a_delivered_task_waits_no_longer_than_a_minute_for_its_delivery_review(self):
        """DEFECT (reported): the delivery review is launched only by the completed-work-review job, which the schedule starts at
        minutes [0, 30] (.process/config.json, "completed-work-review"): a delivered Task waits up to 30 minutes for its review."""
        config = json.loads((SOURCE / "config.json").read_text())
        minutes = sorted(config["schedules"]["jobs"]["completed-work-review"]["minutes"])
        gaps = [(b - a) % 60 or 60 for a, b in zip(minutes, minutes[1:] + minutes[:1])]
        self.assertLessEqual(max(gaps), 1, "the longest wait for the next slot is %d minutes" % max(gaps))


if __name__ == "__main__":
    unittest.main()
