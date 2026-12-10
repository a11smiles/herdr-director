"""Live acceptance against an onboarded project with three independent Planned Tasks.

DIRECTOR_E2E_CONFIG names the broker registration. DIRECTOR_E2E_TERMINAL is an
ordinary project Herdr terminal. Run this module with unittest. By default the
test sends exactly one 'start'. DIRECTOR_E2E_OBSERVE=1 attaches to a start
already issued by the operator. The test never names an issue to the Director,
calls dispatch, settles an action, or changes tracker status.

For a newly commissioned disposable board, DIRECTOR_E2E_BOARD points to JSON
with board (number), iteration and status (each containing field and value
IDs). The test provisions three independent files as native GitHub Tasks after
the Director records intake. Their status value must be Planned.
"""
import json
import hashlib
import os
from pathlib import Path
import runpy
import subprocess
import time
import unittest


def read_json(*argv):
    return json.loads(subprocess.check_output(argv, text=True, timeout=45))


def desktop_spaces(deadline):
    """Keep the same observation when Herdr reconnects its desktop window."""
    while True:
        try:
            return json.loads(subprocess.check_output(("herdr-app","ls"),text=True,
                              stderr=subprocess.PIPE,timeout=45))["spaces"]
        except subprocess.CalledProcessError as error:
            remaining=deadline-time.monotonic()
            if remaining<=0 or error.returncode!=2 or "no Herdr window at " not in (error.stderr or ""):
                raise
            time.sleep(min(3,remaining))


def saw_start(previously_seen, project, terminal):
    if previously_seen:
        return True
    transcript = subprocess.check_output(["hc", "read", "--lines", "100", terminal], text=True, timeout=20)
    return (f" in {terminal}." in transcript and "Director start submitted for " in transcript
            or any(prefix in transcript for prefix in (f"Started {project} in {terminal}.",f"Director {project} in {terminal}.")))


def desktop_id(terminal, label):
    machine, separator, _ = terminal.rpartition("/")
    return machine + separator + label


def archived(settings, suffix, digest):
    data = (Path(settings["witness"]).with_suffix(suffix)/digest).read_bytes()
    if hashlib.sha256(data).hexdigest()!=digest:
        raise AssertionError("Evidence digest mismatch: "+digest)
    return data


def verify_development(settings,action,expected=None):
    project = hashlib.sha256(settings["project"].encode()).hexdigest()
    area = Path(settings["checkoutRoot"])/(project+"-"+action["id"])
    head = action["head"]
    git = ["git","--git-dir",str(area/("verified-"+head+".git"))]
    base = (area/"grant/base").read_text().strip()
    changed = subprocess.check_output([*git,"diff","--name-only",base,head],
                                      text=True,timeout=15).splitlines()
    if not changed:
        raise AssertionError("Developer's reported commit contains no changed files")
    if expected:
        path,content = expected
        actual = subprocess.check_output([*git,"show",head+":"+path],timeout=15)
        if actual!=content.encode():
            raise AssertionError(f"Wrong file bytes at {head}:{path}")
    return head


def align_artifact(work,head):
    if work.get("development")!=head:
        work.pop("development",None)
        work.pop("qa",None)


def includes_criteria(plan,criteria):
    text=" ".join(plan.split())
    return all(" ".join(criterion.split()) in text for criterion in criteria)


def require_unattended(questions, issues):
    for key, question in questions.items():
        if question["issue"] in issues and question["state"] in {"open", "answered"}:
            raise AssertionError(f"Unattended run required owner input on #{question['issue']} (question {key})")


def working_issues(state, visible_issues):
    active_stages = {"refinement", "plan", "development", "conformance", "qa", "completion"}
    return {issue for issue in visible_issues if state["tasks"][str(issue)]["stage"] in active_stages}


class DirectorPipeline(unittest.TestCase):
    def test_one_start_fills_three_slots_and_produces_work_in_each_issue_session(self):
        config = Path(os.environ["DIRECTOR_E2E_CONFIG"])
        origin = os.environ["DIRECTOR_E2E_TERMINAL"]
        settings = json.loads(config.read_text())
        broker = config.resolve().parents[1]/"bin/process-broker"
        def snapshot():
            return read_json(broker, "state", "--config", config)["state"]

        project = settings["project"]
        terminal = read_json("hc","get","--json",origin)
        self.assertEqual(Path(terminal["cwd"]).resolve(),Path(settings["worktree"]).resolve())
        self.assertEqual(terminal["state"],"live")
        director_space = desktop_id(origin, terminal["labels"]["herdr.space"])
        observe_only = os.environ.get("DIRECTOR_E2E_OBSERVE")=="1"
        fixture = None
        if os.environ.get("DIRECTOR_E2E_BOARD"):
            fixture_type = runpy.run_path(str(Path(__file__).with_name("palette_fixture.py")))["PaletteFixture"]
            board=json.loads(Path(os.environ["DIRECTOR_E2E_BOARD"]).read_text())
            self.assertFalse(observe_only,"Attaching to an operator's start must be read-only")
            repository=json.loads((Path(settings["worktree"])/".process/project.json").read_text())["repository"]
            base=repository.get("defaultBranch") or subprocess.check_output(
                ["git","-C",settings["worktree"],"symbolic-ref","refs/remotes/origin/HEAD"],text=True
            ).strip().removeprefix("refs/remotes/origin/")
            fixture=fixture_type(dict(board,project=project,base=base),self)
        if not observe_only:
            prior = snapshot()
            self.assertTrue(project.split("/")[-1].startswith("herdr-process-vetting-"),
                            "Only the disposable qualification project accepts a test-issued start")
            self.assertFalse(prior.get("owner"), "The test needs an unclaimed project for a new start")
            subprocess.run(["hc","send",origin,"start"],check=True,timeout=20)
        seconds = int(os.environ.get("DIRECTOR_E2E_SECONDS","1800"))
        deadline = time.monotonic()+seconds
        spaces = {}
        tabs = {}
        visible = set()
        epoch = None
        progress = {}
        owned = set()
        peak = 0
        start_confirmed = not fixture or Path(terminal["argv"][0]).name != "claude"
        stages = ("refinement","plan","development","qa")
        observed_stages = (*stages, "conformance", "completion", "issue-team")
        while True:
            state = snapshot()
            if fixture:
                require_unattended(state.get("questions", {}), fixture.expected)
            owner = state.get("owner") or {}
            if owner.get("terminal")==origin:
                start_confirmed = saw_start(start_confirmed, project, origin)
                if epoch is None:
                    epoch = state["epoch"]
                    print(f"Director {origin} owns {project}, epoch {epoch}",flush=True)
                self.assertEqual(state["epoch"],epoch,"Director relaunched during the test")
                self.assertEqual(state["project"],project)
                if fixture and state.get("scopeIntake") and not fixture.expected:
                    fixture.seed()
                for issue, task in state.get("tasks",{}).items():
                    if fixture and int(issue) not in fixture.expected:
                        continue
                    if (task.get("registrationOrigin") and task.get("scope_evidence")
                            and (observe_only or issue not in prior.get("tasks",{}))):
                        if int(issue) not in owned:
                            print(f"Selected #{issue} with scope {task['scope_evidence']}",flush=True)
                            owned.add(int(issue))
                rows = read_json("hc","ls","--all","--json","--label","process.project="+project)
                by_address = {r["address"]:r for r in rows["terminals"]}
                desktop = {s["id"]:s for s in desktop_spaces(deadline)}
                for action in state["actions"].values():
                    issue,stage = action["issue"],action["stage"]
                    if action["epoch"]!=epoch or issue not in owned or stage not in observed_stages:
                        continue
                    receipt = action["id"]
                    worker = action.get("terminal")
                    self_stage=action.get("architectRequest",{}).get("selfStage")==stage
                    if fixture and stage=="qa":
                        self.assertEqual(self_stage,fixture.lanes[issue]=="Trivial",
                                         f"QA ownership differs from the {fixture.lanes[issue]} lane on #{issue}")
                    if receipt not in tabs and worker in by_address:
                        row = read_json("hc","get","--json",worker)
                        labels = row["labels"]
                        lead=state["issueTeams"][str(issue)]
                        self.assertEqual(labels["process.action"],lead if self_stage else receipt)
                        self.assertEqual(labels["process.project"],project)
                        if stage=="issue-team" or self_stage:
                            self.assertEqual(worker,state["actions"][lead]["terminal"])
                            self.assertEqual(row["parent"],origin)
                        else:
                            self.assertEqual(action["architectRequest"]["lead"],lead)
                            self.assertEqual(row["parent"],state["actions"][lead]["terminal"])
                        group = desktop_id(worker, labels["herdr.space"])
                        tab = desktop_id(worker, labels["herdr.tab"])
                        self.assertNotEqual(group,director_space)
                        self.assertEqual(spaces.setdefault(issue,group),group)
                        self.assertEqual(len(set(spaces.values())),len(spaces))
                        if not self_stage and stage!="issue-team":
                            self.assertNotIn(tab,[item[1] for item in tabs.values()])
                            self.assertNotIn(worker,[item[0] for item in tabs.values()])
                        tabs[receipt] = (worker,tab)
                    if receipt in tabs and receipt not in visible:
                        screen = desktop.get(spaces[issue],{})
                        role = settings["targets"]["refinement" if stage=="issue-team" or self_stage else stage]["role"]
                        for prefix in ("codex-","claude-","copilot-"):
                            role = role.removeprefix(prefix)
                        if any(t["id"]==tabs[receipt][1] and t["name"]==f"{role}-{issue}"
                               and any(p["terminal"]==worker for p in t["terminals"]) for t in screen.get("tabs",[])):
                            visible.add(receipt)
                            print(f"Visible #{issue} {stage}: {worker} in {spaces[issue]} / {tabs[receipt][1]}",flush=True)
                    if receipt not in visible or action["status"]!="settled" or action["disposition"]!="approved":
                        continue
                    self.assertTrue(action.get("acknowledgedAt"))
                    work = progress.setdefault(issue,{})
                    task = state["tasks"][str(issue)]
                    if stage=="issue-team":
                        review=state["actions"][action["readyReceipt"]]
                        self.assertEqual((review["issue"],review["stage"],review["disposition"]),
                                         (issue,"delivery-review","approved"))
                        self.assertEqual(action["reviewVerdict"]["head"],review["head"])
                        work["ready"]=review["head"]
                    artifact = state["actions"].get(task.get("artifact"),{})
                    align_artifact(work,artifact.get("head"))
                    if stage in work:
                        continue
                    if stage=="refinement" and action.get("assessment"):
                        work[stage] = action["assessment"]
                    if stage=="plan" and action.get("plan")==task.get("approvedPlan") and action.get("plan"):
                        plan = archived(settings,".plans",action["plan"]).decode()
                        self.assertTrue(includes_criteria(plan,task["criteria"]),f"Plan omits a criterion of #{issue}")
                        work[stage] = action["plan"]
                    if stage=="development" and action.get("head") and task.get("artifact")==receipt:
                        work[stage] = verify_development(settings,action,fixture.expected[issue] if fixture else None)
                    if stage=="qa" and action.get("assessment") and action.get("inputHead")==work.get("development") and work.get("development"):
                        qa = json.loads(archived(settings,".qa-evidence",action["assessment"]))
                        self.assertEqual((qa["issue"],qa["head"],qa["plan"]),(issue,work["development"],task["approvedPlan"]))
                        self.assertEqual(len(qa["criteria"]),len(task["criteria"]))
                        self.assertTrue(all(row["evidence"] for row in qa["criteria"]))
                        work[stage] = action["assessment"]
                current_issues = {
                    state["actions"][receipt]["issue"] for receipt in visible
                    if state["actions"][receipt]["status"] == "acknowledged"
                    and by_address.get(tabs[receipt][0], {}).get("state") == "live"
                    and any(tab["id"] == tabs[receipt][1] and
                           any(pane["terminal"] == tabs[receipt][0] for pane in tab["terminals"])
                           for tab in desktop.get(spaces[state["actions"][receipt]["issue"]], {}).get("tabs", []))
                }
                peak=max(peak,len(working_issues(state,current_issues)))
                live_settled = [worker for receipt,(worker,_) in tabs.items()
                                if state["actions"][receipt]["status"]=="settled"
                                and not state["actions"][receipt].get("architectRequest",{}).get("selfStage")
                                and by_address.get(worker,{}).get("state")=="live"]
                if peak>=3 and not live_settled and sum(all(stage in work for stage in stages)
                        and work.get("ready")==work["development"] for work in progress.values())>=3:
                    self.assertTrue(start_confirmed, "The ordinary Claude session must show the successful broker start to its user")
                    print(json.dumps(dict(epoch=epoch,peakConcurrentIssues=peak,issues=progress,sessions=spaces,tabs=tabs),sort_keys=True))
                    if fixture:
                        fixture.release()
                    return
            if time.monotonic()>=deadline:
                self.fail(json.dumps(dict(owner=owner,epoch=epoch,
                    bootstrap=(state.get("directorBootstrap") or {}).get("action"),
                    selected=sorted(owned),peakConcurrentIssues=peak,sessions=spaces,tabs=tabs,work=progress,
                    liveSettled=live_settled if owner.get("terminal")==origin else []),sort_keys=True))
            time.sleep(min(3,max(0,deadline-time.monotonic())))
