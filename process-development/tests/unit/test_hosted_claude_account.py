"""A hosted Claude of a project with a selected account runs in that account's own config folder."""
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from kit.runtime import context_meter, hosted_worker
from kit.runtime.hosted_worker import (claude_binary, forget_sessions, interactive_metrics, project_folder,
                                       provider_command, session_slot, trust_controller_home, trust_slots)


def account(tmp, **extra):
    folder = Path(tmp)/"account"
    folder.mkdir()
    (folder/".claude.json").write_text(json.dumps({"oauthAccount":{"emailAddress":"kept"},
                                                   "projects":{"/own/project":{"hasTrustDialogAccepted":True,"x":1}},**extra}))
    (folder/".claude.json").chmod(0o600)
    return folder


class AccountFolderTests(unittest.TestCase):
    def home(self, tmp, env, director=False):
        with session_slot(Path(tmp)/"slots") as cwd:
            trust_controller_home("claude",env,tmp,cwd,True,director=director)
            return cwd

    def test_a_selected_account_is_the_config_folder_and_gains_one_trust_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = str(Path(tmp).resolve())
            folder = account(tmp)
            before = json.loads((folder/".claude.json").read_text())
            env = {"CLAUDE_SECURESTORAGE_CONFIG_DIR":str(folder),"CLAUDE_CONFIG_DIR":"/elsewhere"}
            cwd = self.home(tmp,env)
            self.assertEqual(env["CLAUDE_CONFIG_DIR"],str(folder))
            self.assertEqual(env["CLAUDE_SECURESTORAGE_CONFIG_DIR"],str(folder))
            self.assertEqual(env["PROCESS_HOSTED_SESSIONS"],str(project_folder(folder,cwd)))
            self.assertEqual((env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"],env["CLAUDE_CODE_DISABLE_CLAUDE_MDS"]),("1","1"))
            after = json.loads((folder/".claude.json").read_text())
            added = after["projects"].pop(str(Path(tmp)/"slots"))
            self.assertEqual((added,after),({"hasTrustDialogAccepted":True},before))
            self.assertEqual((folder/".claude.json").stat().st_mode&0o777,0o600)
            self.assertFalse((Path(tmp)/".claude").exists())
            self.assertFalse(trust_slots(folder,Path(tmp)/"slots"))
            self.assertEqual(sorted(path.name for path in folder.iterdir()),[".claude.json"])

    def test_the_default_account_keeps_its_private_folder_and_points_at_no_other_account(self):
        with tempfile.TemporaryDirectory() as tmp:
            for scope in ({"CLAUDE_SECURESTORAGE_CONFIG_DIR":""},{"CLAUDE_SECURESTORAGE_CONFIG_DIR":"relative"},{}):
                with self.subTest(scope), tempfile.TemporaryDirectory(dir=tmp) as turn:
                    env = dict(scope)
                    cwd = Path(turn)/"session"
                    cwd.mkdir()
                    trust_controller_home("claude",env,turn,cwd,True)
                    self.assertEqual(env["CLAUDE_CONFIG_DIR"],str(Path(turn)/".claude"))
                    self.assertEqual(env["CLAUDE_SECURESTORAGE_CONFIG_DIR"],scope.get("CLAUDE_SECURESTORAGE_CONFIG_DIR",""))
                    self.assertNotIn("PROCESS_HOSTED_SESSIONS",env)
                    made = json.loads((Path(turn)/".claude/.claude.json").read_text())
                    self.assertTrue(made["projects"][str(cwd.resolve())]["hasTrustDialogAccepted"])
            with patch.dict(os.environ,{"CLAUDE_SECURESTORAGE_CONFIG_DIR":""}):
                command = provider_command("claude","m","b","/usr/bin/docker","a"*64,interactive=True)
            self.assertEqual(json.loads(command[command.index("--settings")+1])["disableAllHooks"],True)

    def test_an_account_file_that_cannot_be_read_as_expected_stops_the_launch_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = account(tmp)
            for text in ('[]','{"projects":[]}','{"projects":{"'+str(Path(tmp).resolve()/"slots")+'":3}}','not json'):
                (folder/".claude.json").write_text(text)
                with self.assertRaises(ValueError):
                    self.home(str(Path(tmp).resolve()),{"CLAUDE_SECURESTORAGE_CONFIG_DIR":str(folder)})
                self.assertEqual((folder/".claude.json").read_text(),text)


class SessionFolderTests(unittest.TestCase):
    def test_two_running_workers_never_share_a_folder_and_a_freed_one_is_used_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            with session_slot(tmp) as first:
                (first/"left").write_text("x")
                with session_slot(tmp) as second:
                    self.assertEqual((first.parent.name,second.parent.name),("slot-1","slot-2"))
            self.assertFalse(first.exists() or second.exists())
            with session_slot(tmp) as again:
                self.assertEqual(again,first)
                self.assertEqual(list(again.iterdir()),[])

    def test_a_slot_whose_lock_file_was_removed_stays_with_the_live_worker_that_holds_it(self):
        """The system's own cleanup removes a lock file nothing has read for days. The next worker makes it again and
        locks it; without the record of the live holder it would take the slot and empty the running session's folder."""
        holder = ("import runpy,sys\n"
                  "with runpy.run_path(sys.argv[1])['session_slot'](sys.argv[2]) as cwd:\n"
                  "    (cwd/'mine').write_text('x')\n"
                  "    print(cwd.parent.name,flush=True)\n"
                  "    sys.stdin.readline()\n"
                  "    print('kept' if (cwd/'mine').is_file() else 'lost',flush=True)\n")
        with tempfile.TemporaryDirectory() as tmp:
            running = subprocess.Popen([sys.executable,"-IB","-c",holder,hosted_worker.__file__,tmp],
                                       stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True)
            try:
                self.assertEqual(running.stdout.readline().strip(),"slot-1")
                (Path(tmp)/"slot-1/.lock").unlink()
                for _ in range(2):  # the first comer makes the lock file again; the second finds it there, unlocked
                    with session_slot(tmp) as mine:
                        self.assertEqual(mine.parent.name,"slot-2")
                        self.assertEqual((Path(tmp)/"slot-1/session/mine").read_text(),"x")
                running.stdin.write("\n")
                running.stdin.flush()
                self.assertEqual(running.stdout.readline().strip(),"kept")
                self.assertEqual(running.wait(timeout=30),0)
            finally:
                running.kill()
                running.wait()
                for stream in (running.stdin,running.stdout):
                    stream.close()
            with session_slot(tmp) as freed:
                self.assertEqual(freed.parent.name,"slot-1")

    def test_a_record_of_a_worker_that_ended_holds_no_slot(self):
        with tempfile.TemporaryDirectory() as tmp:
            slot = Path(tmp)/"slot-1"
            slot.mkdir()
            ended = subprocess.Popen([sys.executable,"-c","pass"])
            ended.wait()
            mine = hosted_worker.process_started(os.getpid())
            for record in ({"pid":ended.pid,"started":mine},          # its process is gone
                           {"pid":os.getppid(),"started":"Thu Jan  1 00:00:00 1970"},  # the number went to another process
                           {"pid":"x"},"not a record"):
                (slot/hosted_worker.HOLDER).write_text(json.dumps(record))
                with session_slot(tmp) as cwd:
                    self.assertEqual(cwd.parent.name,"slot-1")
                    self.assertEqual(json.loads((slot/hosted_worker.HOLDER).read_text()),{"pid":os.getpid(),"started":mine})
                self.assertFalse((slot/hosted_worker.HOLDER).exists())
            self.assertRegex(mine,r"^\w{3} \w{3} +\d+ [\d:]{8} \d{4}$")

    def test_an_installed_worker_keeps_its_folders_under_the_state_folder_and_any_other_in_the_temporary_folder(self):
        """The temporary folder is emptied of files nothing has read for days, under a worker that still runs."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp).resolve()
            state = tmp/"home/.process/state"
            kit = state/"projects/p/workers/w/worker-kit/runtime"
            kit.mkdir(parents=True)
            user = SimpleNamespace(pw_dir=str(tmp/"home"))
            with patch.object(hosted_worker.pwd,"getpwuid",return_value=user), \
                    patch.object(tempfile,"tempdir",str(tmp)):
                with patch.object(hosted_worker,"__file__",str(kit/"hosted_worker.py")):
                    self.assertEqual((hosted_worker.hosted_folder(),hosted_worker.slots_folder()),
                                     (state/"hosted",state/"hosted-slots"))
                    with tempfile.TemporaryDirectory(prefix="process-hosted-",dir=hosted_worker.hosted_folder()) as turn:
                        self.assertEqual(Path(turn).parent,state/"hosted")
                with patch.object(hosted_worker,"__file__",str(tmp/"checkout/.process/runtime/hosted_worker.py")):
                    self.assertEqual((hosted_worker.hosted_folder(),hosted_worker.slots_folder()),
                                     (None,tmp/hosted_worker.SLOTS))
            self.assertEqual([stat.S_IMODE(path.stat().st_mode) for path in (state/"hosted",state/"hosted-slots")],[0o700]*2)
            (state/"hosted").chmod(0o770)
            with self.assertRaisesRegex(RuntimeError,"not this user's private folder"):
                hosted_worker.hosted_folder(state)

    def test_a_finished_turn_leaves_none_of_its_sessions_in_the_account_folder(self):
        for parent in (hosted_worker.SLOTS,".process/state/"+hosted_worker.HELD):
            self.turn_leaves_nothing(parent)

    def turn_leaves_nothing(self, parent):
        with tempfile.TemporaryDirectory() as tmp:
            folder = account(tmp)
            cwd = Path(tmp)/parent/"slot-1/session"
            own, other = project_folder(folder,cwd), folder/"projects/-own-project"
            for place in (own,other,folder/"session-env/abc",folder/"session-env/kept",folder/"file-history/abc"):
                place.mkdir(parents=True)
            (own/"abc.jsonl").write_text("{}")
            (other/"kept.jsonl").write_text("{}")
            forget_sessions(folder,cwd)
            forget_sessions(folder,Path("/own/project"))
            left = sorted(str(path.relative_to(folder)) for path in folder.rglob("*") if path.name!=".claude.json")
            self.assertEqual(left,["file-history","projects","projects/-own-project","projects/-own-project/kept.jsonl",
                                   "session-env","session-env/kept"])

    def test_the_metrics_are_read_from_this_workers_own_log_in_the_account_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder, home, grant = account(tmp), Path(tmp)/"turn", Path(tmp)/"area/grant"
            cwd = Path(tmp)/hosted_worker.SLOTS/"slot-1/session"
            for place in (home,grant,grant.parent/"outbox",project_folder(folder,cwd),folder/"projects/-own-project"):
                place.mkdir(parents=True)
            row = json.dumps({"type":"user","message":{"role":"user","content":"private prompt"}})
            (project_folder(folder,cwd)/"abc.jsonl").write_text(row+"\n")
            (folder/"projects/-own-project/owner.jsonl").write_text(row+"\n"+row+"\n")
            for operation in ("ack","settle"):
                (grant.parent/"outbox"/("coaching-request-"+operation)).touch()
            interactive_metrics(grant,home,"claude",cwd,{"CLAUDE_CONFIG_DIR":str(folder)},threading.Event())
            raw = (grant/"hosted-coaching-settle.json").read_text()
            sample = json.loads(raw)
            self.assertEqual((sample["unread"],len(sample["sessions"])),(0,1))
            self.assertNotIn("private prompt",raw)


class LaunchTests(unittest.TestCase):
    def test_claude_is_started_by_the_users_own_absolute_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            own = Path(tmp)/".local/bin/claude"
            own.parent.mkdir(parents=True)
            own.write_text("#!/bin/sh\n")
            found = lambda *a,**k: subprocess.CompletedProcess(a,0,"noise\nclaude is an alias for cl\nclaude is /opt/tools/claude\nclaude is /usr/bin/claude\n","")
            asked = []
            def shell(argv,**k):
                asked.append(argv)
                return found()
            with patch("os.access",lambda path,mode: str(path) in ("/opt/tools/claude","/usr/bin/claude")):
                self.assertEqual(claude_binary({"HOME":tmp,"SHELL":"/bin/zsh"},run=shell),"/opt/tools/claude")
            self.assertEqual(asked,[["/bin/zsh","-lic","type -a claude"]])
            own.chmod(0o755)
            missing = lambda *a,**k: subprocess.CompletedProcess(a,1,"claude not found\n","")
            self.assertEqual(claude_binary({"HOME":tmp,"SHELL":"/bin/zsh"},run=missing),str(own))
            self.assertEqual(claude_binary({"HOME":str(Path(tmp)/"none"),"SHELL":"/bin/zsh"},run=missing),"claude")

    def test_a_worker_of_a_selected_account_waits_for_its_tool_and_gets_no_browser_tools(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,{"CLAUDE_SECURESTORAGE_CONFIG_DIR":tmp}):
            command = provider_command("claude","m","b","/usr/bin/docker","a"*64,interactive=True)
            headless = provider_command("claude","m","b","/usr/bin/docker","a"*64)
        settings = json.loads(command[command.index("--settings")+1])
        (step,), = [entry["hooks"] for entry in settings["hooks"]["SessionStart"]]
        self.assertEqual(list(settings["hooks"]),["SessionStart"])
        self.assertIn("/usr/bin/docker exec -i "+"a"*64+" node /run/process-kit/runtime/worker-tool.cjs",step["command"])
        self.assertIn("tools/list",step["command"])
        self.assertEqual((command[command.index("--setting-sources")+1],settings["disableClaudeAiConnectors"]),("",True))
        self.assertIn("--no-chrome",command)
        self.assertEqual(json.loads(headless[headless.index("--settings")+1])["disableAllHooks"],True)

    def test_the_gauge_reads_a_workers_own_session_in_the_shared_account_folder(self):
        # A worker started before the session folders left the temporary folder is still read where it runs.
        for name in ("-T-process-hosted-claude-slot-2-session","-Users-u--process-state-hosted-slots-slot-2-session"):
            self.gauge_reads(name)

    def gauge_reads(self, name):
        with tempfile.TemporaryDirectory() as tmp:
            sessions = Path(tmp)/"account/projects"/name
            other = Path(tmp)/"account/projects/-own-project"
            sessions.mkdir(parents=True)
            other.mkdir()
            turn = lambda tokens: json.dumps({"message":{"role":"assistant","model":"m","usage":{"input_tokens":tokens}}})
            (sessions/"mine.jsonl").write_text(turn(7)+"\n")
            (other/"owner.jsonl").write_text(turn(900)+"\n")
            os.utime(sessions/"mine.jsonl",(1,1))
            table = f"  10  1 python {context_meter.WRAPPER} worker\n  11  10 /u/.local/bin/claude --x\n  12  10 claude --y\n"
            def run(argv,**options):
                shown = {"11":f"claude HC_TERMINAL_ID=t1 CLAUDE_CONFIG_DIR={tmp}/account PROCESS_HOSTED_SESSIONS={sessions}",
                         "12":f"claude HC_TERMINAL_ID=t2 CLAUDE_CONFIG_DIR={tmp}/account"}.get(argv[-1],table)
                return subprocess.CompletedProcess(argv,0,shown,"")
            found = context_meter.hosted_sessions(run)
            self.assertEqual(found,[("t1",sessions)])
            self.assertEqual(context_meter.last_turn(found[0][1]),(7,"m","mine"))


if __name__ == "__main__":
    unittest.main()
