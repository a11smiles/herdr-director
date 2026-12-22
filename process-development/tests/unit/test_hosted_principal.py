"""The hosted train check must authenticate principal review results."""
import json
import hashlib
import io
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
import zipfile
from unittest.mock import patch


METADATA = Path(__file__).resolve().parents[2]/"kit/scripts/pr-metadata.py"


class HostedPrincipalTest(unittest.TestCase):
    def test_latest_decisive_security_review_controls_each_authorized_reviewer(self):
        approved = runpy.run_path(str(METADATA))["human_approval"]
        head = "a" * 40
        def review(login, state, index):
            return dict(state=state, author=dict(__typename="User", login=login), commit=dict(oid=head),
                        submittedAt=f"2026-01-01T00:00:{index:02d}Z", databaseId=index)
        settings = dict(agentAuthors=[], securityApprovers=["owner", "second"])
        original = review("owner", "APPROVED", 1)
        for withdrawal in ("CHANGES_REQUESTED", "DISMISSED"):
            with self.subTest(withdrawal=withdrawal):
                reviews = [review("Owner", withdrawal, 2), original, review("owner", "COMMENTED", 3)]
                pr = dict(headRefOid=head, labels=dict(nodes=[dict(name="security-reviewed")]), reviews=dict(nodes=reviews))
                self.assertFalse(approved(pr, settings))
                reviews[0]["commit"] = dict(oid="b" * 40)
                self.assertFalse(approved(pr, settings))
                reviews.append(review("second", "APPROVED", 4))
                self.assertTrue(approved(pr, settings))

    def test_ci_evidence_uses_the_registered_workflow_and_its_latest_attempt(self):
        module = runpy.run_path(str(METADATA))
        measured = module["workflow_jobs"]
        slug, head, path = "org/project", "a"*40, ".github/workflows/ci.yml"
        base, merge = "c"*40, "d"*40
        association = dict(number=4, base=dict(ref="main", sha=base), head=dict(sha=head))
        run = dict(id=17, run_number=3, run_attempt=2, head_sha=head, event="pull_request", path=path,
                   head_repository={"full_name": slug}, pull_requests=[association])
        job = dict(id=21, name="verify", status="completed", conclusion="failure", head_sha=head, run_id=17, run_attempt=2)
        job["steps"] = [dict(number=1, name="Set up job"), dict(number=2, name="Initialize containers"),
                        dict(number=3, name="Run actions/checkout@v4", conclusion="success", started_at="2026-01-01T00:00:00Z"),
                        dict(number=4, name="Run actions/setup-node@v4", conclusion="success", started_at="2026-01-01T00:00:01Z")]
        merge_blob = "b"*40
        checkout = merge
        merged = False
        checkout_pr = 4
        checkout_recorded = True
        combined_only = False
        ancestry = "ahead"
        def api(*args, **kwargs):
            url = args[-1]
            if url.endswith("/actions/runs/17/attempts/2/logs"):
                lines = (f"2026-01-01T00:00:00Z [command]/usr/bin/git fetch origin +{checkout}:refs/remotes/pull/{checkout_pr}/merge\n"
                         "2026-01-01T00:00:00Z [command]/usr/bin/git log -1 --format=%H\n"
                         "2026-01-01T00:00:00Z " + checkout + "\n")
                stream = io.BytesIO()
                with zipfile.ZipFile(stream, "w") as archive:
                    if not combined_only:
                        archive.writestr("verify/3_Run actions_checkout@v4.txt", lines if checkout_recorded else "")
                    archive.writestr("0_verify.txt",
                        "2026-01-01T00:00:00.111Z ##[group]Run actions/checkout@v4\n"
                        + (lines if checkout_recorded else "")
                        + "2026-01-01T00:00:01.111Z ##[group]Run actions/setup-node@v4\n" + lines)
                    archive.writestr("verify/4_Typecheck.txt", lines)
                return stream.getvalue()
            if url.endswith("/pulls/4"):
                return dict(base=dict(ref="main", sha="1"*40 if merged else base), head=dict(sha=head),
                            merge_commit_sha="2"*40 if merged else merge, merged=merged)
            if url.endswith("/git/commits/" + merge):
                return dict(parents=[dict(sha=base), dict(sha=head)])
            if url.endswith("/git/commits/" + "2"*40):
                return dict(parents=[dict(sha="3"*40), dict(sha=head)])
            if url.endswith("/compare/" + base + "..." + "3"*40):
                return dict(status=ancestry)
            if url.endswith("?ref=" + merge):
                return {"sha": merge_blob}
            if "/contents/" in url:
                return {"sha": "b"*40}
            if "/workflows/ci.yml/runs?" in url:
                return {"workflow_runs": [run]}
            self.assertIn("/actions/runs/17/attempts/2/jobs?", url)
            return {"jobs": [job], "total_count": 1}
        with patch.dict(measured.__globals__, gh=api):
            self.assertEqual(measured(slug, "main", head, 4, path), {"verify": "failed"})
            job["conclusion"] = "success"
            self.assertEqual(measured(slug, "main", head, 4, path), {"verify": "passed"})
            checkout_recorded = False
            self.assertEqual(measured(slug, "main", head, 4, path), {"verify": "not run"})
            checkout_recorded = True
            combined_only = True
            self.assertEqual(measured(slug, "main", head, 4, path), {"verify": "passed"})
            checkout_recorded = False
            self.assertEqual(measured(slug, "main", head, 4, path), {"verify": "not run"})
            checkout_recorded = True
            combined_only = False
            association["base"]["ref"] = "unrelated"
            self.assertEqual(measured(slug, "main", head, 4, path), {})
            association["base"]["ref"] = "main"
            merge_blob = "e"*40
            self.assertEqual(measured(slug, "main", head, 4, path), {})
            merge_blob = "b"*40
            checkout = head
            self.assertEqual(measured(slug, "main", head, 4, path), {"verify": "not run"})
            checkout = merge
            merged = True
            self.assertEqual(measured(slug, "main", head, 4, path), {"verify": "passed"})
            run["pull_requests"] = []
            self.assertEqual(measured(slug, "main", head, 4, path), {"verify": "passed"})
            checkout_pr = 5
            self.assertNotIn("passed", measured(slug, "main", head, 4, path).values())
            checkout_pr = 4
            ancestry = "diverged"
            self.assertNotIn("passed", measured(slug, "main", head, 4, path).values())
            ancestry = "ahead"
            merge_blob = "e"*40
            self.assertNotIn("passed", measured(slug, "main", head, 4, path).values())
            merged = False
            run["path"] = ".github/workflows/another.yml"
            self.assertEqual(measured(slug, "main", head, 4, path), {})

    def test_intermediate_review_requires_the_signed_review_identity_even_for_the_owner(self):
        module = runpy.run_path(str(METADATA))
        review_result = module["intermediate_review"]
        head = "a" * 40
        marker = {"level": "intermediate", "assessor": "claude:review-model", "verdict": "pass"}
        review = {"databaseId": 19, "author": {"login": "user"}, "commit": {"oid": head},
                  "state": "COMMENTED", "body": "<!-- security-review: " + json.dumps(marker) + " -->"}
        pr = {"number": 4, "reviews": {"nodes": [review]}, "baseRef": {"target": {"oid": "b"*40}}}
        settings = module["settings_of"]({"repository": {"slug": "org/project", "defaultBranch": "main"},
                    "productOwnerLogin": "owner", "stageTargets": {"security": {"model": "review-model", "harness": "claude"}}})
        with patch.dict(review_result.__globals__, signed_project_state=lambda *args: ("b"*40, {"tasks": {}, "jobs": {}, "actions": {}})):
            self.assertEqual(review_result(pr, head, settings)[0]["verdict"], "not run")
            review["author"]["login"] = "owner"
            self.assertEqual(review_result(pr, head, settings)[0]["verdict"], "not run")
        settings["security"].pop("intermediateModel")
        receipt = dict(review=19, action="key", head=head, base="b"*40, verdict="pass", assessor=marker["assessor"])
        action = dict(stage="security", status="settled", head=head, reviewBase="b"*40, pr=4, disposition="approved")
        state = {"tasks": {"9": {"securityReview": receipt}}, "jobs": {}, "actions": {"key": action}}
        with patch.dict(review_result.__globals__, signed_project_state=lambda *args: ("b"*40, state)):
            self.assertEqual(review_result(pr, head, settings)[0]["verdict"], "passed")
            review["author"]["login"] = "writer"
            self.assertEqual(review_result(pr, head, settings)[0]["verdict"], "passed")
            older = dict(review, submittedAt="2026-12-02T00:00:00Z")
            newer = dict(review, databaseId=18, submittedAt="2026-12-03T00:00:00Z",
                         body="<!-- security-review: " + json.dumps(dict(marker, verdict="fail")) + " -->")
            state["jobs"]["second"] = {"securityReview": dict(receipt, review=18, action="second", verdict="fail")}
            state["actions"]["second"] = dict(action, disposition="revision-required")
            pr["reviews"]["nodes"] = [newer, older]
            self.assertEqual(review_result(pr, head, settings)[0]["verdict"], "failed")
            pr["reviews"]["nodes"] = [review]
            review["databaseId"] = 20
            self.assertEqual(review_result(pr, head, settings)[0]["verdict"], "not run")

    def test_human_security_approval_names_the_current_head(self):
        approved = runpy.run_path(str(METADATA))["human_approval"]
        review = {"state": "APPROVED", "author": {"__typename": "User", "login": "owner"},
                  "commit": {"oid": "a" * 40}}
        pr = {"headRefOid": "a" * 40, "reviews": {"nodes": [review]},
              "labels": {"nodes": [{"name": "security-reviewed"}]}}
        settings = {"agentAuthors": [], "securityApprovers": ["owner"]}
        self.assertTrue(approved(pr, settings))
        review["author"]["login"] = "other"
        self.assertFalse(approved(pr, settings))
        review["author"]["login"] = "owner"
        pr["headRefOid"] = "b" * 40
        self.assertFalse(approved(pr, settings))

    def test_editable_metadata_without_independent_receipt_fails_validation(self):
        namespace = runpy.run_path(str(METADATA))
        validate = namespace["validate"]
        branch = "train/fixture"
        head = "a" * 40
        member = {"pr": 23, "head": "b" * 40}
        security = {"verdict": "pass", "assessor": "fixture", "findings": [], "dropped": False}
        record = {"train": branch, "head": head, "base": "c" * 40, "included": [member]}
        metadata = {"train": branch, "prs": [dict(member, security=security)]}
        body = f"<!-- train-record v1\n{json.dumps(record)}\n-->\n<!-- train-metadata:\n{json.dumps(metadata)}\n-->"
        pr = {"number": 24, "headRefName": branch, "headRefOid": head, "baseRefName": "main",
              "headRepository": {"nameWithOwner": "fixture/project"}, "body": body}
        def unavailable(*args, **kwargs):
            raise namespace["Failure"]("project journal unavailable")
        overrides = {"train_description": lambda *args: (metadata, body, []), "gh": unavailable,
                     "changed_paths": lambda *args: {"file"}, "risk_floor": lambda *args: ("R2", [], [])}
        with patch.dict(validate.__globals__, overrides), patch("time.sleep"):
            with self.assertRaisesRegex(namespace["JournalUnreadable"], "principal evidence unavailable"):
                validate("fixture/project", pr, "main", {},
                         {"trainPrefix": "train/", "security": {"principalMinLevel": "R2"}})

    def test_whole_train_risk_requires_principal_review_when_listed_members_appear_low_risk(self):
        module = runpy.run_path(str(METADATA))
        validate = module["validate"]
        branch, head, base = "train/fixture", "a" * 40, "b" * 40
        member = {"pr": 23, "head": "c" * 40}
        record = {"train": branch, "base": base, "head": head, "included": [member]}
        metadata = {"train": branch, "prs": [dict(member)]}
        pr = {"number": 24, "headRefName": branch, "headRefOid": head, "baseRefName": "main",
              "headRepository": {"nameWithOwner": "fixture/project"},
              "body": module["render"]("train-record v1", record) + "\n" + module["render"]("train-metadata:", metadata)}
        def changed(actual_base, actual_head):
            self.assertEqual((actual_base, actual_head), (base, head))
            return {"sensitive.py"}
        settings = {"trainPrefix": "train/", "security": {"principalMinLevel": "R2"},
                    "riskRules": [{"paths": ["sensitive.py"], "minLevel": "R2", "domains": ["ci-cd"]}]}
        with patch.dict(validate.__globals__, train_description=lambda *args: (metadata, "", []), changed_paths=changed):
            with patch.dict(validate.__globals__, verify_hosted_principal=lambda *args:self.assertEqual(args[-2:],(True,True))):
                status, messages = validate("fixture/project", pr, "main", {}, settings)
            self.assertEqual(status, 0, messages)

    def test_signed_receipt_only_validates_its_exact_train_and_metadata(self):
        verify = runpy.run_path(str(METADATA))["verify_hosted_principal"]
        slug, base, journal, head = "fixture/project", "a" * 40, "b" * 40, "c" * 40
        pr = {"number": 24, "headRefName": "train/fixture", "headRefOid": head}
        included = [{"pr": 23, "head": "d" * 40}]
        metadata = {"prs": [dict(included[0], security={"verdict": "pass"})]}
        def canonical(obj):
            return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
        action = {"stage": "principal-review", "status": "settled", "disposition": "approved",
                  "pr": 24, "head": head, "assessment": "e" * 64}
        report = {"metadata": hashlib.sha256(canonical(metadata)).hexdigest(), "drops": [], "assessment": action["assessment"]}
        job = {"job": "train-promotion", "promotion": {"branch": pr["headRefName"], "train": {"pr": 24, "head": head, "base": base}},
               "preparation": {"included": included, "principalReport": report, "principalAction": "sample"}}
        record = {"base": base, "included": included, "matrix": [], "runs": []}
        build = {"job": "train-build", "metadata": hashlib.sha256(canonical({"prs": included})).hexdigest(),
                 "publication": {"pr": 24, "branch": pr["headRefName"], "head": head,
                                 "record": hashlib.sha256(canonical(record)).hexdigest()}}
        event = {"purpose": "project-state", "version": 1, "project": slug, "parent": None,
                 "state": {"project": slug, "jobs": {"slot": job, "build": build}, "actions": {"sample": action}}}
        updated = "2026-01-01T00:00:00Z"
        event["state"]["journalProtection"] = {"ruleset": 23, "updatedAt": updated,
                                                "writer": {"ruleset": 24, "updatedAt": updated}}
        with tempfile.TemporaryDirectory() as folder:
            key = Path(folder) / "journal"
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
            signature = subprocess.run(["ssh-keygen", "-Y", "sign", "-n", "herdr-process-event-v1", "-f", str(key), "-"],
                                       input=canonical(event), capture_output=True, check=True).stdout.decode()
            api = {"git/ref/heads/main": {"object": {"type": "commit", "sha": base}},
                   "rulesets/23": {"id": 23, "source": slug, "enforcement": "active", "updated_at": updated},
                   "rulesets/24": {"id": 24, "source": slug, "enforcement": "active", "updated_at": updated,
                                   "bypass_actors": [{"actor_id": None, "actor_type": "DeployKey", "bypass_mode": "always"}]},
                   "rules/branches/process-state": [[{"ruleset_id": 23, "type": kind}
                                                      for kind in ("non_fast_forward", "deletion")] +
                                                    [{"ruleset_id": 24, "type": "update"}]],
                   "git/ref/heads/process-state": {"object": {"type": "commit", "sha": journal}},
                   f"contents/state.json?ref={journal}": json.dumps({"event": event, "signature": signature}).encode(),
                   f"git/commits/{journal}": {"parents": []},
                   f"contents/.process?ref={base}": [],
                   f"contents/.process/project/journal.allowed-signers?ref={base}": b"process-journal " + key.with_suffix(".pub").read_bytes()}
            def query(*args, **kwargs):
                return api[args[-1].removeprefix(f"repos/{slug}/")]
            with patch.dict(verify.__globals__, {"gh": query}), patch("time.sleep"):
                verify(slug, pr, "main", record, metadata)
                # a journal that takes a new commit while the read runs is still read whole: the snapshot is the commit
                # that was the head at its start, and the head is asked for once in one read
                heads = []
                def moving(*args, **kwargs):
                    if args[-1].endswith("git/ref/heads/process-state"):
                        heads.append(1)
                        return {"object": {"type": "commit", "sha": journal if len(heads) == 1 else "c" * 40}}
                    return query(*args, **kwargs)
                with patch.dict(verify.__globals__, {"gh": moving}):
                    verify.__globals__["read_signed_state"](slug, "main")
                self.assertEqual(len(heads), 1)
                anchor = ".process/journal.allowed-signers"
                api[f"contents/.process?ref={base}"] = [{"path": anchor}]
                api[f"contents/{anchor}?ref={base}"] = b"invalid signer"
                with self.assertRaisesRegex(verify.__globals__["BadInput"], "principal evidence"):
                    verify(slug, pr, "main", record, metadata)
                api[f"contents/{anchor}?ref={base}"] = api.pop(f"contents/.process/project/journal.allowed-signers?ref={base}")
                verify(slug, pr, "main", record, metadata)
                with self.assertRaisesRegex(verify.__globals__["BadInput"], "principal evidence"):
                    verify(slug, pr, "main", dict(record, runs=[{"run": "different"}]), metadata)
                with self.assertRaisesRegex(verify.__globals__["BadInput"], "principal evidence"):
                    verify(slug, pr, "main", record, metadata, True, True)
                report["aggregate"] = dict(base=base,head=head,passed=True)
                final_record = dict(record, matrix=[{"result": "PASS"}])
                job["publication"] = dict(build["publication"], record=hashlib.sha256(canonical(final_record)).hexdigest())
                proof = subprocess.run(["ssh-keygen","-Y","sign","-n","herdr-process-event-v1","-f",str(key),"-"],
                                       input=canonical(event),capture_output=True,check=True).stdout.decode()
                api[f"contents/state.json?ref={journal}"] = json.dumps(dict(event=event,signature=proof)).encode()
                verify(slug, pr, "main", record, metadata, True, True)
                verify(slug, pr, "main", final_record, metadata, True, True)
                verify(slug, pr, "main", record, {"prs": included}, False)
                with self.assertRaisesRegex(verify.__globals__["BadInput"], "principal evidence"):
                    verify(slug, pr, "main", record, {"prs": []}, False)
                for train, members, block in [(dict(pr, headRefOid="f"*40), record, metadata),
                                              (pr, {"included": []}, metadata), (pr, record, {"prs": []})]:
                    with self.subTest(train=train, members=members, block=block):
                        with self.assertRaisesRegex(verify.__globals__["BadInput"], "principal evidence"):
                            verify(slug, train, "main", members, block)
                event["parent"] = "f" * 40
                api[f"git/commits/{journal}"] = {"parents": [{"sha": event["parent"]}]}
                api[f"contents/state.json?ref={journal}"] = json.dumps({"event": event, "signature": signature}).encode()
                with self.assertRaisesRegex(verify.__globals__["BadInput"], "principal evidence"):
                    verify(slug, pr, "main", record, metadata)


    def test_the_signed_journal_is_read_again_when_github_failed_a_request_but_not_when_its_head_moved(self):
        module = runpy.run_path(str(METADATA))
        read, failed, bad = module["signed_project_state"], module["Failure"], (module["JournalUnreadable"], module["BadInput"])
        signed = ("b" * 40, {"tasks": {}})
        def attempt(*replies):
            replies, waits = list(replies), []
            def once(slug, branch):
                reply = replies.pop(0)
                if isinstance(reply, Exception):
                    raise reply
                return reply
            with patch.dict(read.__globals__, read_signed_state=once):
                try:
                    return read("org/project", "main", wait=waits.append), waits, len(replies)
                except bad as refusal:
                    return (str(refusal), type(refusal.__cause__).__name__), waits, len(replies)
        self.assertEqual(attempt(failed("gh api failed"), failed("gh api failed"), signed), (signed, [0.5, 1.0], 0))
        unavailable = "authenticated principal evidence unavailable or invalid: "
        again = "; the evidence itself was not found wrong, and the same check reads it again"
        self.assertEqual(attempt(*[failed("gh api failed")] * 4), ((
            unavailable + "GitHub failed three reads of the project journal (Failure: gh api failed)" + again, "Failure"),
            [0.5, 1.0], 1))
        # evidence that is wrong, not late, is refused at once, with what is wrong
        self.assertEqual(attempt(ValueError("invalid journal provenance"), signed), ((
            unavailable + "the signed project journal does not verify (ValueError: invalid journal provenance)", "ValueError"), [], 1))
        self.assertNotIn("JournalMoved", read.__globals__)

    def test_a_fetch_whose_connection_was_refused_is_run_again_and_other_git_commands_are_not(self):
        module = runpy.run_path(str(METADATA))
        git, failure = module["git"], module["Failure"]
        refused = subprocess.CompletedProcess([], 128, "", "fatal: unable to access 'https://github.com/o/r/': Failed to connect "
                                              "to github.com port 443 after 40 ms: Couldn't connect to server")
        done, waits = subprocess.CompletedProcess([], 0, "", ""), []
        with patch("subprocess.run", side_effect=[refused, refused, done]) as run:
            self.assertEqual(git("fetch", "--quiet", "origin", wait=waits.append).returncode, 0)
        self.assertEqual((run.call_count, waits), (3, [0.2, 0.5]))
        with patch("subprocess.run", return_value=refused) as run, self.assertRaisesRegex(failure, "git ls-remote failed: fatal"):
            git("ls-remote", "origin", wait=waits.append)
        self.assertEqual((run.call_count, waits[2:]), (5, [0.2, 0.5, 1.0, 2.0]))
        with patch("subprocess.run", return_value=refused) as run, self.assertRaises(failure):
            git("rev-parse", "HEAD", wait=waits.append)
        self.assertEqual((run.call_count, len(waits)), (1, 6))


if __name__ == "__main__":
    unittest.main()
