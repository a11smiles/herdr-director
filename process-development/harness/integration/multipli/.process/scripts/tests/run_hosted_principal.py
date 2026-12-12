"""The hosted train check must authenticate principal review results."""
import json
import hashlib
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import patch


class HostedPrincipalTest(unittest.TestCase):
    def test_editable_metadata_without_independent_receipt_fails_validation(self):
        namespace = runpy.run_path(str(Path(__file__).resolve().parents[1] / "pr-metadata.py"))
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
        with patch.dict(validate.__globals__, overrides):
            code, messages = validate("fixture/project", pr, "main", {},
                                      {"trainPrefix": "train/", "security": {"principalMinLevel": "R2"}})
        self.assertEqual(code, 1, messages)
        self.assertIn("principal evidence", " ".join(messages))

    def test_whole_train_risk_requires_principal_review_when_listed_members_appear_low_risk(self):
        module = runpy.run_path(str(Path(__file__).resolve().parents[1] / "pr-metadata.py"))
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
        required = []
        def hosted(slug, pr, default_branch, record, metadata, principal_required=True, aggregate_required=False):
            required.append((principal_required, aggregate_required))
            raise module["BadInput"]("authenticated principal evidence unavailable or invalid")
        with patch.dict(validate.__globals__, train_description=lambda *args: (metadata, "", []), changed_paths=changed,
                        verify_hosted_principal=hosted):
            status, messages = validate("fixture/project", pr, "main", {}, settings)
        self.assertEqual(status, 1)
        self.assertEqual(required, [(True, True)])
        self.assertIn("authenticated principal evidence", " ".join(messages))

    def test_signed_receipt_only_validates_its_exact_train_and_metadata(self):
        verify = runpy.run_path(str(Path(__file__).resolve().parents[1] / "pr-metadata.py"))["verify_hosted_principal"]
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
        build = {"job": "train-build", "metadata": hashlib.sha256(canonical({"prs": included})).hexdigest(),
                 "publication": {"pr": 24, "branch": pr["headRefName"], "head": head,
                                    "record": hashlib.sha256(canonical({"base": base, "included": included})).hexdigest()}}
        event = {"purpose": "project-state", "version": 1, "project": slug, "parent": None,
                 "state": {"project": slug, "jobs": {"slot": job, "build": build}, "actions": {"sample": action},
                           "journalProtection": {"ruleset": 7, "updatedAt": "2026-01-01T00:00:00Z"}}}
        with tempfile.TemporaryDirectory() as folder:
            key = Path(folder) / "journal"
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
            signature = subprocess.run(["ssh-keygen", "-Y", "sign", "-n", "herdr-process-event-v1", "-f", str(key), "-"],
                                       input=canonical(event), capture_output=True, check=True).stdout.decode()
            api = {"git/ref/heads/main": {"object": {"type": "commit", "sha": base}},
                   "git/ref/heads/process-state": {"object": {"type": "commit", "sha": journal}},
                   f"contents/state.json?ref={journal}": json.dumps({"event": event, "signature": signature}).encode(),
                   f"git/commits/{journal}": {"parents": []},
                   f"contents/.process?ref={base}": [{"path": ".process/project"}],
                   "rulesets/7": {"id": 7, "source": slug, "enforcement": "active", "bypass_actors": [],
                                  "updated_at": "2026-01-01T00:00:00Z"},
                   "rules/branches/process-state": [[{"ruleset_id": 7, "type": "non_fast_forward"},
                                                     {"ruleset_id": 7, "type": "deletion"}]],
                   f"contents/.process/project/journal.allowed-signers?ref={base}": b"process-journal " + key.with_suffix(".pub").read_bytes()}
            def query(*args, **kwargs):
                return api[args[-1].removeprefix(f"repos/{slug}/")]
            with patch.dict(verify.__globals__, {"gh": query}), patch("time.sleep"):
                record = {"base": base, "included": included}
                verify(slug, pr, "main", record, metadata)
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


if __name__ == "__main__":
    unittest.main()
