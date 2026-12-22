from pathlib import Path
import sys
import tempfile
import unittest
import runpy
import ast
import gzip
import html
import textwrap
from unittest.mock import patch

from kit.runtime.registration import project_validator_files
from kit.runtime.config import Refused


class OrdinaryMetadataWorkflowTests(unittest.TestCase):
    def test_success_supersedes_only_a_verified_legacy_metadata_failure_for_the_same_pr_head(self):
        import os
        kit=Path(__file__).resolve().parents[2]/"kit"
        template=(kit/"templates/ordinary-pr-metadata.yml").read_text()
        script=textwrap.dedent(template.split("  publish:\n",1)[1].split("        run: |\n",1)[1])
        functions=[node for node in ast.parse(script).body if isinstance(node,ast.FunctionDef) and node.name=="legacy_failures"]
        self.assertEqual(len(functions),1)
        prefix="pr-metadata/7/"
        url="https://github.com/o/r/actions/runs/"
        row=dict(context=prefix+"a"*64,state="failure",description="Metadata review required",
                 creator=dict(login="github-actions[bot]"),target_url=url+"17")
        rows=[[dict(row,context=prefix+"c"*64,state="success"),row],
              [dict(row,context=prefix+"c"*64),dict(row,context="tests"),dict(row,context=prefix+"d"*64,target_url=url+"18")]]
        def api(path,*,pages=False):
            if pages:
                self.assertEqual(path,"commits/head/statuses?per_page=100")
                return rows
            self.assertIn(path,("actions/runs/17","actions/runs/18"))
            return dict(path=".github/workflows/pr-metadata.yml",event="pull_request_target",head_sha="head",
                        pull_requests=[{"number":7 if path.endswith("/17") else 8}])
        context=dict(os=os,api=api,head="head",number=7,slug="o/r",re=__import__("re"))
        exec(compile(ast.Module(body=functions,type_ignores=[]),"<publisher>","exec"),context)
        with patch.dict(os.environ,GITHUB_SERVER_URL="https://github.com"):
            self.assertEqual(list(context["legacy_failures"]()),[row["context"]])

    def test_rerun_accepts_only_the_description_just_measured_on_the_original_target(self):
        import hashlib
        import json
        import os
        kit=Path(__file__).resolve().parents[2]/"kit"
        workflow=(kit/"templates/ordinary-pr-metadata.yml").read_text()
        start=workflow.index("          def current():")
        script=textwrap.dedent(workflow[start:workflow.index("          code=",start)])
        original=dict(number=7,head={"sha":"a"*40},base={"sha":"b"*40,"ref":"main","repo":{"full_name":"o/r"}},
                      body="old",draft=False,state="open")
        live=dict(original,body="corrected")
        digest=hashlib.sha256(json.dumps([live["body"],False]).encode()).hexdigest()
        with patch.dict(os.environ,GITHUB_RUN_ATTEMPT="2",DESCRIPTION=digest):
            for row,acceptable in ((live,True),(dict(live,body="changed again"),False),
                                   (dict(live,head={"sha":"c"*40}),False)):
                context=dict(api=lambda _:row,pull=original,number=7,slug="o/r",os=os,hashlib=hashlib,json=json)
                if acceptable:
                    exec(script,context)
                    self.assertEqual(context["pull"]["body"],"corrected")
                else:
                    with self.assertRaises(SystemExit):
                        exec(script,context)

    def test_corrected_description_replaces_its_failed_status_on_the_same_commit(self):
        kit=Path(__file__).resolve().parents[2]/"kit"
        publish=(kit/"templates/ordinary-pr-metadata.yml").read_text().split("  publish:\n",1)[1]
        snippet=publish.split('          api("statuses/"+head',1)
        body='api("statuses/"+head'+snippet[1].split('          comments=api',1)[0]
        statuses={}
        def api(path,method,record):
            statuses[record["context"]]=record["state"]
        import os
        with patch.dict(os.environ,GITHUB_SERVER_URL="https://github.com",GITHUB_RUN_ID="1"):
            for passed,revision in ((False,"original"),(True,"corrected")):
                exec(body,dict(api=api,passed=passed,revision=revision,number=7,head="a"*40,
                               slug="owner/repository",os=os))
        self.assertEqual(set(statuses.values()),{"success"})

    def test_upgrade_recognizes_9c4f302_validator_and_preserves_edits(self):
        original = Path(__file__).resolve().parents[1] / "fixtures/hosted/pr-metadata-9c4f302.py.gz"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            path = root / ".github/process-validator/pr-metadata.py"
            path.parent.mkdir(parents=True)
            path.write_bytes(gzip.decompress(original.read_bytes()))
            self.assertNotEqual(project_validator_files(root)[path], path.read_bytes())
            with path.open("ab") as out:
                out.write(b"\n")
            with self.assertRaisesRegex(Refused, "project validator differs"):
                project_validator_files(root)
            self.assertEqual(project_validator_files(root, strict=False)[path], project_validator_files(root.resolve(), strict=False)[path])

    def test_rendered_diagnostic_fits_the_hosted_comment_budget(self):
        kit = Path(project_validator_files.__code__.co_filename).resolve().parents[1]
        template = (kit/"templates/ordinary-pr-metadata.yml").read_text()
        python = textwrap.dedent(template.split("  publish:\n",1)[1].split("        run: |\n",1)[1])
        function = next(node for node in ast.parse(python).body if isinstance(node, ast.FunctionDef) and node.name == "render_report")
        namespace = {"html": html}
        exec(compile(ast.Module(body=[function],type_ignores=[]), "<publisher>", "exec"),namespace)
        self.assertEqual(namespace["render_report"]("A & B"),"A &amp; B")
        rendered = namespace["render_report"]("“A & B” " * 3000)
        self.assertLessEqual(len(rendered.encode()), 60200)
        rendered = namespace["render_report"]("'<&>" * 6000)
        self.assertLessEqual(len(rendered.encode()), 60200)
        self.assertIn("[report truncated]", rendered)

    def test_signed_review_stands_on_a_moved_base_when_action_and_receipt_record_the_same_one(self):
        script = Path(project_validator_files.__code__.co_filename).resolve().parents[1] / "scripts/pr-metadata.py"
        check = runpy.run_path(str(script))["recorded_security_review"]
        head, base = "a" * 40, "b" * 40
        pull = {"number": 1, "baseRefOid": base, "baseRef": {"target": {"oid": base}}}
        marker = {"assessor": "test", "verdict": "pass"}
        action = dict(pr=1, head=head, stage="security", status="settled", disposition="approved")
        receipt = dict(marker, action="a", review=3, head=head)
        state = {"actions": {"a": action}, "jobs": {"j": {"securityReview": receipt}}}
        covered = [False]
        def accepts():
            return check(state, pull, head, {"databaseId": 3}, marker, None, covered[0])
        self.assertFalse(accepts())
        action["reviewBase"] = receipt["base"] = base
        self.assertTrue(accepts())
        # the default branch moved: a PR the train's principal review covers keeps its pass for the head it reviewed;
        # any other PR counts the pass only on the base it was made on
        pull["baseRef"]["target"]["oid"] = "c" * 40
        self.assertFalse(accepts())
        covered[0] = True
        self.assertTrue(accepts())
        pull["baseRef"]["target"]["oid"] = base
        # a head that changed is another head: its review is owed again
        self.assertFalse(check(state, pull, "d" * 40, {"databaseId": 3}, marker, None, True))
        # a receipt and its action that disagree about the base they were made on count for nothing
        receipt["base"] = "c" * 40
        self.assertFalse(accepts())
        receipt["base"] = base
        covered[0] = False
        # an existing PR the process adopted keeps its receipt on its inventory entry
        pull["baseRef"]["target"]["oid"] = base
        state = {"actions": {"a": action}, "migrationInventory": {"412": {"securityReview": receipt}}}
        self.assertTrue(accepts())
        receipt["head"] = "d" * 40
        self.assertFalse(accepts())

    def test_staged_hosted_validator_routes_an_inherited_train_prefix_to_train_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            staged = root / "scripts"
            staged.mkdir()
            for source, content in project_validator_files(root).items():
                if source.parent.name == "process-validator":
                    (staged / source.name).write_bytes(content)
            # The hosted runner has the staged folder alone: no kit on the path, nothing of the kit already imported.
            kit = str(Path(project_validator_files.__code__.co_filename).resolve().parents[1])
            clean = [entry for entry in sys.path if not str(Path(entry or ".").resolve()).startswith(kit)]
            modules = {name: module for name, module in sys.modules.items() if name not in ("agent_logs", "narrow_check", "train_project")}
            with patch.object(sys, "path", clean), patch.dict(sys.modules, modules, clear=True):
                helper = runpy.run_path(str(staged / "train_project.py"))
                project = helper["effective_project"]({"repository": {"slug": "o/r"}})
                validator = runpy.run_path(str(staged / "pr-metadata.py"))
            settings = validator["settings_of"](project)
            pull = {"number": 1, "headRefOid": "f" * 40, "headRefName": "train/fixture", "body": ""}
            with patch.dict(validator["validate"].__globals__, {"validate_train": lambda *args: (0, ["train"])}):
                self.assertEqual(validator["validate"]("o/r", pull, "main", {}, settings), (0, ["train"]))

    def test_required_review_does_not_accept_scanning_as_a_signed_review(self):
        script = Path(project_validator_files.__code__.co_filename).resolve().parents[1] / "scripts/pr-metadata.py"
        tools = runpy.run_path(str(script))
        self.assertFalse(tools["security_review_complete"](True, "failed", True, False))
        self.assertFalse(tools["security_review_complete"](True, "not run", True, False))
        self.assertTrue(tools["security_review_complete"](True, "passed", False, False))
        self.assertTrue(tools["security_review_complete"](True, "not run", False, True))

    def test_authenticated_security_check_requires_its_provider_and_exact_dynamic_definition(self):
        script = Path(project_validator_files.__code__.co_filename).resolve().parents[1] / "scripts/pr-metadata.py"
        check = runpy.run_path(str(script))["trusted_security_check"]
        head = "b" * 40
        run = {"name": "Analyze (python)", "id": 12, "head_sha": head, "app": {"id": 15368},
               "details_url": "https://github.com/o/r/actions/runs/4/job/12", "check_suite": {"id": 9}}
        info = {"head_sha": head, "repository": {"full_name": "o/r"}, "event": "dynamic",
                "path": "dynamic/github-code-scanning/codeql", "check_suite_id": 9}
        with patch.dict(check.__globals__, {"gh": lambda *args: info}):
            self.assertTrue(check("o/r", head, run, {}))
            info["path"] = ".github/workflows/other.yml"
            self.assertFalse(check("o/r", head, run, {}))
        self.assertFalse(check("o/r", head, dict(run, app={"id": 999}), {}))

    def test_known_legacy_workflow_is_replaced_with_base_validation_and_separate_publication(self):
        original=Path(__file__).resolve().parents[1]/"fixtures/hosted/pr-metadata.workflow.txt"
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            workflow=root/".github/workflows/pr-metadata.yml"
            workflow.parent.mkdir(parents=True)
            workflow.write_bytes(original.read_bytes())
            result=project_validator_files(root)[workflow].decode()
            validation,publish=result.split("\n  publish:\n",1)
            self.assertIn("pull_request_target:",validation)
            self.assertIn("ref: ${{ github.sha }}",validation)
            self.assertIn('os.environ["GITHUB_REF"] != "refs/heads/" + branch',validation)
            self.assertIn("pull-requests: read",validation)
            self.assertNotIn(": write",validation)
            self.assertNotIn("actions/checkout",publish)
            self.assertIn("pull-requests: write",publish)
            self.assertIn("statuses: write",publish)
            self.assertIn('f"pr-metadata/{number}"', publish)
            self.assertIn('"success" if passed else "failure"', publish)
            self.assertLess(publish.index('api("statuses/"'), publish.index('comments=api('))

    def test_pinned_commands_keep_the_same_release_and_digest_across_reinstall(self):
        original = Path(__file__).resolve().parents[1] / "fixtures/hosted/pr-metadata-pinned.workflow.txt"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            workflow = root / ".github/workflows/pr-metadata.yml"
            workflow.parent.mkdir(parents=True)
            workflow.write_bytes(original.read_bytes())
            assets = project_validator_files(root)
            self.assertFalse(any(path.parent.name == "commands" for path in assets))
            self.assertIn(b'KIT_TAG: "process-kit-6dffa286"', assets[workflow])
            self.assertIn(b'KIT_SHA256: "6e809a59f5ddae83155cc017c82835df57737890ad90a26aea873659d6597a8c"', assets[workflow])
            workflow.write_bytes(assets[workflow])
            self.assertEqual(assets, project_validator_files(root))
