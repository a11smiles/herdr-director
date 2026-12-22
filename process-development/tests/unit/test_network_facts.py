"""A worker runs offline, so the process resolves the action tags a plan names to commit SHAs and attaches them
(runtime/network_facts); a worker that needs another asks in its outbox and the same stage is dispatched again."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import copy
import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace

from kit.runtime import network_facts
from kit.runtime.dispatch import new_state

SHA = "a" * 40
OTHER = "b" * 40


def gateway(table, calls):
    def run(argv, **kwargs):
        calls.append(argv[2])
        sha = table.get(argv[2].split("/commits/")[1])
        return SimpleNamespace(returncode=0 if sha else 1, stdout=(sha or "") + "\n")
    return run


class NetworkFactsTests(unittest.TestCase):
    def setUp(self):
        network_facts._memo.clear()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)

    def test_references_name_unpinned_actions_once_and_skip_a_sha_or_a_plain_address(self):
        text = ("uses: org-a/setup@v4 and org-a/setup@v4, org-b/tool/sub@v1.2 # org-c/pinned@" + SHA
                + " mail me at someone@example.test")
        self.assertEqual(network_facts.references(text), [("org-a/setup", "v4"), ("org-b/tool", "v1.2")])

    def test_resolve_keeps_only_a_validated_sha_remembers_it_and_stops_at_its_limits(self):
        calls = []
        run = gateway({"v4": SHA, "v5": "not-a-sha"}, calls)
        rows = network_facts.resolve([("org-a/setup", "v4"), ("org-a/setup", "v5")], cache=self.dir, run=run,
                                     sleep=lambda seconds: None)
        self.assertEqual([row[2] for row in rows], [SHA, None])
        again = network_facts.resolve([("org-a/setup", "v4")], cache=self.dir, run=run)
        self.assertEqual(again[0][2], SHA)
        self.assertEqual(calls.count("repos/org-a/setup/commits/v4"), 1)
        self.assertEqual(json.loads((self.dir / "network-facts.json").read_text())["org-a/setup@v4"][0], SHA)
        many = [("org-a/r%d" % number, "v1") for number in range(5)]
        limited = network_facts.resolve(many, run=gateway({"v1": OTHER}, []), limit=2)
        self.assertEqual([row[4] for row in limited[2:]], ["lookup limit"] * 3)
        late = network_facts.resolve([("org-z/late", "v1")], run=gateway({"v1": OTHER}, []), budget=0)
        self.assertEqual(late[0][4], "time budget")

    def test_attach_lists_each_action_with_its_sha_from_the_plan_and_the_scope_files_read_only(self):
        flow = self.dir / "checkout" / ".github" / "workflows"
        flow.mkdir(parents=True)
        (flow / "ci.yml").write_text("steps:\n  - uses: org-b/tool@v2\n  - uses: org-a/setup@v4\n")
        grant = self.dir / "grant"
        grant.mkdir()
        rows = network_facts.attach(grant, "Pin `org-a/setup@v4`.", self.dir / "checkout",
                                    run=gateway({"v4": SHA, "v2": OTHER}, []), sleep=lambda seconds: None)
        text = (grant / "network" / "actions.md").read_text()
        self.assertIn("org-a/setup@v4 -> " + SHA + "  (resolved ", text)
        self.assertIn("org-b/tool@v2 -> " + OTHER, text)
        self.assertEqual(len(rows), 2)
        self.assertFalse((grant / "network" / "actions.md").stat().st_mode & 0o222)

    def test_attach_also_lists_the_latest_release_of_each_action_a_new_workflow_will_need_but_names_no_tag_for(self):
        network_facts._latest.clear()
        grant = self.dir / "grant"
        grant.mkdir()
        flow = self.dir / "checkout" / ".github" / "workflows"
        flow.mkdir(parents=True)
        (flow / "ci.yml").write_text("steps:\n  - uses: org-a/setup\n")
        table = {"v9.1.0": SHA, "v2.0.0": OTHER}
        def run(argv, **kwargs):
            if argv[2].endswith("/releases/latest"):
                tag = {"org-a/setup": "v9.1.0", "org-new/tool": "v2.0.0"}.get(argv[2].split("/", 1)[1].removesuffix("/releases/latest"))
                return SimpleNamespace(returncode=0 if tag else 1, stdout=(tag or "") + "\n")
            sha = table.get(argv[2].split("/commits/")[1])
            return SimpleNamespace(returncode=0 if sha else 1, stdout=(sha or "") + "\n")
        plan = "Add a workflow.\n- pin the actions: `uses: org-new/tool` and `apps/web/src`, see `src/components`\n"
        rows = network_facts.attach(grant, plan, self.dir / "checkout", run=run, sleep=lambda seconds: None)
        text = (grant / "network" / "actions.md").read_text()
        self.assertIn(network_facts.HEADING, text)
        self.assertIn("org-a/setup@v9.1.0 -> " + SHA, text)
        self.assertIn("org-new/tool@v2.0.0 -> " + OTHER, text)
        self.assertNotIn("apps/web", text)
        self.assertEqual(sorted(row[0] for row in rows), ["org-a/setup", "org-new/tool"])

    def test_a_name_that_has_no_release_is_asked_once_not_on_every_dispatch_and_prose_names_are_never_asked(self):
        network_facts._latest.clear()
        asked = []
        def run(argv, **kwargs):
            asked.append(argv[2])
            return SimpleNamespace(returncode=1, stdout="")
        plan = "Pin the actions in `src/components` and `docs/action`.\n  uses: org-x/gone@v1\n"
        for _ in range(3):
            network_facts.catalog(network_facts.used(plan, []), set(), run=run, sleep=lambda seconds: None)
        self.assertEqual(asked, ["repos/org-x/gone/releases/latest"])

    def test_requests_accept_only_the_action_sha_kind_and_list_the_rest_as_refused(self):
        area = self.dir / "area"
        (area / "outbox").mkdir(parents=True)
        (area / "outbox" / "network-requests.json").write_text(json.dumps([
            dict(kind="action-sha", repo="org-a/setup", ref="v4"), dict(kind="fetch-url", url="http://example.test"),
            dict(kind="action-sha", repo="bad repo", ref="v4")]))
        pairs, refused = network_facts.requests(area)
        self.assertEqual(pairs, [("org-a/setup", "v4")])
        self.assertEqual(len(refused), 2)
        self.assertEqual(network_facts.requests(self.dir / "none"), ([], []))


class Store:
    def __init__(self, state):
        self.state = state

    def read(self):
        return "tip", copy.deepcopy(self.state)

    def append(self, tip, live):
        self.state = live


class NoteRequestsTests(unittest.TestCase):
    def test_a_settlement_with_requests_credits_the_turn_keeps_the_answers_and_marks_it_to_be_dispatched_again(self):
        state = new_state("o/r")
        state["epoch"] = 1
        key = "c" * 64
        state.update(tasks={}, stages={})
        state["tasks"]["123"] = dict(stage="development", active=key)
        state["actions"][key] = dict(id=key, issue=123, stage="development", status="acknowledged")
        state["stages"]["123/development"] = [key]
        store = Store(state)
        action = state["actions"][key]
        rows = [("org-a/setup", "v4", SHA, 1.0, None)]
        network_facts.note_requests(dict(checkoutRoot="/x", project="o/r"), store, state, action,
                                    read=lambda area: ([("org-a/setup", "v4")], ["kind \"x\" is not accepted"]),
                                    answer=lambda pairs, cache=None: rows)
        task = store.state["tasks"]["123"]
        self.assertTrue(store.state["actions"][key]["networkRetry"])
        self.assertEqual(task["networkFacts"]["development"]["rows"][0][2], SHA)
        self.assertEqual(task["networkFacts"]["development"]["refused"], ["kind \"x\" is not accepted"])
        self.assertEqual(task["processFaultTurns"], [key])
        # A third round of asking settles normally.
        again = dict(store.state["actions"][key], networkRetry=False)
        store.state["tasks"]["123"].update(networkRetries=dict(development=network_facts.RETRIES), active=key)
        store.state["actions"][key] = again
        network_facts.note_requests(dict(checkoutRoot="/x", project="o/r"), store, store.state, again,
                                    read=lambda area: ([("org-a/setup", "v4")], []))
        self.assertFalse(store.state["actions"][key]["networkRetry"])


if __name__ == "__main__":
    unittest.main()
