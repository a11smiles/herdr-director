"""The real broker serve loop (signed journal, real worker commands, fake Herdr) against the GitHub stub: the Requirements are\nreviewed by a stub analyst whose receipt is signed with the rehearsal test key, then selection starts three Tasks."""
import json
import unittest
from pathlib import Path

import kit
from pipeline_fixture import PipelineRehearsal
from stub_worker import StubWorker
from rehearsal_fixture import SLUG, short_root

SOURCE = Path(list(kit.__path__)[0])


class Start(unittest.TestCase):
    def test_requirements_are_reviewed_by_a_stub_analyst_then_selection_starts_three_tasks_and_writes_what_it_should(self):
        self.temp = short_root()
        self.addCleanup(self.temp.cleanup)
        rh = PipelineRehearsal(self.temp.name, SOURCE)
        self.addCleanup(rh.end_strays)
        rh.install(managed=True)
        self.addCleanup(lambda: print('GitHub calls the stub refused:', [json.loads(l) for l in (rh.root / 'gh-refused.jsonl').read_text().splitlines() if '/parent' not in l][:6] if (rh.root / 'gh-refused.jsonl').exists() else None))
        rh.serve()
        self.addCleanup(rh.stop)
        from test_start_to_train_rehearsal import START
        reply = rh.run([START, "--claude-prompt"], {}, cwd=rh.project, input=json.dumps(dict(prompt="start", cwd=str(rh.project))))
        self.assertEqual(reply.returncode, 0, reply.stderr)
        worker = StubWorker(rh)
        done = set()
        def reviewed(s):
            for a in s["actions"].values():
                if a["stage"] == "requirement-review" and a["status"] == "launched" and a["id"] not in done:
                    done.add(a["id"])
                    worker.requirement_review(a)
            return sum(a["stage"] == "issue-team" and a["status"] == "launched" for a in s["actions"].values()) == 3 and s
        state = rh.wait(reviewed, "three launched architects", 240)
        self.assertEqual(sorted(state["tasks"]), ["11", "12", "21"])
        reviews = {a["issue"] for a in state["actions"].values() if a["stage"] == "requirement-review" and a["status"] == "settled"}
        self.assertEqual(reviews, {10, 20, 30})                                  # every Requirement was reviewed before its Tasks started
        edits = {w[1].split()[0]: w[2] for w in rh.gh.writes() if w[0] == "ISSUE EDIT"}
        self.assertEqual(sorted(edits), ["11", "12", "21", "22", "31", "32"])       # the process recorded the budget line in every Task it read
        for number, body in edits.items():
            self.assertIn("- Budget: unmeasured", body["body"])
        self.assertEqual([w for w in rh.gh.writes() if w[0] != "ISSUE EDIT" and not w[0].startswith("MUTATION")], [])
