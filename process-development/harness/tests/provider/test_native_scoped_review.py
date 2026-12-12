"""Submit and revise through the owning broker, using the existing Codex provider account."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"project_adoption"))
import test_native_review_permits
from review_account import account_command


class NativeScopeReviewTests(unittest.TestCase):
    def test_new_sessions_review_the_written_outcome_and_remove_only_extra_work(self):
        criterion = "Formatting an empty list returns the literal text EMPTY."
        extra = "Build a usage dashboard."
        corrected = "Test that format([]) equals 'EMPTY'. Implement that empty-list result and rerun the test."
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp)
            # The disposable worker settles its own grant. Model inference uses the existing
            # host account so no provider credentials enter the worker's checkout or image.
            (source/"Dockerfile").write_text("FROM process-vetting-harnesses:disposable\n"
                "ENV PATH=/review-test:$PATH\nCOPY --chmod=755 reviewer /review-test/codex\n")
            (source/"reviewer").write_text("""#!/bin/sh
set -eu
cd /run/process-grant
./process-worker ack
i=0
while [ ! -f provider-answer.json ]; do
    i=$((i+1))
    [ "$i" -lt 180 ] || exit 1
    sleep 1
done
node -e 'const fs=require("fs"),text=JSON.parse(fs.readFileSync("provider-answer.json"));
 const {subject}=require("./packet.json"),{evidence}=require("./assignment-evidence.json");
 fs.writeFileSync("/tmp/report.json",JSON.stringify({subject,evidence,text}));
 console.log(text.split("\\n")[0]==="VERDICT: APPROVED"?"approved":"revision-required")' >/tmp/outcome
./process-worker settle "$(cat /tmp/outcome)" /tmp/report.json
""")
            image = subprocess.check_output(["docker","build","--pull=false","--quiet",source],text=True).strip()
            for steps,verdict,quote in ((corrected,"approved",None),("Implement and test returning 'NOTHING' for [].",
                                        "rejected",criterion),(corrected+"\n"+extra,"rejected",extra)):
                with self.subTest(verdict=verdict,quote=quote),self.registered_project(image) as fixture:
                    repo=fixture.repo
                    repo.set_issue("[tooling] Review formatter behavior",fixture.fixture["body"]([criterion]))
                    seen=set()
                    for version,(op,body,expected,finding) in enumerate((
                            ("submit","Return 'NONE' for []. Test that literal.","rejected",criterion),
                            ("revise",steps,verdict,quote)),1):
                        plan=f"## Criterion 1\n> {criterion}\n{body}\n\n## Scope\n- `formatter.py`\n- `test_formatter.py`\n"
                        with ThreadPoolExecutor(max_workers=1) as executor:
                            run=executor.submit(repo.run,op,str(repo.number),repo.plan_file(plan),"--timeout","180",
                                command=account_command(fixture.home,fixture.native),timeout=210)
                            workers=Path(fixture.director_config["checkoutRoot"])
                            deadline=time.monotonic()+150
                            while not run.done():
                                new=set(workers.glob("*/grant/packet.json"))-seen
                                if new:
                                    packet_path,=new
                                    seen.add(packet_path)
                                    self.evaluate(packet_path,source)
                                    break
                                self.assertLess(time.monotonic(),deadline,"broker did not dispatch the reviewer")
                                time.sleep(.2)
                            result=run.result()
                        self.assertEqual(result.code,5 if version==2 and expected=="rejected" else 0,result.err)
                        record=json.loads(Path(repo.path().out.strip()).read_text())
                        review,=record["versions"][-1]["reviews"]
                        self.assertEqual(review["result"],expected,review["text"])
                        if finding:
                            self.assertIn(finding,review["text"])
                        action=fixture.store.read()[1]["actions"][review["receipt"]]
                        self.assertEqual((action["status"],action["assignedAgent"]),
                                         ("settled",dict(harness="codex",model="gpt-6.2-astra")))
                    self.assertEqual(len(seen),2)
                    self.assertFalse(repo.codex_calls())

    @staticmethod
    @contextmanager
    def registered_project(image):
        fixture=test_native_review_permits.ProtectedReviewTests()
        fixture.image=image
        try:
            fixture.setUp()
            fixture.repo.base({".process/project/review-dispositions.json":"{}"})
            registration,=(fixture.home/".process/brokers").glob("*.json")
            config=json.loads(registration.read_bytes())
            config["targets"]["plan"]=dict(role="codex-plan-reviewer",harness="codex",model="gpt-6.2-astra")
            registration.write_text(json.dumps(config))
            yield fixture
        finally:
            fixture.doCleanups()

    def evaluate(self,packet_path,source):
        prompt=json.loads(packet_path.read_bytes())["prompt"]
        answer=source/"last-message"
        response=subprocess.run(["codex","--no-daemon","exec","--ignore-user-config","--ephemeral",
            "--skip-git-repo-check","--sandbox","read-only","--model","gpt-6.2-astra","--disable","shell_tool",
            "--disable","unified_exec","--disable","apps","--disable","plugins","--disable","multi_agent",
            "-c",'web_search="disabled"',"--output-last-message",answer,"--json","-"],
            input=prompt,text=True,cwd=source,capture_output=True,timeout=150,check=True)
        events=[json.loads(line) for line in response.stdout.splitlines()]
        self.assertEqual(sum(e["type"]=="turn.completed" and e["usage"]["output_tokens"]>0 for e in events),1)
        pending=packet_path.with_name("provider-answer.tmp")
        pending.write_text(json.dumps(answer.read_text().strip()))
        pending.replace(packet_path.with_name("provider-answer.json"))
