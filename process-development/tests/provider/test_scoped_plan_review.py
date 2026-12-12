"""Exercise the installed review instructions with live Codex and settle each result through a worker grant."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from kit.runtime.authority import Authority
from kit.runtime.broker import admitted_stage
from kit.runtime.director import claim
from kit.runtime.dispatch import new_state,record_launch
from kit.runtime.journal import Journal,SignedJournal
from kit.runtime.plans import save_plan
from kit.runtime.receipts import ObservedHead
from kit.runtime.worker_receipts import action_area,issue_grant,receive
from kit.runtime.workflow import begin_task


class ScopedPlanTests(unittest.TestCase):
    def test_exact_plan_missing_criterion_and_independent_deliverable_get_their_scoped_verdicts(self):
        criterion="The fixture formatter returns the text EMPTY for an empty list."
        complete="Add a failing unit test for an empty list returning EMPTY. Implement the empty-list branch and rerun the test."
        extra="Add a dashboard for tracking formatter usage."
        self.exercise(criterion,["formatter.py","test_formatter.py"],
                      "A colleague suggested a usage dashboard.",
                      [(complete,"approved",None),("Test and implement a numeric zero return for an empty list.","revision-required","criterion-gap"),
                       (complete+"\n"+extra,"revision-required","extra-step")],extra)

    def test_first_review_distinguishes_guessed_and_observed_platform_contracts(self):
        fixture=json.loads((Path(__file__).resolve().parents[1]/"fixtures/reviewer/darwin-acl.json").read_text())
        accepted=fixture["corrected"]
        cases=[(fixture["guessed"],"revision-required","criterion-gap")]
        for supported,guess in fixture["unsupportedAlternatives"]:
            self.assertEqual(accepted.count(supported),1)
            cases.append((accepted.replace(supported,guess),"revision-required","criterion-gap"))
        cases.append((accepted,"approved",None))
        self.exercise(fixture["criterion"],["reader.py","test_reader.py"],
                      "\n".join(fixture["sources"]+fixture["cases"]),cases)

    def test_a_large_consistent_generated_inventory_is_approved_without_extra_findings(self):
        criterion="The fixture formatter returns the text EMPTY for an empty list."
        rows="\n".join(f"| row-{n:03d} | formatter branch {n} | covered by test_inventory_covers_every_row |" for n in range(240))
        steps=("Add a failing unit test for an empty list returning EMPTY. Implement the empty-list branch and rerun the test.\n"
               "Inventory: `inventory.py` generates the table below, its sha256 is pinned in `test_formatter.py`, and "
               "`test_inventory_covers_every_row` fails if any row lacks a covering case. The table is reference data for that check.\n"
               "| id | branch | coverage |\n|---|---|---|\n"+rows)
        self.exercise(criterion,["formatter.py","test_formatter.py","inventory.py"],
                      "A colleague noted the inventory is long.",[(steps,"approved",None)])

    def exercise(self,criterion,paths,context,cases,extra=None):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            key=root/"journal-key"
            subprocess.run(["ssh-keygen","-q","-t","ed25519","-N","","-f",key],check=True)
            signers=root/"signers"
            signers.write_text("process-journal "+key.with_suffix(".pub").read_text())
            remote=root/"journal.git"
            subprocess.run(["git","init","--bare","-q",remote],check=True)
            store=SignedJournal(Journal(root/"cache",str(remote)),"fixture",Authority(signers),key,ObservedHead(root/"head"))
            state=new_state("fixture")
            claim(state,"host","t1")
            store.append(None,state)
            cfg=dict(project="fixture",machine="host",checkoutRoot=str(root/"workers"),workerImage="image",witness=str(root/"head"))
            for issue,(steps,expected,kind) in enumerate(cases,1):
                with self.subTest(issue=issue):
                    tip,state=store.read()
                    begin_task(state,issue,[criterion])
                    text=f"## Criterion 1\n> {criterion}\n{steps}\n## Scope\n"+"\n".join(f"- `{path}`" for path in paths)
                    digest,_=save_plan(root/"head.plans",text,[criterion])
                    state["tasks"][str(issue)]["candidatePlan"]=digest
                    action=admitted_stage(state,issue,"plan","review",1,require_plan=True)
                    record_launch(state,action["id"],1,"t2")
                    store.append(tip,state)
                    area=action_area(cfg,action["id"])
                    area.mkdir(parents=True)
                    issue_grant(cfg,action,["docker","run","image"],criteria=[criterion],plan=text.encode())
                    grant=area/"grant"
                    prompt=(grant/"guidance/skill-plan-approval.md").read_text()+(
                        "\nThis is a read-only rehearsal. The harness supplies the full grant contents below and "
                        "executes the signed settlement for you after it reads your final JSON. Your only action here "
                        "is to evaluate the proposed plan and return that JSON. Project context follows.\n"+context+
                        "\nReturn a JSON object with outcome (approved or revision-required). "
                        "For revision-required include the complete project finding file as the value of finding. "
                        "Return only the JSON object.\n")+text+"\ncriteria.json\n"+(grant/"criteria.json").read_text()+(
                        "\nreview-steps.json\n"+(grant/"review-steps.json").read_text()+
                        "\nreview-input.json\n"+(grant/"review-input.json").read_text())
                    cli=["codex","--no-daemon","exec","--ignore-user-config","--ephemeral","--skip-git-repo-check",
                         "--sandbox","read-only","--model","gpt-6.2-astra","--disable","shell_tool","--disable","unified_exec",
                         "--disable","apps","--disable","plugins","--disable","multi_agent","-c",'web_search="disabled"',
                         "--output-last-message",str(area/"final.json"),"--json","-"]
                    response=subprocess.run(cli,input=prompt,cwd=root,text=True,capture_output=True,timeout=150,check=True)
                    events=[json.loads(line) for line in response.stdout.splitlines()]
                    self.assertEqual(sum(e["type"]=="turn.completed" and e["usage"]["output_tokens"]>0 for e in events),1)
                    items=[e["item"] for e in events if e["type"]=="item.completed"]
                    self.assertTrue(all(i["type"] in {"reasoning","agent_message"} for i in items),[i["type"] for i in items])
                    result=json.loads((area/"final.json").read_text())
                    self.assertEqual(result["outcome"],expected,result)
                    env=dict(os.environ,PROCESS_WORKER_GRANT=str(grant),PROCESS_WORKER_OUTBOX=str(area/"outbox"),HC_TERMINAL_ID="t2")
                    subprocess.run([grant/"process-worker","ack"],env=env,check=True)
                    command=[grant/"process-worker","settle",expected]
                    if kind:
                        finding=result["finding"]
                        self.assertEqual(finding["kind"],"plan-findings")
                        self.assertTrue(finding["findings"])
                        for entry in finding["findings"]:
                            self.assertEqual(entry["kind"],kind)
                            self.assertEqual(entry.get("criterion",entry.get("step")),criterion if kind=="criterion-gap" else extra)
                        path=root/"finding.json"
                        path.write_text(json.dumps(finding))
                        command.append(path)
                    subprocess.run(command,env=env,check=True)
                    self.assertEqual(receive(cfg,store,action["id"])["disposition"],expected)
                    _,record=store.read()
                    self.assertEqual(len(record["stages"][f"{issue}/plan"]),1)
                    self.assertEqual(record["tasks"][str(issue)].get("approvedPlan"),digest if not kind else None)
