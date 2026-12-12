"""Verify Task creation and replay against the private disposable GitHub repository."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import uuid

from kit.runtime.task_create import create_task
from kit.runtime.dispatch import new_state
from copy import deepcopy


class Store:
    def __init__(self, slug):
        self.tip = 0
        self.state = new_state(slug)
        self.state.update(owner=dict(machine="fixture", terminal="fixture"), epoch=1)

    def read(self):
        return self.tip, deepcopy(self.state)

    def append(self, tip, state):
        if tip != self.tip:
            raise AssertionError("unexpected concurrent fixture writer")
        self.state = deepcopy(state)
        self.tip += 1


class HostedCreationTests(unittest.TestCase):
    def test_native_github_mutation_creates_exactly_one_typed_child_with_requested_fields(self):
        slug = os.environ["PROCESS_VETTING_HOSTED_REPO"]
        output = Path(os.environ["PROCESS_VETTING_HOSTED_EVIDENCE"])
        scratch = Path.home()/".process/vetting/scratch"
        self.assertTrue(output.resolve().is_relative_to(scratch.resolve()))
        def gh(*args):
            return subprocess.check_output(["gh", *args], text=True, timeout=90).strip()
        repo = json.loads(gh("repo", "view", slug, "--json", "nameWithOwner,isPrivate,isArchived"))
        self.assertTrue(repo["isPrivate"] and not repo["isArchived"])
        self.assertEqual(slug, repo["nameWithOwner"])
        self.assertTrue(slug.split("/")[1].startswith("herdr-process-vetting-"))
        run = uuid.uuid4().hex
        milestone = "Task filing rehearsal " + run
        api = "repos/" + slug
        result = json.loads(gh("api", "--method", "POST", api + "/milestones", "-f", "title=" + milestone))
        self.addCleanup(gh, "api", "--method", "PATCH", api + "/milestones/" + str(result["number"]), "-f", "state=closed")
        url = gh("issue", "create", "--repo", slug, "--type", "Requirement", "--title", "Disposable Requirement " + run,
                 "--body", "Verify the parent of one synthetic Task.")
        parent = int(url.rsplit("/", 1)[1])
        self.addCleanup(gh, "issue", "close", str(parent), "--repo", slug)
        store = Store(slug)
        spec = dict(title="Disposable Task " + run, body="Verify the original Task text.", labels=["documentation"],
                    milestone=milestone, blockers=[])
        def measure(binding, number, *, adding):
            children = json.loads(gh("api", f"{api}/issues/{number}/sub_issues"))
            return dict(overLimit=len(children) >= 10, otherIteration=[])
        with tempfile.TemporaryDirectory(dir=scratch) as tmp:
            args = (dict(witness=tmp + "/head", machine="fixture"), store, dict(slug=slug), parent, spec, lambda:True)
            try:
                first = create_task(*args, measure=measure)
                self.assertEqual(create_task(*args, measure=measure), first)
                task = json.loads(gh("api", f'{api}/issues/{first["number"]}'))
                self.assertEqual(task["type"]["name"], "Task")
                self.assertEqual(task["milestone"]["title"], milestone)
                self.assertEqual([label["name"] for label in task["labels"]], spec["labels"])
                self.assertEqual(task["title"], spec["title"])
                self.assertTrue(task["body"].endswith(spec["body"]))
                children = json.loads(gh("api", f"{api}/issues/{parent}/sub_issues"))
                self.assertEqual([r["number"] for r in children], [first["number"]])
                output.write_text(json.dumps(dict(repository=slug, parent=parent, task=first["number"], replayCount=1)))
            finally:
                for child in json.loads(gh("api", f"{api}/issues/{parent}/sub_issues")):
                    if child["title"] == spec["title"]:
                        gh("issue", "close", str(child["number"]), "--repo", slug)
