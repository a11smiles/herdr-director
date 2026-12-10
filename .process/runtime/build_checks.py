"""Run the project's default-branch build commands on an isolated copy of an exact train commit."""
import hashlib
import math
import os
import runpy
import sys
from contextlib import contextmanager
from contextvars import ContextVar
import json
from pathlib import Path
import re
import subprocess
import tempfile
import time
from time import sleep

from .authority import canonical
from .delivery import SHA
from .dispatch import Refused
from .settings import project_settings
from .worker import worker_argv
from .workspace import checkout, mount_checkout


_train_guard = ContextVar("train_guard", default=None)
_disposable_slot = ContextVar("disposable_slot", default=None)


def run_train_step(enabled, advance):
    """Keep a running build attached to the same Director start, including long subprocess waits."""
    window = enabled()
    if not window:
        return
    token = _train_guard.set(lambda: enabled() == window)
    try:
        return advance()
    finally:
        _train_guard.reset(token)


def confirm_train_running():
    guard = _train_guard.get()
    if guard is not None and not guard():
        raise Refused("Director stopped during train execution")


def wait_for_train(wait, timeout):
    if _train_guard.get() is None:
        return wait(timeout=timeout)
    deadline = time.monotonic() + timeout
    while True:
        confirm_train_running()
        try:
            return wait(timeout=min(5, max(0, deadline - time.monotonic())))
        except subprocess.TimeoutExpired:
            if time.monotonic() >= deadline:
                raise


def build_policy(repository,base,head):
    return configured_build(repository,base,head)[0]


def configured_build(repository,base,head):
    if not all(isinstance(value,str) and SHA.fullmatch(value) for value in (base,head)):
        raise Refused("train build requires exact base and head commits")
    git = ["git","--no-replace-objects","-C",repository]
    if subprocess.run([*git,"merge-base","--is-ancestor",base,head],capture_output=True,timeout=60).returncode:
        raise Refused("train head does not descend from the build base")
    result = subprocess.run([*git,"show",base+":.process/project.json"],capture_output=True,timeout=60)
    if result.returncode:
        raise Refused("project build commands unavailable on the default branch")
    try:
        raw = json.loads(result.stdout)
        policy = project_settings(raw)
    except (TypeError, ValueError, KeyError) as error:
        raise Refused("invalid default-branch train configuration: " + str(error)) from error
    commands = policy.get("train",{}).get("buildCommands")
    if (not isinstance(commands,list) or not commands
            or not all(isinstance(cmd,list) and cmd and all(isinstance(arg,str) and arg and "\0" not in arg
                                                          for arg in cmd) for cmd in commands)):
        raise Refused("invalid project train build commands")
    admission = raw.get("train", {}).get("loadAdmission")
    limits = {}
    if admission is not None:
        names = raw["train"].get("buildRows", [])
        if not isinstance(admission,dict) or set(admission) != {"limit","rows"}:
            raise Refused("train.loadAdmission requires a limit and named build rows")
        limit, rows = admission["limit"], admission["rows"]
        if (type(limit) not in (float,int) or not math.isfinite(limit) or limit <= 0
                or not isinstance(rows,list) or not rows
                or not all(isinstance(name,str) and names.count(name)==1 for name in rows)
                or len(set(rows))!=len(rows)):
            raise Refused("invalid train load threshold or heavy build rows")
        for name in rows:
            command = commands[names.index(name)]
            if commands.count(command)!=1:
                raise Refused("ambiguous heavy build command")
            limits[tuple(command)] = limit
    return commands, limits, policy.get("heavyRuns", {}).get("orphanReclaimSeconds", 3600)


def executor_load(image):
    command = ["cat", "/proc/loadavg"]
    code, out = run_container(worker_argv(image,command),image,command)
    try:
        value = float(out.split()[0])
    except (IndexError, ValueError):
        raise Refused("train executor returned no one-minute load") from None
    if code or not math.isfinite(value) or value < 0:
        raise Refused("train executor returned an invalid one-minute load")
    return value


@contextmanager
def train_admission(image, command, limit, bound=3600):
    if limit is None:
        yield None
        return
    if _train_guard.get() is None:
        raise Refused("heavy train admission requires the owning Director's active train")
    wrapper = runpy.run_path(str(Path(__file__).resolve().parents[1]/"scripts/heavy-lock.py"))
    settings = wrapper["load_settings"]({})
    bound = settings.get("orphanReclaimSeconds", bound)
    if not wrapper["whole"](bound, 1):
        raise Refused("orphanReclaimSeconds must be a positive whole number")
    path = str(Path.home()/".process/state/train-admission")
    folder = wrapper["open_folder"](path)
    waits = []
    started = time.monotonic()
    held = None
    try:
        while held is None:
            confirm_train_running()
            load = executor_load(image)
            if load <= limit:
                held, stale = wrapper["try_slot"](folder,1,path,"train")
                if held is not None:
                    if stale:
                        print("Train admission: reclaimed", stale, file=sys.stderr, flush=True)
                    break
            row = dict(load=load,limit=limit,elapsedSeconds=round(time.monotonic()-started,3),
                       reason="load" if load > limit else "train slot occupied")
            waits.append(row)
            print("Train admission:",json.dumps(row),file=sys.stderr,flush=True)
            sleep(30)
        confirm_train_running()
        wrapper["record"](held,command)
        token = _disposable_slot.set((wrapper, [held], bound))
        try:
            yield waits
        finally:
            _disposable_slot.reset(token)
    finally:
        if held is not None:
            wrapper["release"](held)
        os.close(folder)


def isolated_command(image,command,workspace):
    """Read the actual container exit status. Remove just this container on every exit."""
    helper = "/run/process-kit/scripts/pnpm-offline-check"
    if command[0] == "@process/scripts/pnpm-offline-check":
        command = [helper, *command[1:]]
    argv = mount_checkout(worker_argv(image,command),image,workspace,writable=True)
    if command[0] == helper:
        from .promotion_matrix import mount
        source = Path(__file__).resolve().parents[1] / "scripts/pnpm-offline-check"
        position = argv.index(image)
        argv[position:position] = ["--mount", mount(source, helper, True)]
    return run_container(argv,image,command)


def pinned_docker(executable):
    """Resolve the selected endpoint once; later context selections cannot redirect a slot check."""
    if os.environ.get("DOCKER_HOST") and not os.environ.get("DOCKER_CONTEXT"):
        return [executable, "--host", os.environ["DOCKER_HOST"]]
    info = json.loads(subprocess.check_output([executable,"context","inspect","--format","{{json .}}"],timeout=30))
    endpoint = info["Endpoints"]["docker"]
    if not endpoint.get("Host"):
        raise Refused("disposable executor has no Docker endpoint")
    prefix = [executable, "--host", endpoint["Host"]]
    material = info.get("TLSMaterial") or {}
    certificates = material.get("docker", [])
    if certificates or endpoint.get("SkipTLSVerify"):
        prefix.append("--tls" if endpoint.get("SkipTLSVerify") else "--tlsverify")
        folder = Path(info["Storage"]["TLSPath"])/"docker"
        for name, option in (("ca.pem","--tlscacert"),("cert.pem","--tlscert"),("key.pem","--tlskey")):
            if name in certificates:
                prefix.extend([option,str(folder/name)])
    return prefix


def run_container(argv,image,command,*,wait_timeout=3600,reservation=None):
    """Create, wait for, read and remove one isolated command container."""
    argv[1] = "create"
    argv.remove("--rm")
    argv.remove("--interactive")
    pos = argv.index(image)
    argv[pos:] = ["--log-driver=json-file","--log-opt=max-size=2m","--log-opt=max-file=1",
                  "--entrypoint",command[0],image,*command[1:]]
    reservation = reservation or _disposable_slot.get()
    docker = [argv[0]]
    if reservation:
        docker = pinned_docker(argv[0])
        engine = subprocess.check_output([*docker,"info","--format","{{.ID}}"],timeout=30).strip()
        if not engine:
            raise Refused("cannot establish disposable executor identity")
    proc = subprocess.run([*docker,*argv[1:]],stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=90)
    identity = proc.stdout.strip()
    if proc.returncode or not re.fullmatch("[0-9a-f]{64}",identity):
        raise Refused("failed to create the isolated build container")
    guard = None
    try:
        if reservation:
            wrapper, slots, bound = reservation
            guard = wrapper["guard_disposable"](identity, slots, bound, engine, docker)
        confirm_train_running()
        subprocess.run([*docker,"start",identity],capture_output=True,timeout=60,check=True)
        with subprocess.Popen([*docker,"wait",identity],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True) as waiter:
            try:
                stdout, stderr = wait_for_train(waiter.communicate,wait_timeout)
            finally:
                if waiter.poll() is None:
                    waiter.kill()
                    waiter.communicate()
            if waiter.returncode:
                raise subprocess.CalledProcessError(waiter.returncode,waiter.args,stdout,stderr)
        info = subprocess.check_output([*docker,"inspect","--format","{{json .State}}",identity],timeout=30)
        state = json.loads(info)
        if (state["Status"] != "exited" or state["Error"] or state["OOMKilled"]
                or str(state["ExitCode"]) != stdout.strip()):
            raise Refused("train build container did not record a normal command exit")
        log = subprocess.run([*docker,"logs",identity],stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                             check=True,timeout=30).stdout
        return state["ExitCode"],log
    finally:
        removed = False
        try:
            subprocess.run([*docker,"rm","--force","--volumes",identity],capture_output=True,check=True,timeout=60)
            removed = True
        finally:
            if guard:
                wrapper["finish_disposable"](guard, removed)


def verify_build(binding,base,head,image,*,run=isolated_command,archive=None,selected=None):
    repository,project = binding["root"],binding["slug"]
    current = subprocess.check_output(["git","--no-replace-objects","-C",repository,"rev-parse","--verify",
                                       "refs/remotes/origin/"+binding["branch"]+"^{commit}"],text=True,timeout=30)
    if current.strip() != base:
        raise Refused("build policy must come from the registered origin default branch")
    commands, limits, bound = configured_build(repository,base,head)
    if selected is not None:
        if selected not in commands:
            raise Refused("bisection check is absent from the default-branch build policy")
        commands = [selected]
    checks = []
    for index,cmd in enumerate(commands):
        action = hashlib.sha256(canonical([project,base,head,image,index,cmd])).hexdigest()
        with tempfile.TemporaryDirectory(prefix="process-build-") as scratch:
            tree = checkout(Path(scratch),repository,project,action,head,writable=True)
            with train_admission(image,cmd,limits.get(tuple(cmd)),bound) as waits:
                started = time.monotonic()
                code,log = run(image,cmd,tree)
                seconds = round(time.monotonic()-started,3)
        evidence = hashlib.sha256(log).hexdigest() if archive is None else archive(log)
        checks.append(dict(command=cmd,exit=code,log=evidence,seconds=seconds))
        if waits is not None:
            checks[-1]["admissionWaits"] = waits
        if code:
            break
    return dict(project=project,base=base,head=head,image=image,checks=checks,
                passed=len(checks)==len(commands) and all(row["exit"]==0 for row in checks))
