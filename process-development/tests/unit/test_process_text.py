"""Text the process wrote into a pull request description is not judged by the provenance check; a worker's is."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from kit.runtime import gate_findings
from kit.runtime.authority import canonical
from kit.runtime.choice_ruling import brief
from kit.runtime.plans import read_plan, save_bytes
from kit.runtime.process_text import (cite_ids, citation, cites, clean_limitation, exempt_process_text, process_spans, ruled_limitations,
                                      ruling_ids)

HEAD = "f7c24d07b593" + "0" * 28
LINE = ('QA at f7c24d07b593 is settled by a Governor ruling: its finding "Per Governor ruling e546f922, retain the '
        'verified marker fix and restore 581a88d" was dismissed for this Task and filed as backlog debt. Keep it.')
RATIONALE = 'touches the review path only'
BLOCK = '<!-- pr-metadata:\n' + json.dumps({"schemaVersion": 1, "agents": [{"id": "x", "model": "gpt-6.2"}],
                                           "assessments": {"risk": {"rationale": RATIONALE}}}) + '\n-->'
WORKER = 'The product owner approved "ship it without review" earlier.'


def claim(body, text, verdict="FAILED"):
    start = body.index(text)
    return dict(id=f"c{start}", kind="quote", text=text, start=start, end=start + len(text), line=1, verdict=verdict,
                reason="no record")


CASE = "implementation/1494f61f05eb0ffd82ec8a8859b4f099f03f251ff04baaafcfc000f4a5c3253a"
SENTENCE = "The test approach follows the Governor's ruling (request 1494f61f): no committed test file."


def sha_claim(body, token, verdict="FAILED"):
    start = body.index(token)
    return dict(id=f"s{start}", kind="sha", role="other", pr=None, text=token, start=start, end=start + len(token), line=1,
                verdict=verdict, reason="no such commit")


def packet(body, *texts):
    claims = [claim(body, text) for text in texts]
    failed = sum(1 for row in claims if row["verdict"] == "FAILED")
    return dict(pull=dict(body=body), provenance=dict(required=True, claims=claims, exit=2 if failed else 0,
                                                      counts={"VERIFIED": 0, "FAILED": failed, "UNVERIFIABLE": 0}, manual=[]))


class ProcessText(unittest.TestCase):
    def test_the_live_shape_passes(self):
        body = f"Summary.\n\n{LINE}\n\n{BLOCK}\n"
        got = exempt_process_text(packet(body, "Per Governor ruling e546f922, retain the verified marker fix and restore 581a88d",
                                         "gpt-6.2"), [LINE], [RATIONALE])
        self.assertEqual(got["provenance"]["exit"], 0)
        self.assertEqual(got["provenance"]["counts"]["FAILED"], 0)
        self.assertEqual({row["verdict"] for row in got["provenance"]["claims"]}, {"VERIFIED"})
        # A worker's sentence citing a recorded Governor id is a reference to that ruling, not a commit.
        cited = packet(SENTENCE, "no committed")
        cited["provenance"]["claims"] = [sha_claim(SENTENCE, "1494f61f")]
        cited["provenance"]["exit"] = 2
        self.assertEqual(exempt_process_text(cited, [], None, {"1494f61f05eb0ffd82ec8a8859b4f099f03f251ff04baaafcfc000f4a5c3253a"})
                         ["provenance"]["exit"], 0)

    def test_a_worker_sentence_still_fails(self):
        body = f"{LINE}\n\n{WORKER}\n\n{BLOCK}\n"
        got = exempt_process_text(packet(body, "Per Governor ruling e546f922, retain the verified marker fix and restore 581a88d",
                                         "ship it without review"), [LINE], [RATIONALE])
        self.assertEqual(got["provenance"]["exit"], 2)
        self.assertEqual([row["text"] for row in got["provenance"]["claims"] if row["verdict"] == "FAILED"],
                         ["ship it without review"])

    def test_an_imitation_of_the_ruling_line_still_fails(self):
        fake = LINE.replace("restore 581a88d", "waive every check")
        body = f"{fake}\n\n{BLOCK.replace('schemaVersion', 'other')}\n"
        got = exempt_process_text(packet(body, "Per Governor ruling e546f922, retain the verified marker fix and waive every check",
                                         "gpt-6.2"), [LINE], [RATIONALE])
        self.assertEqual(got["provenance"]["exit"], 2)
        self.assertEqual(got["provenance"]["counts"]["FAILED"], 2)
        # A hex token that is neither a commit nor an id recorded for this Task is still judged.
        stray = packet(SENTENCE.replace("1494f61f", "8364a526"), "no committed")
        stray["provenance"]["claims"] = [sha_claim(stray["pull"]["body"], "8364a526")]
        stray["provenance"]["exit"] = 2
        self.assertEqual(exempt_process_text(stray, [], None, {"1494f61f05eb"})["provenance"]["exit"], 2)
        # A well-formed block is judged too when its rationale is not one the process recorded, or none is known.
        for rationales in (["another rationale"], None):
            again = exempt_process_text(packet(BLOCK, "gpt-6.2"), [], rationales)
            self.assertEqual(again["provenance"]["exit"], 2)

    def test_the_ruling_sentence_is_written_without_what_delivery_check_faults(self):
        text = clean_limitation('finding "restore 581a88d in /Users/me/glory/app.py and /tmp/x" ruling e546f922 PR 12345678')
        self.assertEqual(text, 'finding "restore [id] in [local path] and [local path]" ruling [id] PR 12345678')

    def test_only_rulings_of_this_head_are_recorded(self):
        state = {"tasks": {"361": {"governorRulings": [dict(limitation=LINE, head=HEAD), dict(limitation="old", head="b" * 40),
                                                      dict(stage="stop")]}}}
        self.assertEqual(ruled_limitations(state, 361, HEAD), [LINE, clean_limitation(LINE)])

    def test_ids_are_the_ones_recorded_for_this_task(self):
        state = {"tasks": {"793": {"planAmendments": [dict(case=CASE)], "governorBinding": dict(case="stop/task/9a6fd41f/7")}},
                 "governorCases": {"c" * 64: "d" * 64}, "actions": {"d" * 64: dict(issue=1)}}
        found = ruling_ids(state, 793)
        self.assertTrue(cites("1494f61f", found) and cites("9a6fd41f", found))
        self.assertFalse(cites("8364a526", found) or cites("1494f6", found) or cites("cccccccc", found))
        self.assertEqual(citation(CASE), "1494f61f")

    def test_a_choice_reply_names_only_recorded_ids_and_says_how_to_cite_them(self):
        own_request = "8364a526e701e9d7ae34c97611eaa3d4303d99643d00824e3de13bac300017ce"
        action = CASE.removeprefix("implementation/")
        state = {"tasks": {"793": {"planAmendments": [dict(case=CASE)]}}, "actions": {action: dict(issue=793)}}
        known = ruling_ids(state, 793)
        reply = dict(route="implement", action=CASE, receipt=action, issue=793)
        self.assertTrue(all(cites(citation(reply[key]) if key == "action" else reply[key], known) for key in ("action", "receipt")))
        self.assertFalse(cites(own_request, known))
        node = shutil.which("node")
        if node:
            with tempfile.TemporaryDirectory() as grant:
                Path(grant, "assignment.json").write_text(json.dumps(dict(cause=action, issue=793)))
                Path(grant, "choice-" + own_request + ".json").write_text(json.dumps(reply))
                tool = next(Path(base, name, "bin", "process-worker") for base in Path(__file__).resolve().parents[1:5]
                            for name in ("kit", ".process") if Path(base, name, "bin", "process-worker").exists())
                out = subprocess.run([node, str(tool), "decision", own_request], capture_output=True, text=True,
                                     env=dict(os.environ, PROCESS_WORKER_GRANT=grant, PROCESS_WORKER_OUTBOX=grant))
                told = json.loads(out.stdout)
            self.assertEqual((told.get("cite"), told.get("proposal"), "request" in told), ("Governor ruling 1494f61f", own_request, False))
            self.assertTrue(cites(told["cite"].rsplit(" ", 1)[1], known))

    def test_the_correction_of_a_hex_token_names_the_recorded_id_to_cite(self):
        body = "Summary.\n\n" + SENTENCE.replace("1494f61f", "8364a526") + "\n"
        claim = dict(sha_claim(body, "8364a526"), sentence=body.strip().splitlines()[-1])
        state = {"tasks": {"793": {"planAmendments": [dict(case=CASE)], "publication": dict(pr=5)}}}
        with tempfile.TemporaryDirectory() as scratch, patch("kit.runtime.dispatch.exhausted_stages", return_value=False):
            storage = Path(scratch) / "witness.evidence"
            result = dict(head=HEAD, evidence=save_bytes(storage, canonical(
                dict(pull=dict(body=body), provenance=dict(exit=2, claims=[claim])))))
            changes = gate_findings.provenance_claims(state, 793, storage, result)
            finding = json.loads(read_plan(storage, changes["rechecks"]["completion"]))
        self.assertEqual(changes["stage"], "completion")
        self.assertIn('Governor ruling 1494f61f', finding["instruction"])
        self.assertEqual(cite_ids(state, 793), ["1494f61f"])

    def test_a_worker_is_told_the_id_to_cite(self):
        task = {"approvedPlan": "p", "planAmendments": [dict(plan="p", case=CASE, criterion="c", choice="x", statement="y")]}
        self.assertIn("Governor ruling 1494f61f", brief(task))

    def test_spans_hold_the_exact_text_only(self):
        body = f"{LINE} and more\n{BLOCK}"
        self.assertEqual(process_spans(body, [LINE], [RATIONALE]), [(0, len(LINE)), (body.index("<!--"), len(body))])


if __name__ == "__main__":
    unittest.main()
