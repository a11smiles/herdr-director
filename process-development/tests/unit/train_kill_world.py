"""A hosted project small enough to cut a train off inside any of its steps.

The build service, the promotion service, the slot stamp, the preparation of an open train, the inventory screen, the
rebuild and finish stages, the final description writer, the merge writer and the recovery of the hosted validation
are the shipped ones. The hosted repository, its pull requests, the tracker, the hosted validation runs and the
programs that write to them are played here. Each played writer writes only what the hosted facts still lack, which
is what the shipped writer it stands for does on its own rerun, and keeps the guards that writer applies to a train
that moved.

A cut is the broker dying at a named point: everything the step would have done after it is lost, the journal keeps
what was committed before, and a broker started afterwards (new store, new services) takes the journal up.
"""
import contextlib
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
from unittest.mock import patch

from kit.runtime import assembly_service, promotion, promotion_finish, promotion_rebuild, promotion_record, train_threads
from kit.runtime.assembly_publish import Stale
from kit.runtime.authority import canonical
from kit.runtime.dispatch import Refused
from kit.runtime.journal import Conflict
from kit.runtime.plans import read_plan, save_bytes
from kit.runtime.principal_review import principal_cause
from kit.runtime.pull_review import ReviewEvidenceChanged

SLUG = "example/repo"
BUILD = SLUG + "/train-build/2026-12-03T06:00:00+00:00"
PROMOTION = SLUG + "/train-promotion/2026-12-03T06:30:00+00:00"
BRANCH = "train/2026-12-03-0630"
REF = "refs/heads/" + BRANCH
NUMBER = 40
IMAGE = "sha256:" + "a" * 64


class Cut(BaseException):
    """The broker died here. It is no Exception: nothing in the step may catch it and carry on."""


class DiskStore:
    """The journal as one file, so a broker started later reads only what an earlier one committed."""
    def __init__(self, path):
        self.path = Path(path)

    def read(self):
        data = json.loads(self.path.read_text())
        return data["tip"], data["state"]

    def append(self, base, state):
        tip = json.loads(self.path.read_text())["tip"] if self.path.exists() else 0
        if base != tip:
            raise Conflict()
        scratch = self.path.with_suffix(".new")
        scratch.write_text(json.dumps(dict(tip=tip + 1, state=state)))
        os.replace(scratch, self.path)
        return tip + 1


def sha(*parts):
    return hashlib.sha1(repr(parts).encode()).hexdigest()


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def done(argv, code=0, out=""):
    return subprocess.CompletedProcess(argv, code, out, "")


class Hosted:
    def __init__(self, root, *, cuts=(), base_moves=False, validation=("success",), risk="R2"):
        self.root = Path(root)
        self.cuts, self.seen, self.fired = list(cuts), {}, []
        self.tip = sha("base", 0)
        self.base_moves, self.moved = base_moves, False
        self.pulls = {11: dict(head=sha("pr", 11), issue=1, risk=risk), 12: dict(head=sha("pr", 12), issue=2, risk="R0")}
        self.ready = {11, 12}
        self.status = {1: "Ready", 2: "Ready"}
        self.train, self.ref = None, None
        self.runs, self.conclusions = [], list(validation)
        self.writes, self.work, self.refused = [], [], []
        self.tick, self.boots = 0, 0
        self.binding = dict(slug=SLUG, branch="main", root=str(self.root), project=dict(
            train=dict(timeZone="UTC", promotions=["06:30"], branchPrefix="train/", readyStatus="Ready", mergedStatus="Merged"),
            matrix=[dict(id="unit")], prMetadata=dict(security=dict(principalMinLevel="R2")), review=dict(codeReviewer="reviewer")))
        self.cfg = dict(machine="local", worktree=str(self.root), witness=str(self.root / "witness"), workerImage=IMAGE,
                        targets={"principal-review": dict(harness="claude", role="principal-security-architect")})

    # ---- the cut and the two kinds of record
    def at(self, name):
        """A named point of a step. The next cut fires on the visit it names (`name` or `name#2` for the second)."""
        self.seen[name] = self.seen.get(name, 0) + 1
        if self.cuts and self.cuts[0] in ((name,) if self.seen[name] == 1 else ()) + (f"{name}#{self.seen[name]}",):
            self.fired.append(self.cuts.pop(0))
            raise Cut(name)

    def wrote(self, kind, *what):
        """One write to the hosted project or one turn handed to a worker: what must never happen twice."""
        self.tick += 1
        self.writes.append((kind, *what))

    def now(self):
        return "2026-12-03T07:%02d:%02dZ" % divmod(self.tick, 60)

    # ---- the hosted description: the record, the metadata block and nothing else
    def body(self, record, block):
        return json.dumps(dict(record=record, block=block), sort_keys=True)

    def block(self, record, findings=None):
        rows = []
        for row in record["included"]:
            entry = dict(pr=row["pr"], head=row["head"])
            if findings is not None and str(row["pr"]) in findings:
                entry["security"] = dict(findings[str(row["pr"])], dropped=False)
            rows.append(entry)
        return dict(train=record["train"], prs=rows)

    def hosted_record(self, binding, train):
        if digest(self.train["body"]) != train["body"]:
            raise Refused("train description changed during preparation")
        return json.loads(self.train["body"])["record"]

    # ---- what the build and the rebuild read and produce
    def inventory(self, binding, ready):
        return dict(candidates=[dict(pr=pr, head=self.pulls[pr]["head"]) for pr in sorted(self.ready)], excluded=[])

    def captured(self, binding, slot, rows, promotion=None):
        prs = [dict(pr=row["pr"], head=row["head"]) for row in rows
               if row["pr"] in self.ready and self.pulls[row["pr"]]["head"] == row["head"]]
        prior = None
        if self.train and self.train["state"] == "OPEN":
            prior = dict(number=NUMBER, draft=self.train["draft"], body=self.train["body"], head=self.train["head"])
        packet = dict(branch=BRANCH, prs=prs, pages=[], prior=prior)
        if promotion:
            train = promotion["train"]
            if not prior or prior["head"] != train["head"] or digest(prior["body"]) != train["body"]:
                raise Refused("promotion rebuild input changed since its hosted readback")
            packet["promotion"] = train
        return packet

    def assembled(self, binding, packet, at, image, bundle):
        members = [(row["pr"], row["head"]) for row in packet["prs"]]
        head = sha("train", self.tip, members)
        run = "run-" + at
        included = [dict(pr=pr, head=commit, issue=self.pulls[pr]["issue"], added_by_run=run) for pr, commit in members]
        Path(bundle).write_bytes(canonical(dict(base=self.tip, head=head)))
        self.work.append(("assemble", head))
        self.at("assemble")
        return dict(record=dict(train=BRANCH, base=self.tip, head=head, included=included, dropped=[], runs=[]), run=run,
                    refs={REF: self.ref} if self.ref else {})

    def built(self, binding, storage, job, image):
        record = json.loads(read_plan(storage, job["assembly"]))["record"]
        self.work.append(("build", record["head"]))
        self.at("build")
        return dict(project=SLUG, base=record["base"], head=record["head"], image=image, passed=True,
                    checks=[dict(command=["make", "check"], exit=0, seconds=1, log="0" * 64)])

    def published(self, binding, packet, storage, saved, slot, lock):
        """publish_build and the train-publish it runs: the guards against a train that moved, then the push and the
        description, each written only when the hosted project does not hold it yet."""
        assembly = json.loads(read_plan(storage, saved["assembly"]))
        record = dict(assembly["record"])
        record["runs"] = [*record["runs"], dict(run=assembly["run"], kind="build", head=record["head"], result="PASS")]
        promoted = packet.get("promotion")
        kind = "promotion" if promoted else "build"
        if packet["branch"] != record["train"] or (not promoted and packet["prior"] and not packet["prior"]["draft"]):
            raise Refused("train is under promotion or belongs to a different slot")
        ready = {row["pr"]: row["head"] for row in packet["prs"]}
        if any(ready.get(row["pr"]) != row["head"] for row in record["included"]):
            raise Stale("a train participant left the Ready inventory")
        if self.tip != record["base"]:
            raise Stale("default branch advanced before train publication")
        if self.ref not in {assembly["refs"].get(REF), record["head"]}:
            raise Stale("train publication refs changed since assembly")
        if promoted:
            if self.train["head"] != promoted["head"]:
                raise Refused("hosted draft PR does not reference the published train")
            if self.train["body"] != packet["prior"]["body"]:
                raise Refused("promotion train description changed before its rebuild")
        if self.ref != record["head"]:
            self.ref = record["head"]
            if self.train:
                self.train["head"] = record["head"]
            self.wrote("push", record["head"])
        self.at(f"publish:{kind}:pushed")
        # train-record's write keeps only the text before the record: the metadata block of the description it
        # replaces is gone, and the metadata step that follows writes the one the new record calls for.
        text = self.body(record, None)
        if not self.train:
            self.wrote("create", NUMBER)
            self.train = dict(state="OPEN", draft=True, title="[train] draft", body=text, head=self.ref, merge=None,
                              createdAt=self.now(), lastEditedAt=None, readyAt=None)
        elif self.train["body"] != text:
            self.wrote("describe", digest(text))
            self.train.update(body=text, lastEditedAt=self.now())
        self.at(f"publish:{kind}:written")
        return dict(pr=NUMBER, branch=BRANCH, head=record["head"], record=save_bytes(storage, canonical(record)))

    def metadata(self, binding, published, storage, lock, findings=None):
        """train_metadata: the block the record calls for, written when the hosted one differs."""
        record = json.loads(read_plan(storage, published["record"]))
        train = self.train
        if (not train or train["state"] != "OPEN" or train["head"] != published["head"]
                or (not published.get("promotion") and not train["draft"])):
            raise Refused("hosted draft PR does not reference the published train")
        hosted = json.loads(train["body"])
        if hosted["record"] != record:
            raise Refused("train record changed before metadata verification")
        expected = self.block(record, findings)
        if hosted["block"] != expected:
            text = self.body(record, expected)
            self.wrote("metadata", digest(text))
            train.update(body=text, lastEditedAt=self.now())
        self.at("metadata:" + ("findings" if findings is not None else "promotion" if published.get("promotion") else "build"))
        return save_bytes(storage, canonical(expected))

    def provenance(self, binding, publication, metadata, storage):
        self.at("provenance")
        return dict(pr=NUMBER, head=self.train["head"], body=digest(self.train["body"]), report=dict(exit=0, manual=[]),
                    candidates=[])

    # ---- what the promotion reads and produces
    def member_metadata(self, binding, pr, head):
        return dict(pr=pr, head=head, current=True, valid=True, validationReport="",
                    evidence=dict(risk=dict(floor=self.pulls[pr]["risk"])))

    def measured(self, binding, path, train, image, rows, archive):
        self.work.append(("matrix", train["head"]))
        result = dict(pr=train["pr"], base=train["base"], head=train["head"], image=image, rows={row: "PASS" for row in rows},
                      exit=0, files={"evidence.md": archive(b"# evidence\n")})
        if self.base_moves and not self.moved:
            # Somebody else's merge lands on the default branch, and a third pull request became Ready meanwhile.
            self.moved = True
            self.tip = sha("base", 1)
            self.pulls[13] = dict(head=sha("pr", 13), issue=3, risk="R0")
            self.ready.add(13)
            self.status[3] = "Ready"
        self.at("matrix")
        return result

    def principal_packet(self, binding, train, selected, spec, storage):
        return dict(pr=train["pr"], head=train["head"], base=train["base"], harness="claude", model="model", assessor="assessor",
                    changes=[dict(pr=row["pr"], head=row["head"], risk=row["risk"]) for row in selected])

    def principal(self, store, slot, saved, storage, observe):
        """The principal review: one worker turn for each measured packet, found again by its cause."""
        evidence = saved["preparation"]["principalEvidence"]
        packet = json.loads(read_plan(storage, evidence))
        cause = principal_cause(packet)
        revision, state = store.read()
        for action in state["actions"].values():
            if action["cause"] == cause:
                return action
        answer = dict(pr=packet["pr"], head=packet["head"], evidence=evidence, results={
            str(row["pr"]): dict(assessor="assessor", verdict="pass", findings=[]) for row in packet["changes"]})
        action = dict(id="principal-" + cause[-8:], status="settled", stage="principal-review", disposition="approved",
                      pr=packet["pr"], head=packet["head"], evidence=evidence, cause=cause,
                      assessment=save_bytes(storage, canonical(answer)))
        state["actions"][action["id"]] = action
        store.append(revision, state)
        self.wrote("principal-review", cause)
        self.at("principal")
        return action

    def principal_findings(self, binding, observation, prepared, action, storage, lock):
        train = observation["train"]
        hosted = self.hosted_record(binding, train)
        publication = dict(pr=train["pr"], head=train["head"], branch=observation["branch"], promotion=True,
                           record=save_bytes(storage, canonical(hosted)))
        answer = json.loads(read_plan(storage, action["assessment"]))
        block = self.metadata(binding, publication, storage, lock, findings=answer["results"])
        return dict(metadata=block, drops=[], assessment=action["assessment"])

    def final_intent(self, binding, observation, prepared, storage, record):
        """final_description: the description the train is merged with, refused when its block is not the verified one."""
        train = observation["train"]
        if digest(self.train["body"]) != train["body"]:
            raise ReviewEvidenceChanged("train body changed before preparing the matrix report")
        block = json.loads(self.train["body"])["block"]
        if block is None or [(r["pr"], r["head"]) for r in block["prs"]] != [(r["pr"], r["head"]) for r in record["included"]]:
            raise Refused("final train metadata does not cover the included heads")
        if prepared.get("principal") and block != json.loads(read_plan(storage, prepared["principalReport"]["metadata"])):
            raise Refused("final train is missing its verified principal findings")
        final = dict(record, matrix=prepared["matrix"]["rows"])
        text = self.body(final, block)
        return dict(publication=dict(pr=NUMBER, branch=BRANCH, head=train["head"], promotion=True,
                                     record=save_bytes(storage, canonical(final))),
                    title="[train] %s: %d PRs" % (BRANCH.removeprefix("train/"), len(final["included"])),
                    body=save_bytes(storage, text.encode()), previous=train["body"], metadata=save_bytes(storage, canonical(block)))

    def pull(self, binding, number, head, **_):
        train = self.train
        return dict(state=train["state"], base="main", headBranch=BRANCH, body=train["body"], unresolved=[], draft=train["draft"],
                    mergeState="CLEAN", mergeable="MERGEABLE", lastEditedAt=train["lastEditedAt"],
                    readyAt=train["readyAt"] or train["createdAt"])

    def read(self, args):
        """Every read the shipped code makes of the hosted project through gh."""
        path = args[1]
        if path == "graphql":
            return self.trains()
        if path == f"repos/{SLUG}/pulls/{NUMBER}":
            train = self.train
            side = dict(repo=dict(full_name=SLUG))
            return dict(number=NUMBER, state="open" if train["state"] == "OPEN" else "closed", draft=train["draft"],
                        title=train["title"], body=train["body"], head=dict(side, ref=BRANCH, sha=train["head"]),
                        base=dict(side, ref="main"))
        if "/workflows/trusted-train.yml/runs?" in path:
            if not path.endswith("&page=1"):
                return dict(workflow_runs=[])
            for run in self.runs:
                if run["status"] == "queued":
                    run["status"] = "in_progress"
                elif run["status"] == "in_progress":
                    run.update(status="completed", conclusion=self.conclusions.pop(0) if self.conclusions else "success")
            if any(run["status"] != "completed" for run in self.runs):
                self.at("validation")
            return dict(workflow_runs=copy.deepcopy(self.runs))
        if "/jobs?" in path:
            run = next(row for row in self.runs if f"/runs/{row['id']}/" in path)
            return dict(jobs=[dict(name=run["receipt"], status=run["status"], conclusion=run["conclusion"])])
        raise AssertionError(f"unexpected hosted read {args}")

    def trains(self):
        nodes = []
        if self.train:
            train = self.train
            merged = train["state"] == "MERGED"
            nodes.append(dict(id="PR_40", number=NUMBER, state=train["state"], body=train["body"], baseRefName="main",
                              headRefName=BRANCH, headRefOid=train["head"], headRepository=dict(nameWithOwner=SLUG),
                              merged=merged, mergeCommit=dict(oid=train["merge"]) if merged else None))
        return dict(data=dict(repository=dict(nameWithOwner=SLUG, defaultBranchRef=dict(name="main", target=dict(oid=self.tip)),
                    pullRequests=dict(totalCount=len(nodes), pageInfo=dict(hasNextPage=False, endCursor=None), nodes=nodes))))

    # ---- the programs that write to the hosted project
    def command(self, argv, **options):
        argv = [str(item) for item in argv]
        if argv[0].rsplit("/", 1)[-1] in ("bash", "sh", "node") or argv[0].rsplit("/", 1)[-1].startswith("python"):
            argv = argv[1:]  # a script of the kit is started by naming its interpreter
            while argv[0].startswith("-"):
                argv = argv[1:]
        train = self.train
        if argv[:3] == ["gh", "pr", "ready"]:
            if "--undo" in argv:
                self.wrote("draft")
                train["draft"] = True
            else:
                self.wrote("ready")
                train.update(draft=False, readyAt=self.now())
                self.runs.append(dict(id=900 + len(self.runs), event="pull_request_target", status="queued", conclusion=None,
                                      path=".github/workflows/trusted-train.yml", display_title=f"trusted-train-{NUMBER}",
                                      head_repository=dict(full_name=SLUG), run_number=1 + len(self.runs), run_attempt=1,
                                      created_at=self.now(),
                                      receipt=f"train-{NUMBER}-{self.tip}-{train['head']}-{digest(train['body'])}"))
            self.at("ready")
            return done(argv)
        if argv[:4] == ["gh", "api", "-X", "POST"] and argv[4].endswith("/rerun"):
            run = next(row for row in self.runs if f"/runs/{row['id']}/" in argv[4])
            self.wrote("rerun", run["id"], run["run_attempt"])
            run.update(run_attempt=run["run_attempt"] + 1, status="queued", conclusion=None)
            self.at("rerun")
            return done(argv)
        if argv[:4] == ["gh", "api", "--method", "PATCH"]:
            data = json.loads(options["input"])
            self.wrote("final-description", digest(data["body"]))
            train.update(title=data["title"], body=data["body"], lastEditedAt=self.now())
            self.at("final")
            return done(argv)
        if argv[0].endswith("/train-promote"):
            verified = next(item.split("=", 1)[1] for item in argv if item.startswith("--verified-body="))
            if train["state"] == "OPEN" and (train["draft"] or digest(train["body"]) != verified):
                return done(argv, 2)
            return done(argv, 0, json.dumps(self.promoted()))
        raise AssertionError(f"unexpected command {argv}")

    def promoted(self):
        """train-promote: the merge unless the hosted project already shows it, then Merged on each issue still Ready."""
        train = self.train
        if train["state"] != "MERGED":
            self.wrote("merge", train["head"])
            train.update(state="MERGED", merge=sha("merge", train["head"]))
            self.tip = train["merge"]
            self.at("merge")
        tasks = []
        for row in json.loads(train["body"])["record"]["included"]:
            if self.status[row["issue"]] == "Ready":
                self.wrote("status", row["issue"], "Merged")
                self.status[row["issue"]] = "Merged"
                self.at("status")
            tasks.append(dict(issue=row["issue"], changes=[dict(pr=row["pr"], head=row["head"])]))
        return dict(pr=NUMBER, train=BRANCH, exit=0, verified_merge=train["merge"], left=[], verified_tasks=tasks)

    def reconciled(self, binding, observation, lock):
        report = self.promoted()
        self.at("reconcile")
        return report

    # ---- the broker
    @contextlib.contextmanager
    def installed(self):
        record = promotion_record
        project = lambda _: copy.deepcopy(self.binding)
        checkout = lambda binding: contextlib.nullcontext(binding)
        with contextlib.ExitStack() as stack:
            for target, name, value in (
                    (promotion, "project_binding", project), (assembly_service, "project_binding", project),
                    (promotion, "read_record", self.hosted_record), (promotion, "review_checkout", checkout),
                    (record, "review_checkout", checkout), (record, "git", lambda *_: self.tip),
                    (record, "inspect_pull", self.pull), (record, "current_train_checks", lambda *_, **__: True),
                    (train_threads, "open_threads", lambda *_, **__: []),
                    (record.train_validation_runs, "__defaults__", (self.read,)),
                    (record.train_metadata_check_passed, "__defaults__", (self.read,))):
                stack.enter_context(patch.object(target, name, value))
            for function, values in (
                    (promotion.observe_train, dict(read=self.read)),
                    (promotion.prepare_open_train, dict(record=self.hosted_record, metadata=self.member_metadata,
                                                        aggregate=lambda *_: None, member_checks=lambda *_, **__: {},
                                                        queue=self.inventory)),
                    (promotion.promotion_screen, dict(queue=self.inventory,
                                                      screen=lambda source, branch, rows, lock: dict(joined=rows, report=None))),
                    (promotion_finish.finish, dict(describe=self.final_intent, measure=self.provenance,
                                                   member_checks=lambda *_, **__: {})),
                    (promotion_rebuild.rebuild, dict(capture=self.captured, assemble=self.assembled, build=self.built,
                                                     publish=self.published, metadata=self.metadata)),
                    (record.recover_train_validation, dict(read=self.read)),
                    (record.rerun_hosted, dict(run=self.command)), (record.promote_verified, dict(run=self.command)),
                    (record.publish_final_description, dict(read=self.read, run=self.command))):
                stack.enter_context(patch.dict(function.__kwdefaults__, values))
            stack.enter_context(patch.dict(record._waits, clear=True))
            stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
            yield self

    def boot(self):
        """A broker starts: it holds nothing but the journal and the evidence folders the last one left."""
        self.boots += 1
        self.store = DiskStore(self.root / "journal.json")
        self.builds = assembly_service.AssemblyService(self.cfg, self.store, lambda: True)
        self.promotions = promotion.PromotionService(self.cfg, self.store, lambda: True,
                                                     principal=lambda *args: self.principal(self.store, *args))
        self.promotions.sweep_at = float("inf")

    def shut(self):
        self.builds.close()
        self.promotions.close()

    def pass_once(self):
        """One pass of the broker over the train: the build until its slot ends, then the promotion slot."""
        _, state = self.store.read()
        if state["jobs"][BUILD]["state"] != "complete":
            return self.builds.advance(capture=self.captured, assemble=self.assembled, build=self.built, publish=self.published,
                                       metadata=self.metadata, provenance=self.provenance, member_checks=lambda *_, **__: {},
                                       close=lambda *_, **__: None)
        if PROMOTION not in state["jobs"]:
            revision, state = self.store.read()
            state["jobs"][PROMOTION] = dict(job="train-promotion", state="reserved")
            return self.store.append(revision, state)
        return self.promotions.advance(reconcile=self.reconciled, source=lambda cache, binding, train: Path(cache) / train["head"][:12],
                                       measure=self.measured, principal_source=self.principal_packet,
                                       principal_write=self.principal_findings)

    def drive(self, limit=120):
        """Run the train from its build to its merged slot, starting a new broker wherever one is cut off."""
        DiskStore(self.root / "journal.json").append(0, dict(
            project=SLUG, owner=dict(machine="local"), epoch=1, actions={}, tasks={},
            jobs={BUILD: dict(job="train-build", state="reserved",
                              candidates=[dict(pr=pr, head=self.pulls[pr]["head"]) for pr in sorted(self.ready)])}))
        self.boot()
        for _ in range(limit):
            _, state = self.store.read()
            if state["jobs"].get(PROMOTION, {}).get("state") == "complete":
                break
            try:
                self.pass_once()
            except Cut:
                self.shut()
                self.boot()
            except (Refused, Conflict) as error:
                # The broker's poll says this and tries again a pass later.
                self.refused.append(" ".join(str(error).split()))
        self.shut()
        return self

    def outcome(self):
        """Where the train ended: the journal's two slots and the hosted project."""
        _, state = DiskStore(self.root / "journal.json").read()
        return dict(jobs=state["jobs"], actions=state["actions"], train=self.train, ref=self.ref, tip=self.tip,
                    status=self.status, runs=[(run["run_attempt"], run["status"], run["conclusion"]) for run in self.runs])


def play(root, **scenario):
    """One train in a project under `root`, cut where the scenario says."""
    world = Hosted(root, **scenario)
    with world.installed():
        return world.drive()
