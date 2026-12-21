"""Verify ordinary Claude prompt routing without sending fixture prompts to live projects."""
import contextlib
import io
import json
import os
import re
from pathlib import Path
import runpy
import sys
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch


class StartPromptTests(unittest.TestCase):
    def test_invalid_managed_session_receipt_never_launches_an_ordinary_session(self):
        helper = Path(__file__).resolve().parents[2]/"director/bin/director-session"
        with tempfile.TemporaryDirectory() as folder:
            fake = Path(folder)/"hc"
            launched = Path(folder)/"launched"
            fake.write_text('#!/bin/sh\n[ "$2" = "--help" ] || touch "$LAUNCHED"\n')
            fake.chmod(0o700)
            env = dict(os.environ, PATH=folder+os.pathsep+os.defpath, LAUNCHED=str(launched))
            for receipt in ("", "b"*63, "z"*64):
                with self.subTest(receipt=receipt):
                    launched.unlink(missing_ok=True)
                    result = subprocess.run([helper, "--receipt", receipt, "--", "worker"], env=env)
                    self.assertEqual(result.returncode, 2)
                    self.assertFalse(launched.exists())

    def test_only_ordinary_sessions_can_fall_back_to_a_shell_on_director_exit(self):
        helper = Path(__file__).resolve().parents[2]/"director/bin/director-session"
        with tempfile.TemporaryDirectory() as folder:
            fake = Path(folder)/"hc"
            fake.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\"\n")
            fake.chmod(0o700)
            env=dict(os.environ,PATH=folder+os.pathsep+os.defpath)
            def argv(args):
                return subprocess.check_output([helper,*args,"--","worker"],env=env,text=True).splitlines()
            self.assertIn("--keep",argv([]))
            managed=argv(["--receipt","b"*64])
            self.assertNotIn("--keep",managed)
            self.assertIn("process.director="+"b"*64,managed)

    def prompt(self, text, env, mounts=()):
        helper = Path(__file__).resolve().parents[2]/"director/bin/director-start"
        main = runpy.run_path(str(helper))["main"]
        event = json.dumps({"prompt":text,"cwd":"/example/project"})
        route = Mock(return_value="delivered")
        with patch.dict(os.environ,env,clear=True), patch.object(sys,"stdin",io.StringIO(event)), \
             patch.object(sys,"argv",[str(helper),"--claude-prompt"]), \
             patch.object(Path,"is_dir",lambda path:str(path) in mounts), \
             patch.dict(main.__globals__,submit_start=route), \
             contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(),0)
            if route.called:
                self.assertEqual(json.loads(output.getvalue()), {"continue":False, "stopReason":route.return_value})
            else:
                self.assertEqual(output.getvalue(),"")
            return route

    def test_only_an_exact_start_routes_to_the_registered_terminal(self):
        self.prompt(" Start ",{"HC_TERMINAL_ID":"t2"}).assert_called_once_with("/example/project","t2")
        self.prompt("start a discussion",{"HC_TERMINAL_ID":"t2"}).assert_not_called()
        self.prompt("start",{}).assert_not_called()

    def test_managed_director_and_worker_never_route_start_back_to_the_host(self):
        for mount in ("/run/process-requests", "/run/process-grant"):
            with self.subTest(mount=mount):
                self.prompt("start", {"HC_TERMINAL_ID":"t2"}, [mount]).assert_not_called()


class StartSubmissionTests(unittest.TestCase):
    def test_slow_start_does_not_hold_the_prompt_or_spawn_a_second_request(self):
        helper=Path(__file__).resolve().parents[2]/"director/bin/director-start"
        module=runpy.run_path(str(helper))
        submit=module["submit_start"]
        with tempfile.TemporaryDirectory() as scratch, patch.object(Path,"home",return_value=Path(scratch)), \
                patch.dict(submit.__globals__,open_status_session=Mock(return_value="t9")) as _, \
                patch.object(subprocess,"Popen") as spawn:
            # Keep the child's inherited lock live until the second prompt has returned.
            held=[]
            def inherit(*args,pass_fds,**kwargs):
                held.append(os.dup(pass_fds[0]))
                return Mock(pid=1)
            spawn.side_effect=inherit
            try:
                self.assertIn("Herdr session t9",submit(scratch,"t7"))
                self.assertIn("already pending",submit(scratch,"t7"))
                self.assertEqual(spawn.call_count,1)
                self.assertTrue(spawn.call_args.kwargs["start_new_session"])
            finally:
                for fd in held:
                    os.close(fd)


class StartStatusSessionTests(unittest.TestCase):
    def setUp(self):
        helper=Path(__file__).resolve().parents[2]/"director/bin/director-start"
        self.module=runpy.run_path(str(helper))

    def test_the_start_opens_a_visible_session_that_follows_its_log(self):
        with tempfile.TemporaryDirectory() as scratch, patch.dict(self.module["open_status_session"].__globals__,
                subprocess=Mock(run=Mock(return_value=Mock(stdout='{"address":"t8"}')),SubprocessError=subprocess.SubprocessError)) as _:
            shown=self.module["open_status_session"](Path(scratch),Path(scratch)/"log",123)
            self.assertEqual(shown,"t8")
            argv=self.module["open_status_session"].__globals__["subprocess"].run.call_args.args[0]
            self.assertEqual(argv[0], "/bin/sh")  # the helper is a `#!/bin/sh` file: it is started by naming its interpreter
            self.assertTrue(str(argv[1]).endswith("director-session"))
            self.assertEqual(argv[-3:],["--follow",str(Path(scratch)/"log"),"123"])

    def test_a_session_that_cannot_open_is_reported_not_hidden(self):
        with tempfile.TemporaryDirectory() as scratch, patch.object(Path,"home",return_value=Path(scratch)), \
                patch.dict(self.module["submit_start"].__globals__,open_status_session=Mock(return_value=None)), \
                patch.object(subprocess,"Popen",return_value=Mock(pid=1)):
            self.assertIn("no Herdr session could be opened",self.module["submit_start"](scratch,"t7"))

    def test_follow_prints_the_result_once_the_start_ends(self):
        with tempfile.TemporaryDirectory() as scratch:
            log=Path(scratch)/"log"
            log.write_text("Director org/test in t2. Queue status: reconcile-existing-action.\n")
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(self.module["follow"](str(log),2**22+1),0)
            self.assertIn("reconcile-existing-action",output.getvalue())
            self.assertIn("finished",output.getvalue())


class StartRoutingTests(unittest.TestCase):
    def setUp(self):
        source = Path(__file__).resolve().parents[2]
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name).resolve()
        (self.root/".process").symlink_to(source/".process",target_is_directory=True)
        self.route = runpy.run_path(str(source/"director/bin/director-start"))["route"]
        self.enter(patch.object(sys, "path", [str(source/".process"), *sys.path]))
        self.enter(patch.object(Path, "home", return_value=self.root))
        self.enter(patch("runtime.config.project_binding", return_value={"slug":"org/test","root":str(self.root)}))
        self.enter(patch("runtime.config.broker_config", return_value=self.root/"broker.json"))
        self.enter(patch("runtime.config.private_configuration", return_value={
            "worktree":str(self.root),"machine":"local","project":"org/test"}))
        self.caller = {"state":"live","address":"t2","cwd":str(self.root),"labels":{}}
        self.replies = []
        def command(argv, **kwargs):
            result = self.replies.pop(0)
            return json.dumps(result)
        self.command = Mock(side_effect=command)
        self.enter(patch.dict(self.route.__globals__,command=self.command))

    def enter(self, context):
        value = context.start()
        self.addCleanup(context.stop)
        return value

    def test_start_from_an_assigned_issue_worker_never_opens_a_director(self):
        self.caller["labels"]["process.action"] = "worker"
        self.replies.append(self.caller)
        with self.assertRaisesRegex(ValueError, "live project terminal"):
            self.route(self.root,"t2")
        self.command.assert_called_once_with(["hc","get","--json","t2"])

    def test_an_ordinary_terminal_can_start_through_its_assigned_mailbox_without_another_prompt(self):
        launch = {"caller": "identity","terminal":"t2","id":"receipt"}
        self.replies = [self.caller, {"state":{"owner":None}}, {"machine":"local","state":"owned","terminal":"t2"},
                        {"state":{"directorLaunch":launch}}, dict(self.caller,labels={"process.director":"receipt"})]
        box = self.root/"box"
        self.enter(patch("runtime.director_channel.mailbox", return_value=box))
        invoke = self.enter(patch("subprocess.run"))
        invoke.return_value.returncode=0
        invoke.return_value.stdout=json.dumps({"bootstrap":{"action":{"next":"route-owner-decision",
            "issue":413,"reason":"stage limit reached"}}})
        self.assertEqual(self.route(self.root,"t2"),
                         "Director org/test in t2. Task #413 requires an owner decision (stage limit reached).")
        invoke.assert_called_once()
        argv=invoke.call_args.args[0]
        self.assertEqual((os.path.basename(argv[0]),argv[1:]),("node",[self.root/".process/bin/process-director","start"]))
        self.assertEqual(invoke.call_args.kwargs["env"]["PROCESS_DIRECTOR_REQUESTS"],str(box/"requests"))
        self.assertFalse(any(call.args[0][:2]==["hc","send"] for call in self.command.call_args_list))

    def test_a_start_waiting_on_existing_work_hands_the_recovery_to_the_director_agent(self):
        launch = {"caller": "identity","terminal":"t2","id":"receipt"}
        self.replies = [self.caller, {"state":{"owner":None}}, {"machine":"local","state":"owned","terminal":"t2"},
                        {"state":{"directorLaunch":launch}}, dict(self.caller,labels={"process.director":"receipt"}), ""]
        self.enter(patch("runtime.director_channel.mailbox", return_value=self.root/"box"))
        invoke = self.enter(patch("subprocess.run"))
        invoke.return_value.returncode=0
        invoke.return_value.stdout=json.dumps({"bootstrap":{"action":{"next":"reconcile-existing-action","stage":"qa"}},
                                               "brief":{"stalled_workers":[{"issue":413,"stage":"qa"}]}})
        message=self.route(self.root,"t2")
        self.assertIn("asked to recover the stalled work",message)
        sent=self.command.call_args_list[-1].args[0]
        self.assertEqual(sent[:3],["hc","send","t2"])
        self.assertRegex(sent[3],r"/node "+re.escape(str(self.root/".process/bin/process-director"))+" resume")
        self.assertIn("Stalled: #413.",sent[3])
        self.assertNotEqual(sent[3].strip().casefold(),"start")

    def test_a_refused_start_reports_the_directors_reason(self):
        launch = {"caller": "identity","terminal":"t2","id":"receipt"}
        self.replies = [self.caller, {"state":{"owner":None}}, {"machine":"local","state":"owned","terminal":"t2"},
                        {"state":{"directorLaunch":launch}}, dict(self.caller,labels={"process.director":"receipt"})]
        self.enter(patch("runtime.director_channel.mailbox", return_value=self.root/"box"))
        invoke = self.enter(patch("subprocess.run"))
        invoke.return_value.returncode=1
        invoke.return_value.stderr=b"noise\npre-start sizing could not confirm the Task\n"
        with self.assertRaisesRegex(ValueError,"the Director refused start: pre-start sizing could not confirm the Task"):
            self.route(self.root,"t2")


if __name__=="__main__":
    unittest.main()
