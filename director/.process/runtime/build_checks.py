"""Run the project's default-branch build commands on an isolated copy of an exact train commit."""
import hashlib
from contextvars import ContextVar
import json
from pathlib import Path
import re
import subprocess
import tempfile
import time

from .authority import canonical
from .delivery import SHA
from .dispatch import Refused
from .settings import project_settings
from .worker import worker_argv
from .workspace import checkout, mount_checkout


_train_guard = ContextVar("train_guard", default=None)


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
    if not all(isinstance(value,str) and SHA.fullmatch(value) for value in (base,head)):
        raise Refused("train build requires exact base and head commits")
    git = ["git","--no-replace-objects","-C",repository]
    if subprocess.run([*git,"merge-base","--is-ancestor",base,head],capture_output=True,timeout=60).returncode:
        raise Refused("train head does not descend from the build base")
    result = subprocess.run([*git,"show",base+":.process/project.json"],capture_output=True,timeout=60)
    if result.returncode:
        raise Refused("project build commands unavailable on the default branch")
    try:
        policy = project_settings(json.loads(result.stdout))
    except (TypeError, ValueError, KeyError) as error:
        raise Refused("invalid default-branch train configuration: " + str(error)) from error
    commands = policy.get("train",{}).get("buildCommands")
    if (not isinstance(commands,list) or not commands
            or not all(isinstance(cmd,list) and cmd and all(isinstance(arg,str) and arg and "\0" not in arg
                                                          for arg in cmd) for cmd in commands)):
        raise Refused("invalid project train build commands")
    return commands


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


def run_container(argv,image,command,*,wait_timeout=3600):
    """Create, wait for, read and remove one isolated command container."""
    argv[1] = "create"
    argv.remove("--rm")
    argv.remove("--interactive")
    pos = argv.index(image)
    argv[pos:] = ["--log-driver=json-file","--log-opt=max-size=2m","--log-opt=max-file=1",
                  "--entrypoint",command[0],image,*command[1:]]
    proc = subprocess.run(argv,stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=90)
    identity = proc.stdout.strip()
    if proc.returncode or not re.fullmatch("[0-9a-f]{64}",identity):
        raise Refused("failed to create the isolated build container")
    try:
        confirm_train_running()
        subprocess.run(["docker","start",identity],capture_output=True,timeout=60,check=True)
        with subprocess.Popen(["docker","wait",identity],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True) as waiter:
            try:
                stdout, stderr = wait_for_train(waiter.communicate,wait_timeout)
            finally:
                if waiter.poll() is None:
                    waiter.kill()
                    waiter.communicate()
            if waiter.returncode:
                raise subprocess.CalledProcessError(waiter.returncode,waiter.args,stdout,stderr)
        info = subprocess.check_output(["docker","inspect","--format","{{json .State}}",identity],timeout=30)
        state = json.loads(info)
        if (state["Status"] != "exited" or state["Error"] or state["OOMKilled"]
                or str(state["ExitCode"]) != stdout.strip()):
            raise Refused("train build container did not record a normal command exit")
        log = subprocess.run(["docker","logs",identity],stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                             check=True,timeout=30).stdout
        return state["ExitCode"],log
    finally:
        subprocess.run(["docker","rm","--force","--volumes",identity],capture_output=True,check=True,timeout=60)


def verify_build(binding,base,head,image,*,run=isolated_command,archive=None,selected=None):
    repository,project = binding["root"],binding["slug"]
    current = subprocess.check_output(["git","--no-replace-objects","-C",repository,"rev-parse","--verify",
                                       "refs/remotes/origin/"+binding["branch"]+"^{commit}"],text=True,timeout=30)
    if current.strip() != base:
        raise Refused("build policy must come from the registered origin default branch")
    commands = build_policy(repository,base,head)
    if selected is not None:
        if selected not in commands:
            raise Refused("bisection check is absent from the default-branch build policy")
        commands = [selected]
    checks = []
    for index,cmd in enumerate(commands):
        action = hashlib.sha256(canonical([project,base,head,image,index,cmd])).hexdigest()
        with tempfile.TemporaryDirectory(prefix="process-build-") as scratch:
            tree = checkout(Path(scratch),repository,project,action,head,writable=True)
            started = time.monotonic()
            code,log = run(image,cmd,tree)
            seconds = round(time.monotonic()-started,3)
        evidence = hashlib.sha256(log).hexdigest() if archive is None else archive(log)
        checks.append(dict(command=cmd,exit=code,log=evidence,seconds=seconds))
        if code:
            break
    return dict(project=project,base=base,head=head,image=image,checks=checks,
                passed=len(checks)==len(commands) and all(row["exit"]==0 for row in checks))
