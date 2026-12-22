"""A published Task whose pull request body still labels rows and gates "BLOCKED" for a publication that has since
happened is not Complete: its QA record is sent back to the QA analyst, once, before any delivery review reads it. A
Not Ready verdict is counted with the findings it carries."""
from contextlib import nullcontext
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime import delivery_publish
from kit.runtime.plans import save_bytes
from kit.runtime.task_completion import complete_task
from kit.runtime.task_publication import TaskPublication

HEAD = "a" * 40
STALE = """## QA matrix

| Row | Command | Head | Exit | Summary | Result |
| --- | --- | --- | --- | --- | --- |
| infra-policy | `pnpm check:infra` | %s | 0 | static check | PASS |
| typecheck | `pnpm typecheck` | %s | none | no local result reported | BLOCKED: hosted CI pending publication |
| lint | `pnpm lint` | %s | none | no local result reported | BLOCKED: hosted CI pending publication |

## Independent QA report

Pre-publication QA. Hosted CI and mergeability await publication.

| Gate | Result | Evidence |
| --- | --- | --- |
| G1 | BLOCKED | Local git rev-parse verified the head. PR head comparison pending publication. |
| G2 | PASS | Candidate checks freshly executed. |
| G13 | BLOCKED | Full project matrix awaits hosted CI. |
""" % (HEAD, HEAD, HEAD)
CURRENT = STALE.replace("BLOCKED: hosted CI pending publication","PASS").replace(
    "| BLOCKED | Local git rev-parse verified the head. PR head comparison pending publication.","| PASS | Verified on the PR head.").replace(
    "| BLOCKED | Full project matrix awaits hosted CI.","| PASS | Hosted CI passed on the head.")


def completion(body,tmp):
    storage = Path(tmp)/"qa"
    qa = dict(issue=7,head=HEAD,report=body,plan="p",criteria=[dict(criterion="Met",evidence="2 tests passed")])
    digest = save_bytes(storage,json.dumps(qa).encode())
    state = dict(tasks={"7":dict(publication=dict(pr=77,head=HEAD),qaReceipt="approval",approvedPlan="p")},
                 actions={"approval":dict(stage="qa",disposition="approved",assessment=digest)})
    binding = dict(branch="main",project=dict(tracker=dict(completion=dict(status="Complete",finished=["Complete","Ready"]),
                                                           openStatuses=["In Progress"])))
    pull = dict(base="main",baseOid="b"*40,state="OPEN",body=body,head=HEAD,unresolved=[],pendingChecks=[],
                reviewedHead=True,mergeable="MERGEABLE",checkRollup="SUCCESS")
    source = dict(criteria=[dict(number=1,text="Met")],criterionProblems=[],qaRecords={})
    packet = dict(pull=pull,task=source,metadata=dict(current=True,valid=True),qaGate=dict(required=True,passed=True),
                  exemptions=dict(required=False),trunk=dict(required=False),provenance=dict(exit=0))
    status = Mock(return_value="In Progress")
    write = Mock(side_effect=lambda *_:setattr(status,"return_value","Complete"))
    result = complete_task(binding,state,7,storage,storage,Mock(),inspect=Mock(return_value=pull),
                           evidence=Mock(return_value=source),measure=Mock(return_value=packet),ledger=Mock(),
                           metadata=Mock(return_value=dict(current=True,evidence=dict(risk=dict(intermediate=dict(verdict="not required"))))),
                           checkout=nullcontext,current_status=status,write=write)
    return result,write


class StaleQaRecordTests(unittest.TestCase):
    def test_a_published_description_that_still_says_blocked_pending_publication_is_not_complete(self):
        with tempfile.TemporaryDirectory() as tmp:
            result,write = completion(STALE,tmp)
            self.assertEqual(result["next"],"refresh-qa-record")
            self.assertEqual(result["rows"],["typecheck","lint","G1","G13"])
            write.assert_not_called()

    def test_a_record_that_names_what_passed_completes_and_a_real_blocked_row_is_left_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            result,write = completion(CURRENT,tmp)
            self.assertEqual(result["next"],"complete")
            write.assert_called_once()
        with tempfile.TemporaryDirectory() as tmp:
            result,_ = completion(CURRENT.replace("| PASS | Candidate checks freshly executed.",
                                                  "| BLOCKED | No Azure subscription is available to this run."),tmp)
            # Whatever a row says about why, a BLOCKED row is unsettled: QA is asked once and names the reason.
            self.assertEqual(result["next"],"refresh-qa-record")

    def test_the_process_sends_the_record_to_qa_once_and_decides_when_it_comes_back_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = dict(next="refresh-qa-record",pr=77,head=HEAD,rows=["typecheck","G1"],digest="d"*64)
            state = dict(project="o/r",epoch=1,owner=dict(machine="m"),actions={},stages={},
                         tasks={"7":dict(stage="verify-task-completion",active=None,publication=dict(pr=77,head=HEAD),
                                         prReceipt="old",qaReceipt="q",historyBaseline=dict(remaining=dict(qa=3,completion=3)))})
            store = Mock()
            store.read.side_effect = lambda:("tip",deepcopy(state))
            store.append.side_effect = lambda tip,live:state.update(live)
            job = TaskPublication(dict(machine="m",witness=tmp+"/head",worktree=tmp),store,lambda:True)
            try:
                with patch("kit.runtime.task_publication.project_binding",return_value=dict(slug="o/r")):
                    job.advance(complete=lambda *args:result)
                    task = state["tasks"]["7"]
                    self.assertEqual(task["stage"],"qa")
                    self.assertEqual((task["rechecks"]["qa"],task["rechecks"]["completion"]),(result["digest"],result["digest"]))
                    # QA answered and the same rows are still BLOCKED: the process does not ask a second time, and the Task completes with the record as written.
                    state["actions"]["again"] = dict(gateEvidence=result["digest"])
                    state["stages"]["7/qa"] = ["again"]
                    task.update(stage="verify-task-completion",rechecks={})
                    job.advance(complete=lambda *args:result)
                self.assertEqual(state["tasks"]["7"]["stage"],"verify-task-completion")
            finally:
                job.close()


class NotReadyFindingsTests(unittest.TestCase):
    def test_a_not_ready_verdict_is_counted_with_each_finding_it_carries(self):
        queue = importlib.util.spec_from_file_location("review_queue",Path(delivery_publish.__file__).parents[1]/"scripts"/"review-queue.py")
        module = importlib.util.module_from_spec(queue)
        queue.loader.exec_module(module)
        answer = dict(findings=["Criterion 4: the QA matrix rows typecheck and lint still say BLOCKED.",
                                "G17: the delivery check row still says pending publication."],
                      checks=["Verified the head with git rev-parse."])
        posted = {}
        def run(args,**kwargs):
            posted["text"] = Path(args[args.index("--comment-file")+1]).read_text()
            record = dict(issue=7,verdict="Not Ready",head=HEAD,pr=[dict(number=77,head=HEAD)],result="done",read_back="Not Ready")
            return Mock(returncode=0,stdout=json.dumps(record))
        action = dict(issue=7,pr=77,head=HEAD)
        with patch.object(delivery_publish,"review_checkout",return_value=nullcontext(dict(root="/tmp"))), \
                patch.object(delivery_publish,"verdict_name",return_value="Not Ready"), \
                patch.object(delivery_publish.subprocess,"run",side_effect=run):
            delivery_publish.write_verdict(dict(),action,answer,"Not Ready",False)
        comment = [dict(createdAt="2026-12-22T10:00:00Z",url="u",
                        body=posted["text"]+"\n<!-- review-verdict head=%s verdict=Not Ready at=2026-12-22T10:00:00Z -->\n" % HEAD)]
        marker,_ = module.last_review(comment,"Not Ready")
        self.assertEqual(len(marker["findings"]),2)
