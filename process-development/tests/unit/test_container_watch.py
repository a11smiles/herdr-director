"""A worker container that no longer exists ends its turn in the next pass; a missing verdict is no review receipt."""
import copy
import json
import subprocess
import unittest

from kit.runtime import broker, container_watch, dispatch
from kit.runtime.journal import Conflict

LEAD, OWN, REVIEW = "1" * 64, "2" * 64, "3" * 64


class Store:
    def __init__(self, state):
        self.state, self.tip = state, 0

    def read(self):
        return self.tip, copy.deepcopy(self.state)

    def append(self, tip, state):
        if tip != self.tip:
            raise Conflict("changed")
        self.state, self.tip = copy.deepcopy(state), self.tip + 1


def journal():
    def row(key, stage, **more):
        return dict(dict(id=key, issue=7, stage=stage, status="acknowledged", epoch=1, terminal="t" + key[0], reservedAt=100,
                         sendClaimedAt=100, transport="send-claimed", ordinal=1), **more)
    return dict(project="o/r", epoch=1, owner=dict(machine="m", terminal="t0"), issueTeams={"7": LEAD},
                tasks={"7": dict(stage="plan", active=REVIEW, slotEpoch=1)},
                stages={"7/issue-team": [LEAD], "7/refinement": [OWN], "7/plan": [REVIEW]},
                actions={LEAD: row(LEAD, "issue-team"),
                         OWN: row(OWN, "refinement", status="launched", terminal="t1",
                                  architectRequest=dict(selfStage="refinement", lead=LEAD)),
                         REVIEW: row(REVIEW, "plan", plan="p")})


class Docker:
    """`docker ps` as the watch asks it: a list of receipts, or no answer."""

    def __init__(self, answer):
        self.answer, self.asked = answer, 0

    def __call__(self, argv, **how):
        self.asked += 1
        if self.answer is None:
            raise subprocess.TimeoutExpired(argv, how.get("timeout"))
        return subprocess.CompletedProcess(argv, 0, "\n".join(self.answer) + "\n", "")


class ContainerWatch(unittest.TestCase):
    def passes(self, store, answers, memory=None):
        memory, said, closed = {} if memory is None else memory, [], []
        cfg = dict(project="o/r", machine="m", checkoutRoot="/nonexistent")
        results = [container_watch.sweep(cfg, store, memory, clock=lambda: 1000 + 60 * n, run=Docker(answer), out=said.append,
                                         start=lambda *a, **k: None, platform="linux", hc=lambda *a, **k: subprocess.CompletedProcess(a, 0, '{"terminals":[]}', ""),
                                         close=lambda cfg, state, row: closed.append(row["id"]))
                   for n, answer in enumerate(answers)]
        return results, said, closed

    def test_docker_down_ends_nothing_and_back_empty_ends_lead_and_turns_in_the_second_pass(self):
        store = Store(journal())
        results, said, closed = self.passes(store, [[LEAD, REVIEW], None, None, [], []])
        self.assertEqual(results, [True, False, False, True, True])
        actions = store.state["actions"]
        self.assertEqual([(actions[key]["status"], actions[key]["disposition"]) for key in (LEAD, OWN, REVIEW)],
                         [("settled", "interrupted")] * 3)
        self.assertTrue(dispatch.uncounted(actions[OWN]))                       # the lead's own stage took no turn
        self.assertEqual(actions[REVIEW]["idleClosed"]["toolOutage"], True)     # the review's turn is given back
        self.assertEqual(dispatch.review_receipts(store.state, 7, "plan"), [])
        self.assertIsNone(store.state["tasks"]["7"]["active"])
        self.assertNotIn("seatYields", store.state["tasks"]["7"])               # no yield is counted and no rest follows
        self.assertEqual(sorted(closed), [LEAD, REVIEW])
        self.assertEqual(sum("does not answer" in line for line in said), 1)

    def test_a_developer_whose_container_is_gone_is_settled_in_that_pass_and_never_only_said_to_be(self):
        dev, kept, held = "4" * 64, "5" * 64, "6" * 64
        state = journal()
        turn = lambda key, issue, **more: dict(dict(id=key, issue=issue, stage="development", status="acknowledged", epoch=1,
                                                    terminal="t" + key[0], reservedAt=100, sendClaimedAt=100, ordinal=1), **more)
        # #8's developer, #9's which the idle rule had closed without settling it, and #10's which waits on a scope decision
        state["actions"].update({dev: turn(dev, 8), kept: turn(kept, 9, idleClosed=dict(terminal="t5", reminders=2, at=500, toolOutage=False)),
                                 held: turn(held, 10, scopeRefusal=dict(files=["a.ts"]))})
        state["tasks"].update({"8": dict(stage="development", active=dev, slotEpoch=1),
                               "9": dict(stage="development", active=kept, slotEpoch=1, slotWait=600),
                               "10": dict(stage="development", active=held, slotEpoch=1)})
        store = Store(state)
        _, said, _ = self.passes(store, [[LEAD, REVIEW, dev, kept, held], [LEAD, REVIEW], [LEAD, REVIEW]])
        rows, tasks = store.state["actions"], store.state["tasks"]
        for key, issue in ((dev, "8"), (kept, "9")):
            self.assertEqual((rows[key]["status"], rows[key]["disposition"], rows[key]["idleClosed"]["containerGone"]),
                             ("settled", "interrupted", True))
            self.assertEqual((tasks[issue]["stage"], tasks[issue]["active"], tasks[issue]["interruptedWorker"]),
                             ("recover-development", None, key))
            self.assertTrue(store.state["workerRefills"][key]["finished"])
            self.assertTrue(rows[key]["idleClosed"]["toolOutage"])                     # the turn is not counted
        self.assertEqual((rows[held]["status"], tasks["10"]["active"]), ("acknowledged", held))
        ended = [line for line in said if "container no longer exists" in line]
        self.assertEqual(len(ended), 2)
        self.assertFalse(any(held[:12] in line for line in ended))

    def test_a_live_container_a_young_launch_and_a_single_miss_end_nothing(self):
        state = journal()
        state["actions"][REVIEW]["sendClaimedAt"] = 990                         # launched ten seconds before the first pass
        store = Store(state)
        self.passes(store, [[LEAD], [LEAD]])
        self.assertEqual({row["status"] for row in store.state["actions"].values()}, {"acknowledged", "launched"})
        store = Store(journal())
        self.passes(store, [[LEAD, REVIEW], [], [LEAD, REVIEW], []])            # seen gone once, then there again
        self.assertEqual({row["status"] for row in store.state["actions"].values()}, {"acknowledged", "launched"})
        store = Store(journal())
        self.passes(store, [[], [], [], []])                                    # never seen running: never judged gone
        self.assertEqual({row["status"] for row in store.state["actions"].values()}, {"acknowledged", "launched"})

    def test_a_review_that_ended_without_a_verdict_is_no_receipt_of_its_plan(self):
        state = journal()
        state["actions"][REVIEW].update(status="settled", disposition="referred-to-owner", missingVerdict=dict(exitCode=1))
        self.assertFalse(broker.plan_reviewed(state, 7, "p"))
        state["actions"][REVIEW]["finding"] = "f"                               # a verdict that was recorded stands
        self.assertTrue(broker.plan_reviewed(state, 7, "p"))


class Down(unittest.TestCase):
    """Docker Desktop was not running after a restart: the broker started it and, past ten minutes, told the owner."""

    def run_passes(self, minutes, answers=None, app="/Applications", terminals=()):
        store, memory, said, calls = Store(journal()), {}, [], []
        cfg = dict(project="o/r", machine="m", installedHerdr="/home/.config/herdr-app")

        def hc(argv, **how):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, json.dumps(dict(terminals=list(terminals))), "")

        def start(argv, **how):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, "", "")
        for n, minute in enumerate(minutes):
            container_watch.sweep(cfg, store, memory, clock=lambda: 1000 + 60 * minute, run=Docker(answers[n] if answers else None),
                                  out=said.append, start=start, platform="darwin", app=app, hc=hc)
        return said, calls

    def test_docker_is_started_every_five_minutes_and_never_when_it_is_not_installed(self):
        said, calls = self.run_passes(range(0, 12), app="/")
        self.assertEqual([c for c in calls if c[0] == "open"], [["open", "-g", "-a", "Docker"]] * 3)
        self.assertEqual([line for line in said if "started Docker Desktop" in line],
                         [f"Docker does not answer: started Docker Desktop, attempt {n}" for n in (1, 2, 3)])
        said, calls = self.run_passes(range(0, 12), app="/nonexistent/Docker.app")
        self.assertEqual([c for c in calls if c[0] == "open"], [])

    def test_the_owner_is_told_once_after_ten_minutes_and_the_alert_goes_when_docker_answers(self):
        said, calls = self.run_passes(range(0, 14), app="/")
        asks = [c for c in calls if c[:2] == ["hc", "run"]]
        self.assertEqual(len(asks), 1)
        self.assertIn("ask-docker-down", asks[0])
        self.assertEqual(sum("the owner is told" in line for line in said), 1)
        up = dict(name="ask-docker-down", state="live", address="t9")
        said, calls = self.run_passes([0, 1, 2], answers=[None, [], []], app="/", terminals=[up])
        self.assertEqual([c for c in calls if c[:2] in (["hc", "kill"], ["hc", "rm"])], [["hc", "kill", "t9"], ["hc", "rm", "t9"]])
        self.assertIn("Docker answers again", said)


if __name__ == "__main__":
    unittest.main()
