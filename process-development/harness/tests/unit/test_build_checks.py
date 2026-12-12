import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock
from kit.runtime.build_checks import Refused, verify_build


class BuildChecksTests(unittest.TestCase):
    def test_project_build_commands_and_herdr_defaults_match_schema(self):
        overlay = Path(__file__).resolve().parents[2]/"integration/multipli/.process"
        project = json.loads((overlay/"project.json").read_text())
        properties = json.loads((overlay/"project.schema.json").read_text())["properties"]
        limits = properties["director"]["properties"]["settings"]["properties"]
        self.assertEqual(project["director"]["settings"]["adapter"],limits["adapter"]["const"])
        self.assertEqual(project["director"]["settings"]["sessionCap"],limits["sessionCap"]["default"])
        self.assertEqual((limits["adapter"]["default"],limits["sessionCap"]["default"]),("herdr",3))
        self.assertEqual(project["train"]["buildCommands"],[
            ["dotnet","build","-m:1","shared/Shared.sln"],["dotnet","build","-m:1","api/Api.sln"],["pnpm","typecheck"]])
        self.assertIn("buildCommands",properties["train"]["properties"])
        self.assertEqual([row["scheduler"] for row in project["loops"]],["Director Automations"])

    def test_train_cannot_select_its_own_build_policy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def git(*args):
                return subprocess.check_output(["git","-C",root,*args],text=True).strip()
            git("init","-qb","main")
            policy = root/".process/project.json"
            policy.parent.mkdir(parents=True)
            policy.write_text(json.dumps(dict(train=dict(buildCommands=[["false"]]))))
            git("add",".")
            git("-c","user.name=Fixture","-c","user.email=test@example.test","commit","-qm","base")
            base = git("rev-parse","HEAD")
            git("update-ref","refs/remotes/origin/main",base)
            policy.write_text(json.dumps(dict(train=dict(buildCommands=[["true"]]))))
            git("-c","user.name=Fixture","-c","user.email=test@example.test","commit","-qam","head")
            head = git("rev-parse","HEAD")
            binding = dict(slug="r/p",root=tmp,branch="main")
            run = Mock(return_value=(1,b"failed"))
            with self.assertRaisesRegex(Refused,"default branch"):
                verify_build(binding,head,head,"image",run=run)
            run.assert_not_called()
            result = verify_build(binding,base,head,"image",run=run)
            self.assertFalse(result["passed"])
            self.assertEqual(result["checks"][0]["command"],["false"])
