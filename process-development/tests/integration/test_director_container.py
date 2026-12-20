"""Start and recover the project owner from inside its actual isolated Herdr terminal."""
import json
from contextlib import ExitStack
import hashlib
import os
from pathlib import Path
import shutil
from tests.integration.provider_fixture import configure_provider, send_when_ready, stop_private_core
import subprocess
import tempfile
import time
import unittest

from kit.runtime.authority import Authority
from kit.runtime.dispatch import new_state
from kit.runtime.governor import decide_case
from kit.runtime.journal import Journal, SignedJournal
from kit.runtime.receipts import ObservedHead


def remove_fixture_containers(docker, label):
    selector = [docker, "ps", "--all", "--quiet", "--filter", "label=" + label]
    owned = subprocess.check_output(selector, text=True, timeout=30).split()
    if owned:
        subprocess.run([docker, "rm", "--force", "--volumes", *owned], check=True, timeout=60)
    if subprocess.check_output(selector, text=True, timeout=30).strip():
        raise RuntimeError("Director qualification containers survived teardown")


class DirectorContainerTests(unittest.TestCase):
    def test_registered_owner_runs_start_and_recovers_after_service_restart(self):
        self.exercise_director()

    def exercise_director(self,hosted=None):
        source = Path(__file__).resolve().parents[2]
        broker = source/"kit/bin/process-broker"
        hc = shutil.which("hc")
        docker = shutil.which("docker")
        endpoint = subprocess.check_output([docker,"context","inspect","--format",
                                            "{{.Endpoints.docker.Host}}"],text=True).strip()
        with tempfile.TemporaryDirectory(dir=os.environ.get("PROCESS_TEST_SHORT") or "/tmp",prefix="director-") as tmp, ExitStack() as cleanup:
            root = Path(tmp)
            env = dict(HOME=tmp, HC_SESSION="vet", HC_SOCKET=str(root/"hc"), DOCKER_HOST=endpoint,
                       PATH=os.pathsep.join([str(Path(hc).parent),str(Path(docker).parent),"/usr/bin","/bin"]))
            # The process reads the issues a Task names before it dispatches; this world has no tracker but this answer.
            (root/"tracker").mkdir()
            reader=root/"tracker/gh"
            reader.write_text("#!/usr/bin/env python3\nimport json,sys\n"
                              "if sys.argv[1:2]==['api'] and '/issues/' in sys.argv[2]:\n"
                              "    print(json.dumps(dict(title='Task',state='open',body='')))\n    sys.exit(0)\nsys.exit(1)\n")
            reader.chmod(0o755)
            env["PATH"]=str(root/"tracker")+os.pathsep+env["PATH"]
            if hosted:
                configure_provider(root,env,hosted)
            for name in ("XDG_RUNTIME_DIR","XDG_CONFIG_HOME","XDG_STATE_HOME","XDG_DATA_HOME","XDG_CACHE_HOME"):
                (root/name).mkdir(mode=0o700)
                env[name] = str(root/name)
            def run(*args):
                if args[:2] == (hc,"send"):
                    result = send_when_ready(hc,args[2],args[3],env)
                else:
                    result = subprocess.run(args,env=env,capture_output=True,text=True,timeout=60)
                if hosted and result.returncode and "open-director" in args:
                    listing=subprocess.run([hc,"ls","--all","--json"],env=env,capture_output=True,text=True,timeout=5)
                    for entry in json.loads(listing.stdout)["terminals"]:
                        output=subprocess.run([hc,"read",entry["address"]],env=env,capture_output=True,text=True,timeout=5)
                        result.stderr+="\n"+output.stdout[-1600:]
                self.assertEqual(result.returncode,0,result.stderr)
                return result.stdout.strip()
            build = root/"build"
            build.mkdir()
            (build/"Dockerfile").write_text("FROM process-vetting-harnesses:disposable\n"
                "ENV PATH=/probe:$PATH\nCOPY --chmod=755 codex /probe/codex\n")
            (build/"codex").write_text("#!/bin/sh\nset -eu\ntest -t 0\n"
                "case \"$*\" in *'Assigned role: application-architect'*) "
                "/run/process-grant/process-worker ack; /run/process-kit/bin/process-director dispatch-role 11 reviewer; "
                "while IFS= read -r line; do :; done; exit 0;; "
                "*'Assigned role: reviewer'*) "
                "node -e 'const r=require(\"/run/process-grant/guidance/instructions.json\").rules;"
                "if(r.sessionCap.value!==1 || r.planReviewer.value.harness!==\"codex\" || "
                "!r.launch.value.includes(\"--dangerously-bypass-approvals-and-sandbox\"))process.exit(1)' ; "
                "/run/process-grant/process-worker ack; "
                "/run/process-grant/process-worker settle approved; exit 0;; esac\n"
                "test -s /run/process-guidance/herdr.md && test -s /run/process-guidance/director.md\n"
                "test -s /run/process-guidance/hc.md && test -s /run/process-guidance/herdr-app.md\n"
                "test ! -w /run/process-guidance/herdr.md\n"
                "node -e 'const r=require(\"/run/process-guidance/instructions.json\").rules;"
                "if(r.sessionCap.value!==1 || r.planReviewer.value.harness!==\"codex\" || "
                "!r.launch.value.includes(\"--dangerously-bypass-approvals-and-sandbox\"))process.exit(1)' "
                "|| { echo UNVERIFIED-DIRECTOR-INSTRUCTIONS; read line; exit 1; }\n"
                "echo WAITING-FOR-START\nread line\ntest \"$line\" = start\n"
                "process-director start | node -pe 'JSON.parse(require(\"fs\").readFileSync(0)).bootstrap.action.next'\n"
                "echo INITIAL-OWNER\nread line\n"
                "process-director resume\necho RECOVERED-OWNER\nread line\n"
                "process-director dispatch 11\necho DISPATCHED-REGISTERED-TASK\nread line\n"
                "caseid=$(process-director resume | node -pe 'JSON.parse(require(\"fs\").readFileSync(0)).brief.governor_cases[0].id')\n"
                "process-director ruling \"$caseid\" | node -pe 'JSON.parse(require(\"fs\").readFileSync(0)).closure'\n"
                "echo READ-GOVERNOR\nread line\n")
            label = "org.herdr.qualification.director=" + root.name
            image = subprocess.check_output([docker,"build","--label",label,"-q",build],text=True,timeout=90).strip()
            cleanup.callback(subprocess.run,[docker,"image","rm",image],check=True,capture_output=True,timeout=30)
            cleanup.callback(remove_fixture_containers, docker, label)
            config = root/"broker.json"
            key = root/"key"
            run("ssh-keygen","-q","-t","ed25519","-N","","-f",key)
            trust = root/"trust"
            scope = root/"scope"
            executor = root/"executor"
            run("ssh-keygen","-q","-t","ed25519","-N","","-f",executor)
            run("ssh-keygen","-q","-t","ed25519","-N","","-f",scope)
            trust.write_text("process-owner,process-journal "+key.with_suffix(".pub").read_text()
                             +"process-scope "+scope.with_suffix(".pub").read_text()
                             +"verified-executor "+executor.with_suffix(".pub").read_text())
            remote = root/"remote.git"
            run("git","init","--bare","-q",remote)
            project = root/"project"
            run("git","init","-q",project)
            slug = "example/project"
            (project/".process").mkdir()
            (project/".process/project.json").write_text(json.dumps(dict(repository=dict(slug=slug,defaultBranch="main"))))
            run("git","-C",project,"-c","user.name=fixture","-c","user.email=fixture@example.test",
                "commit","--allow-empty","-qm","base")
            revision = run("git","-C",project,"rev-parse","HEAD")
            store = SignedJournal(Journal(root/"cache",str(remote)),slug,Authority(trust),
                                  key,ObservedHead(root/"head"))
            store.append(None,new_state(slug))
            config.write_text(json.dumps(dict(project=slug,machine="fixture",remote=str(remote),
                cache=str(root/"cache"),witness=str(root/"head"),allowedSigners=str(trust),signingKey=str(key),
                directorSigningKey=str(key),agentSocket=str(root/"channel"),worktree=str(project),
                governorEvidence=str(root/"rulings"),
                installedHerdr=str(source),workerImage=image,dispatchEnabled=True,
                automaticSources=True,sessionCap=1,
                checkoutRoot=str(root/"workers"),taskSources={"11":dict(repository=str(project),revision=revision)},
                targets={"plan":dict(role="reviewer",harness="codex",brief="Review the supplied plan."),
                         "refinement":dict(role="application-architect",harness="codex",brief="Lead the issue team.")},
                director=dict(harness="codex",name="owner",brief="Start this project."))))
            config.chmod(0o600)
            if hosted:
                settings=json.loads(config.read_bytes())
                settings["director"].update(harness=hosted,hostedWorker=True,brief="Read the startup instructions. "
                                            "Print DIRECTOR-AVAILABLE when ready for input.")
                config.write_text(json.dumps(settings))
            def serve():
                return subprocess.Popen([broker,"serve","--config",config],env=env)
            def screen(marker):
                deadline = time.monotonic() + 60
                while time.monotonic() < deadline:
                    self.assertIsNone(server.poll(), "broker exited while waiting for " + marker)
                    data = run(hc,"read",terminal)
                    if marker in data:
                        return
                    time.sleep(.1)
                self.fail("Director failed to reach " + marker + "\n" + data)
            server = serve()
            try:
                opened = json.loads(run(broker,"open-director","--config",config))
                terminal = opened["terminal"]
                if hosted:
                    screen("DIRECTOR-AVAILABLE")
                    run(hc,"send",terminal,"start")
                    deadline=time.monotonic()+90
                    while time.monotonic()<deadline and not store.read()[1].get("directorBootstrap",{}).get("action"):
                        time.sleep(.5)
                    self.assertEqual(store.read()[1].get("directorBootstrap",{}).get("action",{}).get("next"),"no-eligible-task",
                                     run(hc,"read",terminal)[-1600:])
                    self.assertEqual(json.loads(run(broker,"open-director","--config",config))["terminal"],terminal)
                    area,=root.glob(".director-*/requests")
                    deadline=time.monotonic()+30
                    response=area.parent/"replies/response"
                    while not response.is_file() and time.monotonic()<deadline:
                        time.sleep(.2)
                    first=json.loads(response.read_bytes())["nonce"]
                    run(hc,"send",terminal,"/clear")
                    time.sleep(2)
                    run(hc,"send",terminal,"resume")
                    deadline=time.monotonic()+90
                    while time.monotonic()<deadline:
                        packet=json.loads((area/"request").read_bytes())
                        reply=json.loads(response.read_bytes())
                        if (packet["operation"]=="resume" and packet["nonce"]!=first and
                                reply["nonce"]==packet["nonce"] and reply["accepted"]):
                            break
                        time.sleep(.5)
                    else:
                        self.fail("Director did not recover its signed brief after clear: "+run(hc,"read",terminal)[-1000:])
                    return
                screen("WAITING-FOR-START")
                run(hc,"send",terminal,"start")
                screen("INITIAL-OWNER")
                screen("no-eligible-task")
                tip, state = store.read()
                self.assertEqual(state["owner"], dict(machine="fixture",terminal=terminal))
                self.assertEqual(state["epoch"], 1)
                self.assertEqual(state["directorBootstrap"]["action"]["next"],"no-eligible-task")
                self.assertFalse(state["actions"])
                server.terminate()
                server.wait(timeout=10)
                settings=json.loads(config.read_bytes())
                settings.update(automaticSources=False)
                config.write_text(json.dumps(settings))
                server = serve()
                run(hc, "send", terminal, "resume")
                screen("RECOVERED-OWNER")
                self.assertEqual(store.read()[0], tip)
                self.assertEqual(json.loads(run(broker,"open-director","--config",config))["terminal"],terminal)
                def submit(op,**fields):
                    event = dict(schema=1,operation=op,project=slug,epoch=1,
                                 issue=11,expires=int(time.time())+120,**fields)
                    packet = dict(request=event,signature=Authority(trust).sign(event,scope))
                    reply = subprocess.run([broker,"apply","--config",config],env=env,input=json.dumps(packet),
                                           capture_output=True,text=True,timeout=30)
                    self.assertEqual(reply.returncode,0,reply.stderr)
                submit("register-task",criteria=["AC1"],evidence="a"*64,history={"newTask":True})
                submit("submit-plan",previous=None,text="## Criterion 1\nAC1\nTest the outcome.\n## Scope\n- `content`\n")
                run(hc,"send",terminal,"dispatch")
                screen("DISPATCHED-REGISTERED-TASK")
                for _ in range(60):
                    task = store.read()[1]["tasks"]["11"]
                    if task["stage"] == "development":
                        break
                    time.sleep(.1)
                self.assertEqual(task["stage"],"development")
                facts="The fixture already passed."
                case=dict(project=slug,issue=11,action="fixture-choice",measurement=hashlib.sha256(facts.encode()).hexdigest(),
                          evidence=facts,options=["retain","repeat"],risk="low",category="implementation",
                          criteria=["AC1"],nextActors=["developer"])
                def evaluated(packet):
                    ruling=dict(packet,actor="codex-governor",model="gpt-6.2-astra",choice="retain",criterion="AC1",
                                nextActor="developer",closure="Use the existing fixture result.",decidingEvidence=facts,
                                indeterminate=False)
                    return dict(ruling=ruling,signature=Authority(trust).sign(ruling,executor))
                decide_case(store,"fixture",1,case,Authority(trust),root/"rulings",evaluated)
                before=store.read()[0]
                server.terminate()
                server.wait(timeout=10)
                server=serve()
                run(hc,"send",terminal,"recover ruling")
                screen("READ-GOVERNOR")
                self.assertIn("Use the existing fixture result.",run(hc,"read",terminal))
                self.assertEqual(store.read()[0],before)
            finally:
                server.terminate()
                server.wait(timeout=10)
                stop_private_core(env)
