import copy
import json
import unittest
from unittest.mock import Mock, patch

from kit.runtime import promotion
from kit.runtime.dispatch import Refused
from kit.runtime.journal import Conflict
from kit.runtime.promotion import observe_train, read_record, reconcile_train, stamp_promotion
from test_effects import MemoryStore

HEAD = "a" * 40
BASE = "b" * 40
MERGE = "c" * 40
SLUG = "example/repo"
SLOT = SLUG + "/train-promotion/2026-12-02T14:00:00+00:00"
BRANCH = "train/2026-12-02-1400"


from launched import past_interpreter  # noqa: E402


def binding():
    return dict(slug=SLUG, branch="main", root="/r",
                project=dict(train=dict(timeZone="UTC", promotions=["14:00"], branchPrefix="train/")))


def pr(number=17, *, state="OPEN", merged=False, head=HEAD, repo=SLUG, base="main", branch=BRANCH, merge=None, id=None,
       body="description"):
    return dict(id=f"PR{number}" if id is None else id, number=number, state=state, merged=merged, headRefOid=head, baseRefName=base,
                headRefName=branch, headRepository=dict(nameWithOwner=repo), mergeCommit=dict(oid=merge) if merge else None,
                body=body)


def page(nodes, *, total=None, more=False, cursor=None, slug=SLUG, default="main", target=BASE, errors=None):
    reply = dict(data=dict(repository=dict(nameWithOwner=slug, defaultBranchRef=dict(name=default, target=dict(oid=target)),
                                           pullRequests=dict(totalCount=len(nodes) if total is None else total,
                                                             pageInfo=dict(hasNextPage=more, endCursor=cursor), nodes=nodes))))
    return dict(reply, errors=errors) if errors else reply


class ObserveTrainTests(unittest.TestCase):
    def test_open_and_inventory_edge_cases_are_observed_or_refused(self):
        found = observe_train(binding(), SLOT, read=Mock(return_value=page([pr(), pr(9, repo="fork/x", id="F")])))
        self.assertEqual(found["train"]["base"], BASE)
        self.assertEqual(len(found["train"]["body"]), 64)
        self.assertEqual(observe_train(binding(), SLOT, read=Mock(return_value=page([]))), dict(branch=BRANCH, train=None))
        merged = pr(state="MERGED", merged=True, merge=MERGE)
        self.assertEqual(observe_train(binding(), SLOT, read=Mock(return_value=page([merged])))["train"]["merge"], MERGE)
        cases = {
            "other project": (SLUG.replace("example", "other") + "/train-promotion/2026-12-02T14:00:00+00:00",
                              page([]), "another project"),
            "naive instant": (SLUG + "/train-promotion/2026-12-02T14:00:00", page([]), "identify an instant"),
            "not a whole minute": (SLUG + "/train-promotion/2026-12-02T15:00:07+00:00", page([]), "whole minute"),
            "api errors": (SLOT, page([], errors=[1]), "partial promotion"),
            "other repository": (SLOT, page([], slug="other/repo"), "another repository"),
            "duplicate": (SLOT, page([pr(), pr(18, id="PR17")]), "duplicate or missing"),
            "missing id": (SLOT, page([pr(id="")]), "duplicate or missing"),
            "wrong base": (SLOT, page([pr(base="dev")]), "invalid train PR evidence"),
            "wrong branch": (SLOT, page([pr(branch="other")]), "invalid train PR evidence"),
            "state mismatch": (SLOT, page([pr(state="MERGED", merged=False)]), "invalid train PR evidence"),
            "bad head": (SLOT, page([pr(head="zz")]), "invalid train PR evidence"),
            "bad number": (SLOT, page([pr(number=0)]), "invalid train PR evidence"),
            "no merge commit": (SLOT, page([pr(state="MERGED", merged=True)]), "missing train merge commit"),
            "default moved": (SLOT, page([pr()], default="dev"), "default branch identity"),
            "bad default oid": (SLOT, page([pr()], target="zz"), "default branch identity"),
            "two trains": (SLOT, page([pr(), pr(18)]), "ambiguous"),
            "partial": (SLOT, page([pr()], total=3), "incomplete or ambiguous"),
            "no cursor": (SLOT, page([pr()], total=2, more=True), "incomplete train inventory"),
        }
        for name, (slot, reply, message) in cases.items():
            with self.subTest(name), self.assertRaisesRegex(Refused, message):
                observe_train(binding(), slot, read=Mock(return_value=reply))
        with self.assertRaisesRegex(Refused, "train inventory changed"):
            observe_train(binding(), SLOT, read=Mock(side_effect=[page([pr()], total=2, more=True, cursor="c"),
                                                                  page([pr(18, id="P2")], total=3)]))
        with self.assertRaisesRegex(Refused, "incomplete train inventory"):
            observe_train(binding(), SLOT, read=Mock(side_effect=[page([pr()], total=2, more=True, cursor="c"),
                                                                  page([pr(18, id="P2")], total=2, more=True, cursor="c")]))


class ReconcileTests(unittest.TestCase):
    observation = dict(branch=BRANCH, train=dict(pr=17, head=HEAD, merge=MERGE))

    def reconcile(self, observation=None, *, clone=0, reconcile=None):
        report = dict(pr=17, train=BRANCH, exit=0, verified_merge=MERGE, left=[], verified_tasks=[])
        calls = []
        def run(args, **kw):
            calls.append((args, kw))
            if args[0] == "gh":
                return Mock(returncode=clone)
            return Mock(returncode=0 if reconcile is None else reconcile[0],
                        stdout=json.dumps(report | (reconcile[1] if reconcile else {})))
        with patch.object(promotion.subprocess, "run", run):
            try:
                return promotion.reconcile_train(binding(), observation or self.observation, 5), calls
            except Refused as error:
                return error, calls

    def test_a_merged_train_is_reconciled_from_a_private_clone_and_the_receipt_must_match_it(self):
        result, calls = self.reconcile()
        self.assertEqual(result["verified_merge"], MERGE)
        clone, command = calls
        self.assertEqual(clone[0][:3], ["gh", "repo", "clone"])
        self.assertEqual((clone[1]["pass_fds"], command[1]["pass_fds"]), ((5,), (5,)))
        self.assertEqual(past_interpreter(command[0])[1:], ["17", "--json", "--reconcile-only"])
        self.assertNotEqual(str(command[1]["cwd"]), "/r")
        for observation, message in ((dict(branch=BRANCH, train=None), "expected a merged train"),
                                     (dict(branch=BRANCH, train=dict(pr=17, head=HEAD, merge=None)), "expected a merged train")):
            self.assertIn(message, str(self.reconcile(observation)[0]))
        self.assertIn("verification checkout", str(self.reconcile(clone=1)[0]))
        self.assertIn("incomplete (exit 3)", str(self.reconcile(reconcile=(3, {}))[0]))
        for change in (dict(pr=9), dict(train="other"), dict(exit=1), dict(verified_merge="d" * 40), dict(left=[1]),
                       dict(verified_tasks="x")):
            with self.subTest(change):
                self.assertIn("incomplete promotion reconciliation receipt", str(self.reconcile(reconcile=(0, change))[0]))


class ReadRecordTests(unittest.TestCase):
    def test_the_train_record_is_read_only_while_the_description_stays_the_one_observed(self):
        train = dict(pr=17, body="d" * 64)
        def run(code, stderr, stdout="{}"):
            return Mock(returncode=code, stderr=stderr, stdout=stdout)
        proof = "train record: description sha256 " + "d" * 64 + ";"
        with patch.object(promotion.subprocess, "run", return_value=run(0, proof, '{"train": "t"}')) as call:
            self.assertEqual(read_record(binding(), train), dict(train="t"))
            self.assertEqual(past_interpreter(call.call_args.args[0])[1:], ["read", "17", "--json"])
            self.assertEqual(call.call_args.kwargs["env"]["PROCESS_PROJECT_ROOT"], "/r")
        with patch.object(promotion.subprocess, "run", return_value=run(2, "")), self.assertRaisesRegex(Refused, "exit 2"):
            read_record(binding(), train)
        for stderr in ("", "description sha256 " + "e" * 64 + ";"):
            with patch.object(promotion.subprocess, "run", return_value=run(0, stderr)), \
                    self.assertRaisesRegex(Refused, "description changed"):
                read_record(binding(), train)


class StampPromotionTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.store.state.update(owner=dict(machine="local"), project=SLUG)
        self.store.state["jobs"] = {SLOT: dict(job="train-promotion", state="reserved", epoch=1, next="verify-promotion-gates")}
        self.open = dict(branch=BRANCH, train=dict(pr=17, head=HEAD, base=BASE, merge=None, body="d" * 64))
        self.merged = dict(branch=BRANCH, train=dict(pr=17, head=HEAD, merge=MERGE))

    def stamp(self, observation=None, report=None, preparation=None, epoch=1, machine="local"):
        return stamp_promotion(self.store, machine, epoch, SLOT, observation or self.open, report, preparation)

    def test_a_receipt_is_bound_to_its_owner_slot_and_the_train_observed_before(self):
        with self.assertRaisesRegex(Refused, "does not match the observed train"):
            self.stamp(report=dict(verified_tasks=[]))
        with self.assertRaisesRegex(Refused, "epoch"):
            self.stamp(epoch=2)
        with self.assertRaisesRegex(Refused, "ownership changed"):
            self.stamp(machine="other")
        self.store.state["jobs"][SLOT]["job"] = "train-build"
        with self.assertRaisesRegex(Refused, "wrong promotion slot"):
            self.stamp()
        self.store.state["jobs"][SLOT]["job"] = "train-promotion"
        first = self.stamp()
        self.assertEqual((first["next"], first["promotion"]), ("verify-promotion-gates", self.open))
        tip = self.store.tip
        self.assertEqual(self.stamp(), self.store.state["jobs"][SLOT])
        self.assertEqual(self.store.tip, tip)
        with self.assertRaisesRegex(Refused, "missing or replaced"):
            self.stamp(dict(branch=BRANCH, train=None))
        with self.assertRaisesRegex(Refused, "missing or replaced"):
            self.stamp(dict(branch=BRANCH, train=dict(self.open["train"], pr=99)))
        done = self.stamp(self.merged, dict(verified_tasks=[]))
        self.assertEqual(done["state"], "complete")
        self.assertNotIn("next", done)
        self.assertEqual(len(done["receipt"]), 64)
        again = self.stamp(self.merged, dict(verified_tasks=[]))
        self.assertEqual(again["receipt"], done["receipt"])
        self.store.state["jobs"][SLOT].update(state="reserved")
        self.store.state["tasks"] = {"5": dict(artifact="a1", launchAdmission=dict(hotFiles=["f"], writeFiles=["f"]))}
        self.store.state["actions"]["a1"] = dict(head="e" * 40)
        with self.assertRaisesRegex(Refused, "differs from the claimed task"):
            self.stamp(self.merged, dict(verified_tasks=[dict(issue=5, changes=[dict(head=HEAD)])]))
        self.store.state["tasks"]["5"]["publication"] = dict(pr=9, head="d" * 40)  # another head published: still refused
        with self.assertRaisesRegex(Refused, "differs from the claimed task"):
            self.stamp(self.merged, dict(verified_tasks=[dict(issue=5, changes=[dict(head=HEAD)])]))
        self.stamp(self.merged, dict(verified_tasks=[dict(issue=6, changes=[])]))
        self.store.state["jobs"][SLOT].update(state="reserved")
        self.store.state["tasks"]["5"]["publication"] = dict(pr=9, head=HEAD)  # the process published the merged head later
        self.assertEqual(self.stamp(self.merged, dict(verified_tasks=[dict(issue=5, changes=[dict(head=HEAD)])]))["state"], "complete")

    def test_preparations_advance_the_record_and_terminal_outcomes_complete_the_slot(self):
        matrix = dict(input="m1", exit=1, rows={"a": "FAIL"})
        record = self.stamp(preparation=dict(next="compare-matrix-baseline", matrix=matrix, baseline=dict(verdict="blocked")))
        self.assertEqual((record["next"], record["matrices"]["m1"], record["baselines"]["m1"]),
                         ("compare-matrix-baseline", matrix, dict(verdict="blocked")))
        intent = dict(publication=dict(pr=17, head=HEAD, branch=BRANCH), body=self.open["train"]["body"])
        self.store.state["jobs"][SLOT]["preparation"] = dict(next="publish-final-description", descriptionIntent=intent)
        moved = self.stamp(preparation=dict(next="review-train-provenance", publication=intent["publication"]))
        self.assertEqual(moved["publication"], intent["publication"])
        self.store.state["jobs"][SLOT]["preparation"] = dict(next="publish-final-description",
                                                             descriptionIntent=dict(intent, body="other"))
        with self.assertRaisesRegex(Refused, "differs from its confirmed publication"):
            self.stamp(preparation=dict(next="review-train-provenance", publication=intent["publication"]))
        self.store.state["jobs"][SLOT]["preparation"] = dict(next="x", publication=dict(pr=17, head=HEAD))
        rebuilt = self.stamp(preparation=dict(next="reload-rebuilt-record", metadata="meta"))
        self.assertEqual((rebuilt["metadata"], rebuilt["publication"]["pr"]), ("meta", 17))
        self.store.state["jobs"][SLOT]["preparation"] = dict(next="x", publication=dict(pr=1, head=HEAD))
        with self.assertRaisesRegex(Refused, "does not belong to the verified publication"):
            self.stamp(preparation=dict(next="reload-rebuilt-record", metadata="meta"))
        outcomes = {"empty-promotion": (dict(emptyEvidence="e1"), "empty-train", "e1"),
                    "reject-train": (dict(rejection="r1"), "rejected-train", "r1"),
                    "resolve-train-security-findings": (dict(principalReport=dict(assessment="p1")),
                                                        "assembly-security-failed", "p1")}
        for step, (extra, result, receipt) in outcomes.items():
            with self.subTest(step):
                self.store.state["jobs"][SLOT] = dict(job="train-promotion", state="reserved", epoch=1, next="x")
                done = self.stamp(preparation=dict(next=step, **extra))
                self.assertEqual((done["state"], done["result"], done["receipt"]), ("complete", result, receipt))
        class Racing(MemoryStore):
            lost = 0
            def append(inner, base, state):
                inner.lost += 1
                if inner.lost == 1:
                    raise Conflict()
                return super().append(base, state)
        racing = Racing()
        racing.state = copy.deepcopy(self.store.state)
        racing.state["jobs"][SLOT] = dict(job="train-promotion", state="reserved", epoch=1)
        stamp_promotion(racing, "local", 1, SLOT, self.open, None)
        self.assertEqual((racing.lost, racing.state["jobs"][SLOT]["next"]), (2, "verify-promotion-gates"))
        class Stuck(Racing):
            def append(inner, base, state):
                raise Conflict()
        stuck = Stuck()
        stuck.state = copy.deepcopy(racing.state)
        stuck.state["jobs"][SLOT] = dict(job="train-promotion", state="reserved", epoch=1)
        with patch("kit.runtime.journal.time.sleep"), self.assertRaisesRegex(Conflict, "the journal was busy for every try"):
            stamp_promotion(stuck, "local", 1, SLOT, self.open, None)


class ReopenRejectedTests(unittest.TestCase):
    def setUp(self):
        from kit.runtime.promotion import reopen_rejected
        self.reopen = reopen_rejected
        self.store = MemoryStore()
        self.store.state.update(owner=dict(machine="local"), project=SLUG, epoch=4)
        self.open = dict(branch=BRANCH, train=dict(pr=17, head=HEAD, base=BASE, merge=None, body="d" * 64))
        self.job = dict(job="train-promotion", state="complete", epoch=1, next="reject-train", result="rejected-train",
                        receipt="r1", preparation=dict(next="reject-train"), promotion=self.open, matrices=dict(m=1))
        self.store.state["jobs"] = {SLOT: self.job}
        self.observe = Mock(return_value=self.open)

    def run_at(self, now=10_000, machine="local"):
        return self.reopen(self.store, machine, dict(slug=SLUG), self.observe, clock=lambda: now)

    def test_the_latest_rejected_slot_runs_again_after_its_cool_off_at_most_three_times(self):
        self.assertEqual(self.run_at(), SLOT)
        job = self.store.state["jobs"][SLOT]
        self.assertEqual((job["state"], job["next"], job["rejectionRetries"], job["rejections"], job["epoch"], job["matrices"]),
                         ("reserved", "verify-promotion-gates", 1, ["r1"], 4, dict(m=1)))
        self.assertFalse({"result", "receipt", "preparation", "rejectedAt"} & set(job))
        self.assertIsNone(self.run_at())
        for count, receipt in ((2, "r2"), (3, "r3")):
            self.store.state["jobs"][SLOT].update(state="complete", result="rejected-train", receipt=receipt, rejectedAt=10_000)
            self.assertIsNone(self.run_at(now=10_000 + 1799))
            self.assertEqual(self.run_at(now=10_000 + 1800), SLOT)
            job = self.store.state["jobs"][SLOT]
            self.assertEqual((job["rejectionRetries"], job["rejections"][-1]), (count, receipt))
        self.store.state["jobs"][SLOT].update(state="complete", result="rejected-train", receipt="r4", rejectedAt=0)
        self.assertIsNone(self.run_at())
        self.assertEqual(self.store.state["jobs"][SLOT]["state"], "complete")

    def test_a_followed_slot_a_closed_or_merged_train_and_another_owner_stay_rejected(self):
        later = SLOT.replace("T14:00", "T20:00")
        self.store.state["jobs"][later] = dict(job="train-promotion", state="reserved", epoch=4)
        self.assertIsNone(self.run_at())
        self.observe.assert_not_called()
        del self.store.state["jobs"][later]
        for train in (None, dict(pr=17, head=HEAD, merge=MERGE), dict(self.open["train"], pr=18)):
            self.observe.return_value = dict(branch=BRANCH, train=train)
            self.assertIsNone(self.run_at())
        self.observe.return_value = self.open
        self.assertIsNone(self.run_at(machine="elsewhere"))
        self.assertEqual(self.store.state["jobs"][SLOT]["state"], "complete")
        self.store.state["jobs"] = {}
        self.assertIsNone(self.run_at())


if __name__ == "__main__":
    unittest.main()
