"""The process's own validator update pull request is assessed and reviewed by a journal job, like any process change."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from kit.runtime import coaching_metadata, hosted_validator, task_security, validator_job, validator_threads
from kit.runtime.authority import canonical
from kit.runtime.broker import CapacityFull
from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes
from test_effects import MemoryStore
from test_validator_update import Hosted, kit_files

HEAD, OTHER = "a" * 40, "b" * 40
SLOT = "o/r/validator-update/50/" + HEAD
ACTOR = dict(id="architect-docs", role="architect", model="docs", harness="Codex")
PROSE = "Lane: High\nHead: " + HEAD + "\n\nProcess validator update.\n"


def block():
    meta = dict(agents=[], assessments=dict(risk=dict(level="unknown", assessor=None, domains=["ci-cd"], securityReview="completed"),
                                            confidence=dict(level="unknown", assessor=None, basis=[], limitations=[])))
    return "<!-- pr-metadata:\n" + json.dumps(meta) + "\n-->"


class Host:
    """A fake GitHub holding one open update pull request."""
    def __init__(self, head=HEAD, body=PROSE):
        self.pr = dict(number=50, head=dict(ref="process/validator-abc", sha=head, repo=dict(full_name="o/r")),
                       user=dict(login="writer"), body=body)

    def read(self, args):
        if args == ["api", "user"]:
            return dict(login="writer", id=7)
        return [self.pr] if self.pr else []


def journal():
    store = MemoryStore()
    store.state["project"], store.state["owner"] = "o/r", dict(machine="m", terminal="t")
    return store


def binding(on=True):
    return dict(slug="o/r", branch="main", root="/nowhere",
                project=dict(hostedValidator=dict(processUpdates=True)) if on else dict())


class Ensure(unittest.TestCase):
    cfg = dict(machine="m")

    def jobs(self, store):
        return {slot: job for slot, job in store.state["jobs"].items() if job["job"] == "validator-update"}

    def test_a_bare_open_pull_request_gets_one_job_and_an_unchanged_head_is_never_given_another(self):
        store, host, seen = journal(), Host(), {}
        self.assertEqual(validator_job.ensure(self.cfg, store, binding(), seen, read=host.read, clock=lambda: 10), SLOT)
        job = self.jobs(store)[SLOT]
        self.assertEqual((job["state"], job["published"], job["lane"]), ("checking-publication", dict(pr=50, head=HEAD), "High"))
        self.assertEqual(seen["jobPhase"]["phase"], "reviewing")
        tip = store.tip
        validator_job.ensure(self.cfg, store, binding(), seen, read=host.read, clock=lambda: 10_000)
        self.assertEqual((store.tip, len(self.jobs(store))), (tip, 1))

    def test_a_new_head_supersedes_the_old_job_and_a_closed_pull_request_closes_it(self):
        store, host, seen = journal(), Host(), {}
        validator_job.ensure(self.cfg, store, binding(), seen, read=host.read, clock=lambda: 10)
        host.pr["head"]["sha"] = OTHER
        validator_job.ensure(self.cfg, store, binding(), seen, read=host.read, clock=lambda: 1000)
        rows = self.jobs(store)
        self.assertEqual((rows[SLOT]["state"], rows[SLOT]["result"], rows["o/r/validator-update/50/" + OTHER]["state"]),
                         ("complete", "superseded", "checking-publication"))
        host.pr = None
        validator_job.ensure(self.cfg, store, binding(), seen, read=host.read, clock=lambda: 2000)
        self.assertEqual({row["result"] for row in self.jobs(store).values() if row["state"] == "complete"},
                         {"superseded", "closed"})
        self.assertNotIn("jobPhase", seen)

    def test_a_project_without_the_setting_does_nothing_and_reads_nothing(self):
        store, seen = journal(), {}
        before = (store.tip, json.dumps(store.state, sort_keys=True))
        self.assertIsNone(validator_job.ensure(self.cfg, store, binding(False), seen,
                                               read=lambda args: self.fail("no host read without the setting")))
        self.assertEqual((store.tip, json.dumps(store.state, sort_keys=True), seen), (*before, {}))


class Advance(unittest.TestCase):
    """The job's turns with the pull request, the reviews and the architect faked."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cfg = dict(machine="m", project="o/r", worktree=folder.name, witness=str(Path(folder.name) / "head"))
        self.archive = Path(self.cfg["witness"]).with_suffix(".coaching-evidence")
        self.store, self.now, self.said, self.calls = journal(), [1000], [], []
        self.store.state["jobs"] = {SLOT: dict(job="validator-update", slot=SLOT, state="checking-publication", epoch=1,
                                               published=dict(pr=50, head=HEAD), lane="High", tries={})}
        self.body = PROSE
        self.observed = dict(current=True, valid=True, malformed=False, validationReport="",
                             evidence=dict(risk=dict(floor="R2", securityReview="completed",
                                                     intermediate=dict(verdict="passed")),
                                           confidence=dict(ceiling="C2"), lane=dict(value="High")))
        self.director = SimpleNamespace(cfg=self.cfg, store=self.store, broker=SimpleNamespace(capacity=None))

    def job(self):
        return self.store.read()[1]["jobs"][SLOT]

    def pull(self, *args, **kwargs):
        return dict(pr=50, head=HEAD, state="OPEN", base="main", baseOid="c" * 40, body=self.body, unresolved=[])

    def run_pass(self, security=None, launch=None):
        """One pass of the job as a restarted broker would make it: nothing is remembered but the journal."""
        def refresh(source, pr, head, **flags):
            self.calls.append(("refresh", flags))
            if "<!-- pr-metadata:" not in self.body:
                self.body += "\n" + block()

        def describe(binding, pr, text):
            self.calls.append(("describe",))
            self.body = text
        with patch("kit.runtime.pull_review.inspect_pull", self.pull), \
                patch("kit.runtime.pull_review.review_checkout") as checkout, \
                patch("kit.runtime.pull_review._read_metadata", lambda source, pr, head: dict(self.observed)), \
                patch("kit.runtime.pull_review.refresh_attribution", refresh), \
                patch("kit.runtime.pull_review.review_patch", lambda *a: dict(sha256=save_bytes(self.archive, b"diff"))), \
                patch("kit.runtime.train_source.git", lambda *a: "c" * 40), \
                patch("kit.runtime.config.project_binding",
                      lambda worktree: dict(slug="o/r", branch="main", root=worktree, project={})), \
                patch("kit.runtime.reviewer_launch.run_task_security", security or (lambda *a, **k: {})) as run, \
                patch("kit.runtime.coaching_metadata.launch_metadata", launch or (lambda *a, **k: None)), \
                patch("kit.runtime.task_publication.update_description", describe):
            checkout.return_value.__enter__.return_value = dict(root=self.cfg["worktree"])
            validator_job.advance(self.director, SLOT, lambda: True, clock=lambda: self.now[0], say=self.said.append)
            return run

    def security(self, verdict="pass"):
        def run(cfg, store, capacity, enabled, binding, state, issue, storage, fence, **kwargs):
            self.calls.append(("security", kwargs))
            return dict(securityReview=dict(action="s", head=HEAD, base="c" * 40, verdict=verdict, review="r1", issue=None))
        return run

    def test_a_bare_pull_request_is_given_its_block_reviewed_assessed_and_the_block_written_into_the_description(self):
        self.run_pass(security=self.security())
        self.assertEqual(self.calls[0], ("refresh", dict(derived_domains=True)))
        self.assertIn("<!-- pr-metadata:", self.body)
        self.assertEqual(self.calls[1][1], dict(coaching_slot=SLOT, job_kind="validator-update", turn_limit=2))
        self.assertEqual(self.job()["securityReview"]["verdict"], "pass")
        launched = []
        self.run_pass(launch=lambda *a, **k: launched.append(k))
        self.assertEqual(self.job()["tries"], {}, self.said)
        self.assertEqual(launched, [dict(kind="validator-update", limit=2)])
        # The architect settles; the process writes the assessed block, keeping the Lane and Head lines and the prose.
        packet = dict(slot=SLOT, pr=50, head=HEAD, body=self.body, actor=ACTOR, evidence=self.observed["evidence"])
        report = dict(pr=50, head=HEAD, risk="R2", confidence="C2", rationale="Copies of the kit's own validators.",
                      limitations=["no tests exercise the hosted copies"])
        self.store.state["actions"]["m1"] = dict(id="m1", status="settled", disposition="approved", inputHead=HEAD, pr=50,
                                                 cause=SLOT, evidence=save_bytes(self.archive, canonical(packet)),
                                                 assessment=save_bytes(self.archive, canonical(report)))
        self.store.state["jobs"][SLOT]["metadataAction"] = "m1"
        self.run_pass()
        self.assertIn(("describe",), self.calls)
        for line in ("Lane: High", "Head: " + HEAD, "Process validator update."):
            self.assertIn(line, self.body)
        self.assertTrue(validator_threads.assessed(self.body))
        self.run_pass()
        self.assertEqual((self.job()["state"], self.job()["result"]), ("complete", "assessed"))
        self.assertEqual(validator_job.phase(self.job()), ("untrained", None))

    def test_each_step_is_tried_twice_then_ends_in_one_process_fault_line_and_a_security_block_ends_the_job(self):
        def broken(*a, **k):
            raise Refused("reviewer unavailable")
        self.run_pass(security=broken)
        self.assertEqual((self.job()["tries"], self.job()["retryAt"]), (dict(security=1), 1300))
        self.run_pass(security=broken)
        self.assertEqual(self.job()["tries"], dict(security=1))  # inside the wait: nothing is tried
        self.now[0] = 1301
        self.run_pass(security=broken)
        job = self.job()
        self.assertEqual((job["state"], job["result"], job["faultStep"]), ("complete", "faulted", "security"))
        self.assertEqual(len(self.said), 1)
        self.assertIn("security step failed 2 times", self.said[0])
        self.run_pass(security=broken)
        self.assertEqual(len(self.said), 1)
        self.assertEqual(validator_job.phase(job), ("faulted", "security"))
        self.store.state["jobs"][SLOT].update(state="checking-publication")
        self.store.state["jobs"][SLOT].pop("result")
        self.run_pass(security=self.security("fail"))
        self.assertEqual(self.job()["result"], "blocked")

    def undelivered_turn(self, disposition, number):
        """The architect's turn `number` settled the way an interrupted, idle, refused or exhausted worker settles: with
        a disposition and the evidence it was given, and no assessment."""
        packet = dict(slot=SLOT, pr=50, head=HEAD, body=self.body, actor=ACTOR, evidence=self.observed["evidence"])
        receipt = "m%d" % number
        self.store.state["actions"][receipt] = dict(id=receipt, status="settled", disposition=disposition, inputHead=HEAD,
                                                    pr=50, cause=SLOT, stage="validator-metadata", ordinal=number,
                                                    evidence=save_bytes(self.archive, canonical(packet)))
        self.store.state["stages"].setdefault(SLOT + "/metadata", []).append(receipt)
        self.store.state["jobs"][SLOT]["metadataAction"] = receipt

    def launcher(self, launched):
        """The real launcher's bookkeeping: a turn is reserved and recorded, at most `limit` of them."""
        def launch(director, binding, slot, state, pull, observed, archive, text, fence, enabled, *, kind, limit):
            attempts = self.store.state["stages"].setdefault(SLOT + "/metadata", [])
            if len(attempts) >= limit:
                raise Refused("validator-update metadata reached its %d-turn limit" % limit)
            receipt = "m%d" % (len(attempts) + 1)
            attempts.append(receipt)
            self.store.state["actions"][receipt] = dict(id=receipt, status="reserved", stage="validator-metadata")
            self.store.state["jobs"][SLOT]["metadataAction"] = receipt
            launched.append(receipt)
        return launch

    def test_a_settled_turn_without_an_assessment_is_a_turn_that_did_not_deliver_and_a_fresh_one_is_launched(self):
        launched = []
        self.store.state["jobs"][SLOT]["securityReview"] = dict(action="s", head=HEAD, base="c" * 40, verdict="pass",
                                                                review="r1", issue=None)
        self.undelivered_turn("interrupted", 1)
        self.run_pass(launch=self.launcher(launched))
        self.assertEqual((self.job()["tries"], self.said), ({}, []))
        self.assertIsNone(self.job().get("metadataAction"))
        self.run_pass(launch=self.launcher(launched))
        self.assertEqual(launched, ["m2"])
        self.assertEqual(self.job()["metadataAction"], "m2")

    def test_when_the_turns_of_a_round_all_end_undelivered_the_fault_names_why_and_a_new_round_follows_a_growing_wait(self):
        launched = []
        launch = self.launcher(launched)
        self.store.state["jobs"][SLOT]["securityReview"] = dict(action="s", head=HEAD, base="c" * 40, verdict="pass",
                                                                review="r1", issue=None)
        self.undelivered_turn("interrupted", 1)
        self.run_pass(launch=launch)
        self.run_pass(launch=launch)
        self.assertEqual(launched, ["m2"], (self.said, self.job()["tries"]))
        self.store.state["actions"]["m2"].update(status="settled", disposition="exhausted")
        self.run_pass(launch=launch)
        self.run_pass(launch=launch)
        job = self.job()
        self.assertEqual((job["state"], launched), ("checking-publication", ["m2"]))
        self.assertEqual(len(self.said), 1)
        self.assertIn("validator update PR #50", self.said[0])
        self.assertIn("2 assessment turns ended without an assessment: interrupted, exhausted", self.said[0])
        self.assertNotIn("KeyError", self.said[0])
        self.assertEqual(job["retryAt"], 1060)
        self.now[0] = 1061
        self.run_pass(launch=launch)
        self.assertEqual(launched, ["m2", "m3"])
        self.store.state["actions"]["m3"].update(status="settled", disposition="interrupted")
        self.run_pass(launch=launch)
        self.run_pass(launch=launch)
        self.store.state["actions"]["m4"].update(status="settled", disposition="interrupted")
        self.run_pass(launch=launch)
        self.run_pass(launch=launch)
        self.assertEqual(self.job()["retryAt"], 1061 + 120)
        self.assertEqual(len(self.said), 2)

    def test_a_job_that_gave_up_on_undelivered_turns_before_this_fix_is_reopened_and_tried_again_after_a_wait(self):
        self.undelivered_turn("interrupted", 1)
        self.undelivered_turn("exhausted", 2)
        job = self.store.state["jobs"][SLOT]
        job.update(state="complete", result="faulted", faultStep="metadata", tries=dict(metadata=2), receipt="r",
                   securityReview=dict(action="s", head=HEAD, base="c" * 40, verdict="pass", review="r1", issue=None))
        validator_job.ensure(self.cfg, self.store, binding(), {}, read=Host().read, clock=lambda: self.now[0])
        reopened = self.job()
        self.assertEqual((reopened["state"], reopened["tries"]), ("checking-publication", dict(metadata=0)))
        self.assertTrue(all(key not in reopened for key in ("result", "faultStep", "receipt")))
        self.run_pass(launch=self.launcher([]))
        self.run_pass(launch=self.launcher([]))
        self.assertEqual(len(self.said), 1)
        self.assertIn("assessment turns ended without an assessment", self.said[0])
        self.assertEqual(self.job()["state"], "checking-publication")

    def test_a_stale_failure_count_of_the_metadata_step_is_zeroed_when_an_undelivered_turn_is_cleared(self):
        self.store.state["jobs"][SLOT].update(tries=dict(metadata=1), securityReview=dict(
            action="s", head=HEAD, base="c" * 40, verdict="pass", review="r1", issue=None))
        self.undelivered_turn("interrupted", 1)
        self.run_pass(launch=self.launcher([]))
        self.assertEqual(self.job()["tries"], dict(metadata=0))

    def spent_round(self, launch):
        """Two turns of one round end undelivered and the job gives the round up."""
        self.store.state["jobs"][SLOT]["securityReview"] = dict(action="s", head=HEAD, base="c" * 40, verdict="pass",
                                                                review="r1", issue=None)
        self.undelivered_turn("interrupted", 1)
        self.run_pass(launch=launch)
        self.run_pass(launch=launch)
        self.store.state["actions"]["m2"].update(status="settled", disposition="exhausted")
        self.run_pass(launch=launch)
        self.run_pass(launch=launch)

    def test_between_rounds_the_job_is_a_named_fault_on_every_reading_until_a_turn_delivers(self):
        from kit.runtime import wait_faults
        launch = self.launcher([])
        self.spent_round(launch)
        self.assertEqual(validator_job.phase(self.job()), ("faulted", "metadata"))
        found = wait_faults.faults(self.store.state, [], self.now[0], 3)
        self.assertEqual([row["kind"] for row in found], ["assessment-undelivered"])
        for word in ("validator update PR #50", "round 1", "interrupted, exhausted", "1060"):
            self.assertIn(word, found[0]["text"])
        self.assertEqual(wait_faults.faults(self.store.state, [], self.now[0] + 7200, 3)[0]["key"], found[0]["key"])
        self.now[0] = 1061
        self.run_pass(launch=launch)
        self.store.state["actions"]["m3"].update(status="settled", disposition="approved")
        self.assertEqual(validator_job.phase(self.job()), ("faulted", "metadata"))
        packet = dict(slot=SLOT, pr=50, head=HEAD, body=self.body, actor=ACTOR, evidence=self.observed["evidence"])
        report = dict(pr=50, head=HEAD, risk="R2", confidence="C2", rationale="Copies.", limitations=[])
        self.store.state["actions"]["m3"].update(evidence=save_bytes(self.archive, canonical(packet)),
                                                 assessment=save_bytes(self.archive, canonical(report)))
        self.run_pass()
        self.assertEqual(validator_job.phase(self.job()), ("assessing", None))
        self.assertEqual(wait_faults.faults(self.store.state, [], self.now[0], 3), [])

    def test_a_round_whose_record_lost_a_conflict_is_said_once_when_it_is_recorded(self):
        from kit.runtime.journal import Conflict
        launch = self.launcher([])
        self.store.state["jobs"][SLOT]["securityReview"] = dict(action="s", head=HEAD, base="c" * 40, verdict="pass",
                                                                review="r1", issue=None)
        self.undelivered_turn("interrupted", 1)
        self.run_pass(launch=launch)
        self.run_pass(launch=launch)
        self.store.state["actions"]["m2"].update(status="settled", disposition="exhausted")
        self.run_pass(launch=launch)
        with patch.object(self.store, "append", side_effect=Conflict("lost")):
            self.run_pass(launch=launch)
        self.assertEqual(self.said, [])
        self.run_pass(launch=launch)
        self.assertEqual(len(self.said), 1)
        self.run_pass(launch=launch)
        self.assertEqual(len(self.said), 1)

    def test_a_job_is_reopened_once_per_undelivered_turn_even_when_the_metadata_step_then_fails_for_another_reason(self):
        self.body = PROSE + "\n" + block().replace('"completed"', '"pending"')  # the recorded security review never shows
        self.undelivered_turn("interrupted", 1)
        self.undelivered_turn("exhausted", 2)
        self.store.state["jobs"][SLOT].update(
            state="complete", result="faulted", faultStep="metadata", tries=dict(metadata=2), receipt="r",
            securityReview=dict(action="s", head=HEAD, base="c" * 40, verdict="pass", review="r1", issue=None))
        for _ in range(3):
            validator_job.ensure(self.cfg, self.store, binding(), {}, read=Host().read, clock=lambda: self.now[0])
            for _ in range(3):
                self.run_pass(launch=self.launcher([]))
                self.now[0] += 400
        self.assertEqual(len([line for line in self.said if "metadata step failed" in line]), 1, self.said)
        self.assertEqual((self.job()["state"], self.job()["faultStep"]), ("complete", "metadata"))

    def test_a_wait_for_a_seat_is_no_failed_try_and_a_job_that_is_not_in_its_turn_is_left_alone(self):
        asked = []

        def full(*a, **k):
            asked.append(1)
            raise CapacityFull("project issue cap reached")
        self.run_pass(security=full)
        self.assertEqual((self.job()["tries"], self.job().get("retryAt")), ({}, None))
        self.store.state["jobs"][SLOT]["state"] = "complete"
        tip = self.store.tip
        self.run_pass(security=full)
        self.assertEqual((self.store.tip, len(asked)), (tip, 1))


class Generalised(unittest.TestCase):
    def test_security_admission_takes_the_job_kind_and_its_turn_limit(self):
        state = journal().state
        state["jobs"] = {SLOT: dict(job="validator-update", state="checking-publication", published=dict(pr=50, head=HEAD))}
        packet = dict(slot=SLOT, issue=None, pr=50, head=HEAD, base="c" * 40)
        args = (state, None, "security", "security/e", 1)
        with self.assertRaisesRegex(Refused, "requires the published coaching PR"):
            task_security.admit_coaching_security(*args, packet=packet, evidence="e")
        action = task_security.admit_coaching_security(*args, packet=packet, evidence="e", kind="validator-update", limit=2)
        self.assertEqual((action["slot"], action["ordinal"]), (SLOT, 1))
        state["stages"][SLOT + "/security"] = ["x", "y"]
        state["actions"].update(x=dict(head="d" * 40), y=dict(head="d" * 40))
        with self.assertRaisesRegex(Refused, "validator-update security reached its 2-turn limit"):
            task_security.admit_coaching_security(state, None, "security", "security/f", 1, packet=dict(packet, base="e" * 40),
                                                  evidence="f", kind="validator-update", limit=2)

    def test_the_architect_assessment_is_a_validator_stage_beside_the_teams(self):
        store = journal()
        store.state["jobs"] = {SLOT: dict(job="validator-update", state="checking-publication", published=dict(pr=50, head=HEAD))}
        director = SimpleNamespace(cfg=dict(targets=dict(completion=dict(harness="codex", role="architect", model="docs"))),
                                   store=store, broker=SimpleNamespace(capacity=None))
        pull = dict(pr=50, head=HEAD, body=PROSE + block())
        with tempfile.TemporaryDirectory() as tmp, \
                patch("kit.runtime.reviewer_launch.deliver_train_review", return_value="sent") as deliver:
            coaching_metadata.launch_metadata(director, {}, SLOT, dict(store.state, owner=store.state["owner"]), pull,
                                              dict(evidence={}), Path(tmp), "diff", lambda: None, lambda: True,
                                              kind="validator-update", limit=2)
        self.assertEqual(deliver.call_args.args[5][1], "validator-metadata")
        admit = deliver.call_args.args[6]
        _, live = store.read()
        action = admit(live, None, "validator-metadata", SLOT, 1)
        self.assertEqual((action["stage"], action["ordinal"]), ("validator-metadata", 1))
        with self.assertRaisesRegex(Refused, "requires the current published PR"):
            admit(live, None, "coaching-metadata", SLOT, 1)
        from kit.runtime import director as seats
        self.assertIn("validator-metadata", seats.BESIDE_TEAMS)


class Wording(unittest.TestCase):
    def test_the_defect_line_never_waits_on_the_owner_whatever_the_job_is_doing(self):
        said = {phase: hosted_validator.text("o/r", "main", ["a.py"], 50, 0, phase, "security")
                for phase in ("assessing", "reviewing", "faulted", "untrained")}
        self.assertIn("its metadata is being assessed", said["assessing"])
        self.assertIn("its security review is out", said["reviewing"])
        self.assertIn("its security step failed and is reported as a process fault", said["faulted"])
        self.assertIn("assessed, reviewed and comment-free", said["untrained"])
        self.assertIn("the train assembler skips a pull request with no Ready issue", said["untrained"])
        self.assertIn("3 review comments are being answered",
                      hosted_validator.text("o/r", "main", ["a.py"], 50, 3, "reviewing"))
        for words in said.values():
            self.assertNotIn("owner", words)

    def test_the_review_pass_words_the_job_it_reads_and_an_assessed_job_stands_only_with_an_assessed_block(self):
        seen = dict(jobPhase=dict(pr=50, head=HEAD, phase="reviewing", step=None))
        self.assertEqual(validator_threads.job_phase(seen, 50, HEAD, PROSE), ("reviewing", None))
        seen["jobPhase"]["phase"] = "untrained"
        self.assertEqual(validator_threads.job_phase(seen, 50, HEAD, PROSE), ("assessing", None))
        self.assertEqual(validator_threads.job_phase(seen, 50, OTHER, PROSE), ("assessing", None))
        self.assertEqual(validator_threads.job_phase({}, 50, HEAD, PROSE), ("assessing", None))


class UnchangedHead(unittest.TestCase):
    """The update pass leaves a pull request that already delivers its plan exactly as it is, assessed block included."""

    def test_a_head_that_carries_its_line_and_its_assessed_block_is_never_rewritten_and_a_new_head_is_written_once(self):
        from kit.runtime import validator_update
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        hosted, store, seen = Hosted(folder.name), journal(), {}
        with patch.dict(validator_update.changed.__kwdefaults__, files=kit_files):
            made = validator_update.plan(hosted.binding, hosted.root, hosted.base, "a" * 64)
            first = validator_update.publish(hosted.binding, hosted.root, made, read=hosted.read, fence=hosted.fence)
            validator_job.ensure(dict(machine="m"), store, binding(), seen, read=hosted.read, clock=lambda: 10)
            hosted.pulls[0]["body"] += "\n" + block()
            body, writes, tip = hosted.pulls[0]["body"], len(hosted.writes()), store.tip
            for _ in range(2):
                again = validator_update.publish(hosted.binding, hosted.root, made, read=hosted.read, fence=hosted.fence)
            validator_job.ensure(dict(machine="m"), store, binding(), seen, read=hosted.read, clock=lambda: 10_000)
            self.assertEqual((again["head"], again["updated"], hosted.pulls[0]["body"], len(hosted.writes()), store.tip),
                             (first["head"], False, body, writes, tip))
            kit = dict(kit_files(hosted.root))
            kit[hosted.root / ".github/workflows/trusted-train.yml"] = b"workflow two\n"
            with patch.dict(validator_update.changed.__kwdefaults__, files=lambda root, strict=True: kit):
                newer = validator_update.publish(hosted.binding, hosted.root,
                                                 validator_update.plan(hosted.binding, hosted.root, hosted.base, "a" * 64),
                                                 read=hosted.read, fence=hosted.fence)
            validator_job.ensure(dict(machine="m"), store, binding(), seen, read=hosted.read, clock=lambda: 20_000)
        self.assertEqual((newer["updated"], newer["head"] != first["head"], "<!-- pr-metadata:" in hosted.pulls[0]["body"]), (True, True, False))
        states = sorted((job["published"]["head"] == newer["head"], job["state"]) for job in store.state["jobs"].values())
        self.assertEqual(states, [(False, "complete"), (True, "checking-publication")])
