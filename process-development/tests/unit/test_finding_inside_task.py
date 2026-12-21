"""A finding on files a Task already writes is corrected in that Task; only work on other files is filed as a blocker."""
import hashlib
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from kit.runtime import incidental, question_hold
from kit.runtime.dispatch import Refused
from test_answer_scope import answered
from test_effects import MemoryStore

ACTION = "a" * 64
PAGES = ["apps/site/src/pages/built-for/index.html", "apps/site/src/pages/built-for/coaches.html"]
BODY = "### Acceptance criteria\n\n- [ ] 1. The footer lists the prototype's links.\n\n### Scope\n\n{scope}\n"


def built_for():
    """Task 7 as #346 was: it writes five built-for pages and its owner's answer is recorded."""
    state = answered()
    state["tasks"]["7"].update(resources=dict(files=PAGES), launchAdmission=dict(writeFiles=PAGES))
    return state


def filing(scope):
    packet = dict(finding="f", answerScope=dict(openTasks=[], requirement=dict(full=False), taskFiles=PAGES),
                  context=dict(milestones=["MVP1"], labels=["site"]))
    spec = dict(finding="f", milestone="MVP1", labels=["site"], tasks=[dict(title="T", body=BODY.format(scope=scope))])
    return packet, dict(cause="f"), spec


class FindingInsideTaskTests(unittest.TestCase):
    def test_files_of_the_task_and_of_its_app_are_inside_and_other_apps_are_not(self):
        self.assertEqual(question_hold.inside_files(PAGES, ["apps/site/src/partials/footer.html", "apps/api/src/x.py"]),
                         ["apps/site/src/partials/footer.html"])

    def test_the_files_a_task_writes_come_from_its_plan_and_launch_admission(self):
        self.assertEqual(question_hold.task_files(built_for(), 7), sorted(PAGES))
        self.assertEqual(question_hold.named_files("see `apps/site/src/scss/_footer.scss`, and v1.2"), ["apps/site/src/scss/_footer.scss"])

    def test_a_report_on_the_shared_footer_of_the_pages_is_inside_and_one_on_the_api_is_not(self):
        inside = dict(title="Answer scope: footer", observed="apps/site/src/partials/footer.html lacks the mailto link", outcome="x")
        outside = dict(title="Answer scope: api", observed="services/api/src/auth.py lacks the role", outcome="x")
        self.assertEqual(question_hold.scope_inside(built_for(), 7, inside), ["apps/site/src/partials/footer.html"])
        self.assertEqual(question_hold.scope_inside(built_for(), 7, outside), [])

    def test_an_inside_report_is_refused_with_the_correction_route_and_no_finding_is_kept(self):
        store = MemoryStore()
        state = built_for()
        state.update(project="o/r", owner=dict(machine="m"))
        state["actions"][ACTION] = dict(epoch=1, issue=7, stage="qa")
        store.state = state
        for observation, kept in ((dict(title="Answer scope: footer", observed="apps/site/src/partials/footer.html lacks links", outcome="footer matches"), 0),
                                   (dict(title="Answer scope: api", observed="services/api/src/auth.py lacks role", outcome="role returned"), 1)):
            raw = json.dumps(observation).encode()
            digest = hashlib.sha256(raw).hexdigest()
            sent = dict(schema=1, operation="incidental", project="o/r", epoch=1, issue=7, stage="qa", cause=ACTION, target=digest, expires=5)
            cfg = dict(machine="m", witness=str(Path("/tmp/none") / "head"))
            with patch.object(incidental, "signed_report", return_value=(sent, digest, raw)), patch.object(incidental, "save_bytes", return_value=digest):
                if kept:
                    incidental.retain_worker_report(cfg, store, Path("/tmp/none"), ACTION, Path("/tmp/none/incidental-x.json"))
                else:
                    with self.assertRaisesRegex(Refused, "correct it in this Task"):
                        incidental.retain_worker_report(cfg, store, Path("/tmp/none"), ACTION, Path("/tmp/none/incidental-x.json"))
            self.assertEqual(len(store.state.get("incidentalFindings", {})), kept)

    def test_a_filing_is_refused_for_files_inside_the_task_and_accepted_for_files_outside_it(self):
        with self.assertRaisesRegex(Refused, "inside the Task's own files"):
            question_hold.verify_scope(*filing("`apps/site/src/partials/footer.html` and `apps/site/src/scss/_footer.scss`"), "approved")
        with self.assertRaisesRegex(Refused, "must name in its Scope the files"):
            question_hold.verify_scope(*filing("the footer"), "approved")
        question_hold.verify_scope(*filing("`services/api/src/footer.py` only"), "approved")
