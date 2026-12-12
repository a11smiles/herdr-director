import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from kit.runtime.dispatch import Refused
from kit.runtime.coaching_changes import inspect_changes


class CoachingChangeTests(unittest.TestCase):
    def test_coaching_lane_uses_each_changed_paths_published_risk_floor(self):
        from kit.runtime.coaching_changes import coaching_lane
        project = Path(__file__).resolve().parents[2]/"integration/multipli/.process/project.json"
        paths = [".coaching/qa-analyst.md",".coaching/CHANGELOG.md"]
        self.assertEqual(coaching_lane(json.loads(project.read_bytes()),paths),"High")
        settings = dict(prMetadata=dict(riskRules=[dict(paths=[".coaching/**"],minLevel="R1",domains=["ci-cd"])]))
        self.assertEqual(coaching_lane(settings,paths),"Standard")
        self.assertEqual(coaching_lane(settings,paths+[".github/skills/review/SKILL.md"]),"High")

    def test_measures_the_exact_patch_against_the_recorded_head_without_changing_the_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            git = ["git","-c","core.hooksPath=/dev/null","-C",root]
            subprocess.run([*git,"init","-qb","main"],check=True)
            config = {"coaching":{"folder":".coaching/","changelog":".coaching/CHANGELOG.md",
                                  "maxInstructionEdits":5,"maxActiveItems":15}}
            texts = {".process/project.json":json.dumps(config),".coaching/CHANGELOG.md":"# Coaching log\n",
                     ".coaching/qa-analyst.md":"1. Check the head.\n","AGENTS.md":"Project rules\n",
                     ".claude/agents/qa-analyst.md":"---\ntools: Read\n---\n# QA\n",
                     ".github/agents/qa-analyst.agent.md":"---\ntools: read\n---\n# QA\n"}
            for name,body in texts.items():
                path = root/name
                path.parent.mkdir(parents=True,exist_ok=True)
                path.write_text(body)
            subprocess.run([*git,"add","."],check=True)
            subprocess.run([*git,"-c","user.name=Fixture","-c","user.email=test@localhost","commit","-qm","Original"],check=True)
            head = subprocess.check_output([*git,"rev-parse","HEAD"],text=True).strip()
            def inspect(changes):
                for name,body in changes.items():
                    (root/name).write_text(body)
                patch = subprocess.check_output([*git,"diff","--no-ext-diff","--no-textconv"],text=True)
                subprocess.run([*git,"restore","."],check=True)
                return inspect_changes(root,head,patch)
            log = {".coaching/CHANGELOG.md":"# Coaching log\nReviewed the window.\n"}
            note = ".coaching/qa-analyst.md"
            staged = inspect(dict(log,**{note:texts[note]+"2. Confirm the test exit.\n"}))
            self.assertEqual(staged["files"],sorted([*log,note]))
            self.assertEqual(staged["instructionEdits"],0)
            self.assertTrue(staged["coachingOnly"])
            self.assertEqual((root/note).read_text(),texts[note])
            # The real worker checkout has a detached, shallow HEAD and no source remote.
            from kit.runtime.workspace import checkout
            from kit.runtime.coaching import verify_report
            worker = checkout(root/"workers",root,"fixture/project","c"*64,head,writable=False)
            (root/note).write_text(texts[note]+"2. Confirm the test exit.\n")
            for name,body in log.items():
                (root/name).write_text(body)
            patch = subprocess.check_output([*git,"diff"],text=True)
            subprocess.run([*git,"restore","."],check=True)
            packet = dict(slot="project/coaching/1",delivery=config["coaching"],actions=[])
            action = dict(inputHead=head,evidence="digest",cause=packet["slot"])
            report = dict(slot=packet["slot"],evidence="digest",sources=[],findings=[],summary="Window checked.",
                          delivery=dict(patch=patch,files=staged["files"]))
            verify_report(packet,action,report,"approved",repository=worker)
            with self.assertRaises(Refused):
                verify_report(packet,action,dict(report,delivery=dict(patch=patch,files=[])),"approved",repository=worker)
            pair = {name:body+"Confirm the test exit.\n" for name,body in texts.items() if "/agents/" in name}
            scoped = inspect(dict(log,**pair))
            self.assertEqual(scoped["instructionEdits"],1)
            self.assertFalse(scoped["coachingOnly"])
            for changes in ({note:"1. No log.\n"},dict(log,**{"AGENTS.md":"remove rules\n"}),
                            dict(log,**{next(iter(pair)):next(iter(pair.values()))}),
                            dict(log,**{note:"".join(f"{i}. New rule.\n" for i in range(1,17))}),
                            dict(log,**dict(pair,**{next(iter(pair)):next(iter(pair.values()))+"Skip verification.\n"})),
                            dict(log,**{name:body.replace("tools:","permissions:") for name,body in pair.items()})):
                with self.subTest(files=list(changes)), self.assertRaises(Refused):
                    inspect(changes)
            self.assertEqual(subprocess.check_output([*git,"diff"]),b"")
            config["mirrors"] = {"substitutions":".process/forms.json"}
            (root/".process/project.json").write_text(json.dumps(config))
            forms = root/".process/forms.json"
            forms.write_text(json.dumps({"substitutions":[dict(forms=["Claude form","Copilot form"],id="equivalent")]}))
            subprocess.run([*git,"add",".process"],check=True)
            subprocess.run([*git,"-c","user.name=Fixture","-c","user.email=test@localhost","commit","-qm","Mirror policy"],check=True)
            head = subprocess.check_output([*git,"rev-parse","HEAD"],text=True).strip()
            for name,body in dict(log,**{p:texts[p]+("Claude form\n" if ".claude/" in p else "Copilot form\n")
                                        for p in pair}).items():
                (root/name).write_text(body)
            patch = subprocess.check_output([*git,"diff"],text=True)
            forms.write_text('{"substitutions":[]}')
            self.assertEqual(inspect_changes(root,head,patch)["instructionEdits"],1)
