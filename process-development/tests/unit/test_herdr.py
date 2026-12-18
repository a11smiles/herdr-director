import unittest
from types import SimpleNamespace
from kit.runtime.herdr import start_director, helper, ask, launched, live_terminals, Refused


class HerdrTests(unittest.TestCase):
    def test_remote_worker_renames_only_its_machine_scoped_tab_and_space(self):
        import json
        from unittest.mock import Mock,patch
        from kit.runtime.herdr import name_desktop_worker
        argv=helper("mini/t1","unique","/repo","a"*64,["worker"],project="org/glory",issue=413,role="developer")
        labels=dict(v.split("=",1) for v in argv if v.startswith("herdr."))
        def space(prefix):
            tab=dict(id=prefix+labels["herdr.tab"],name="1",terminals=[dict(terminal=prefix+"t2")])
            return dict(id=prefix+labels["herdr.space"],name="repo",tabs=[tab])
        run=Mock()
        run.return_value.stdout=json.dumps(dict(spaces=[space(""),space("mini/")]))
        with patch("kit.runtime.herdr.time.sleep"),patch("kit.runtime.tab_names.owns_session_title",return_value=True):
            name_desktop_worker(argv,"mini/t2",run=run)
        self.assertEqual([c.args[0][4] for c in run.call_args_list if c.args[0][1]=="do"],
                         ["mini/"+labels["herdr.space"],"mini/"+labels["herdr.tab"]])

    def test_closed_desktop_does_not_invalidate_the_terminal_launch(self):
        from unittest.mock import Mock
        from kit.runtime.herdr import name_desktop_worker
        run=Mock(side_effect=FileNotFoundError("herdr-app"))
        argv=helper("t1","task-unique","/repo","a"*64,["worker"],project="org/glory",issue=413,role="developer")
        name_desktop_worker(argv,"t2",run=run)
        self.assertEqual([call.args[0] for call in run.call_args_list],[["herdr-app","ls"]])

    def test_worker_launch_names_the_actual_desktop_tab_in_its_own_issue_space(self):
        from unittest.mock import Mock
        import json
        from kit.runtime.herdr import name_desktop_worker
        run=Mock()
        argv=helper("t1","task-one","/repo","a"*64,["worker"],project="org/glory",issue=413,role="developer")
        labels=dict(v.split("=",1) for v in argv if v.startswith("herdr."))
        tab=dict(id=labels["herdr.tab"],name="1",terminals=[dict(terminal="t2")])
        run.return_value.stdout=json.dumps(dict(spaces=[dict(id=labels["herdr.space"],name="repo",tabs=[tab])]))
        from unittest.mock import patch
        with patch("kit.runtime.tab_names.owns_session_title",return_value=True):
            name_desktop_worker(argv,"t2",run=run)
        calls=[c.args[0] for c in run.call_args_list[1:]]
        self.assertEqual([c[2] for c in calls],["space.rename","tab.rename"])
        self.assertEqual([c[-1] for c in calls],["[#413]","developer-413"])
        self.assertIn("herdr.space="+calls[0][4],argv)
        self.assertIn("herdr.tab="+calls[1][4],argv)

    def test_capacity_queries_only_this_projects_workers_and_excludes_remote_terminals(self):
        listing = '{"terminals":[{"address":"t1"},{"address":"t2","status":"idle"},{"address":"other/t1"}]}'
        def observe(argv, **kwargs):
            self.assertEqual(argv, ["hc","ls","--json","--label","process.project=org/glory"])
            return SimpleNamespace(stdout=listing)
        self.assertEqual(live_terminals("org/glory", observe), {"t1", "t2"})

    def test_different_project_and_worker_placement(self):
        cmd = start_director(
            "/installed", "/repo with spaces", "director-a", ["worker", "foo"]
        )
        self.assertEqual(
            cmd,
            [
                "/installed/director/bin/director-session",
                "--cwd",
                "/repo with spaces",
                "--name",
                "director-a",
                "--",
                "worker",
                "foo",
            ],
        )
        params=dict(project="org/glory",issue=413,role="codex-qa-analyst")
        cmd = helper("mini/t1", "task-1", "/repo", "1" * 64, ["worker"], **params)
        self.assertEqual(cmd[cmd.index("--parent") + 1], "mini/t1")
        for receipt in ("1" * 64, "2" * 64):
            argv = helper("mini/t1", "task-1", "/repo", receipt, ["worker"], **params)
            self.assertEqual(argv[argv.index("--name")+1], "task-1",
                             "hc aliases must remain unique per launch even while a prior worker is open")
            labels = {argv[i + 1] for i in range(argv.index("--")) if argv[i] == "--label"}
            self.assertEqual(labels, {"process.action=" + receipt, "process.project=org/glory",
                                      next(l for l in cmd if l.startswith("herdr.space=issue-") and l.endswith("-413")),
                                      "herdr.tab=agent-qa-analyst-413-" + receipt})
        self.assertEqual(launched('{"address":"t2af","state":"live"}'), "t2af")

    def test_legacy_workers_require_matching_receipts_on_live_local_terminals(self):
        from unittest.mock import Mock
        run=Mock(side_effect=[SimpleNamespace(stdout=v) for v in (
            '{"terminals":[]}', '{"terminals":[{"address":"t2"},{"address":"t3"}]}',
            '{"labels":{"process.action":"first"}}','{"labels":{"process.action":"unrelated"}}')])
        state={"actions":{"first":{"terminal":"t2"},"second":{"terminal":"t3"}}}
        self.assertEqual(live_terminals("org/glory",run,state=state),{"t2"})

    def test_question_routes_to_owner_without_shell_interpolation(self):
        cmd = ask("/installed", "t3", "m1", "a", 'quote " literal', ["ok"])
        self.assertEqual(cmd[-4:], ["m1", "a", 'quote " literal', "ok"])
        self.assertIn("--outlive-parent", cmd)
        # a question that spans lines never reaches the Alerts view, so it is sent on one line
        self.assertEqual(ask("/installed", "t3", "m1", "a\nb", "why\n\nEvidence\n  x", ["ok"])[-4:], ["m1", "a b", "why Evidence x", "ok"])

    def test_an_explicit_director_launch_binds_the_full_receipt_to_the_session_helper(self):
        receipt = "a" * 64
        cmd = start_director("/installed", "/project", "director", ["worker"], receipt=receipt)
        self.assertEqual(cmd[cmd.index("--receipt"):], ["--receipt", receipt, "--", "worker"])
        with self.assertRaisesRegex(Refused, "invalid Director launch receipt"):
            start_director("/installed", "/project", "director", ["worker"], receipt=receipt[:7])

    def test_bad_ids_are_refused(self):
        with self.assertRaises(Refused):
            helper("--help", "n", "/w", "0" * 64, ["x"],project="org/glory",issue=413,role="developer")
        with self.assertRaises(Refused):
            ask("/installed", "t1", "x" * 33, "q", "why", [])
        with self.assertRaises(Refused):
            start_director("/tmp", "/w", "d", [])
class ArchiveTerminalTests(unittest.TestCase):
    def test_only_finished_settled_receipt_can_remove_its_terminal_and_replay(self):
        import json
        import subprocess
        from kit.runtime.herdr import archive_session
        from test_effects import MemoryStore
        store=MemoryStore()
        owner=dict(machine="m",terminal="t1")
        cfg=dict(machine="m",project="r",worktree="/repo")
        receipt="a"*64
        store.state.update(owner=owner,actions={receipt:dict(epoch=1,issue=77,stage="qa",terminal="t2",status="settled")})
        info=dict(address="t2",parent="t1",state="live",cwd="/repo",labels={"process.action":receipt})
        removed=[]
        def hc(args,**kwargs):
            action=args[1]
            if action=="ls":
                value=dict(terminals=[] if removed else [{"address":"t2"}])
            elif action=="get":
                value=info
            else:
                self.assertEqual(args,["hc","rm","t2","--json"])
                self.assertEqual(store.state["archivedWorkers"][receipt]["state"],"pending")
                removed.append("t2")
                # Process lost the acknowledgment after the actual deletion.
                raise subprocess.TimeoutExpired(args,15)
            return subprocess.CompletedProcess(args,0,json.dumps(value))
        with self.assertRaises(Refused):
            archive_session(cfg,store,owner,receipt,hc)
        info["state"]="finished"
        store.state["actions"][receipt]["status"]="acknowledged"
        with self.assertRaises(Refused):
            archive_session(cfg,store,owner,receipt,hc)
        store.state["actions"][receipt]["status"]="settled"
        self.assertFalse(removed)
        with self.assertRaises(subprocess.TimeoutExpired):
            archive_session(cfg,store,owner,receipt,hc)
        restored=archive_session(cfg,store,owner,receipt,hc)
        self.assertEqual(restored,dict(state="archived",terminal="t2",epoch=1))
        self.assertEqual(archive_session(cfg,store,owner,receipt,hc),restored)
        self.assertEqual(removed,["t2"])
