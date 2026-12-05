"""Translate task-session commands to the owning Director's bounded mailbox operations."""
import argparse
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time


KIT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(KIT))
from runtime.director_client import request
LIMIT=131071


class Refused(ValueError):
    pass


def document(path):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Refused("expected a regular input file")
        raw=stream.read(LIMIT+1)
    if len(raw)>LIMIT or b"\0" in raw:
        raise Refused("invalid input document")
    return raw.decode()


def parser():
    commands=argparse.ArgumentParser(prog="herdr-adapter",allow_abbrev=False)
    steps=commands.add_subparsers(dest="operation",required=True)
    def command(name,required):
        child=steps.add_parser(name,allow_abbrev=False)
        for flag in required:
            child.add_argument("--"+flag,required=True)
        return child
    command("start",("repo","name","session","agent","prompt-file"))
    command("alive",("pane",))
    wait=command("wait",("pane","as"))
    wait.add_argument("--status-file",type=Path)
    command("close",("pane","panel"))
    command("tab",("pane","role","prompt-file"))
    command("close-tab",("pane","panel"))
    command("schedule",("session","name","cron","agent","prompt-file"))
    return commands


def execute(args,broker=request,sleep=time.sleep):
    op=args.operation
    if op=="schedule":
        raise Refused("use the registered project's automation schedule")
    if op in {"start","tab"} and not document(args.prompt_file).strip():
        raise Refused("empty task brief")
    if op=="start":
        match=re.fullmatch(r"issue-([1-9][0-9]*)-[a-z0-9]+(?:-[a-z0-9]+)*",args.name)
        if not match:
            raise Refused("invalid issue branch name")
        slug=json.loads(document(Path(args.repo)/".process/project.json"))["repository"]["slug"]
        current=broker("resume")["brief"]
        if current["project"]!=slug or args.session not in {slug,current["owner"]["terminal"]}:
            raise Refused("session belongs to a different project or Director")
        action=broker("dispatch",int(match[1]))
        return {"paneId":action["id"],"panelId":action.get("terminal"),"delivery":action["status"]}
    if not re.fullmatch("[0-9a-f]{64}",args.pane):
        raise Refused("an owned Herdr action receipt is required")
    session=broker("session",args.pane)
    if op=="alive":
        return {"paneId":args.pane,"alive":session["herdr"]=="live"}
    if op=="wait":
        if args.status_file and args.status_file.exists():
            document(args.status_file)
        while session["herdr"]=="live" or session["delivery"]=="reserved" and session["herdr"]=="absent":
            sleep(2)
            session=broker("session",args.pane)
        status=document(args.status_file) if args.status_file and args.status_file.exists() else None
        return {"event":session,"status":status}
    if op=="tab":
        action=broker("dispatch-role",session["issue"],args.role)
        return {"paneId":action["id"],"tabId":action.get("terminal"),"panelId":action.get("terminal"),
                "delivery":action["status"]}
    if not re.fullmatch(r"(?:[A-Za-z0-9_.-]+/)?t[0-9a-z]+",args.panel):
        raise Refused("invalid Herdr terminal address")
    if session["terminal"] and session["terminal"]!=args.panel:
        raise Refused("terminal does not belong to this receipt")
    archive=broker("archive-session",args.pane)
    if archive["terminal"]!=args.panel:
        raise Refused("archive receipt belongs to a different terminal")
    return {"paneId":args.pane,"panelId":args.panel,"closed":"tab" if op=="close-tab" else "archived"}


if __name__=="__main__":
    if sys.argv[1:2] == ["--check-selector"]:
        del sys.argv[1]
        settings = os.environ.get("DIRECTOR_SETTINGS")
        if settings:
            try:
                selected = json.loads(document(settings))
                if not isinstance(selected, dict) or selected.get("adapter", "herdr") != "herdr":
                    raise Refused("adapter must be herdr")
            except FileNotFoundError:
                pass  # An absent settings file uses the installed Herdr adapter.
            except (OSError, ValueError) as error:
                print("director-adapter: " + str(error), file=sys.stderr)
                sys.exit(2)
    try:
        print(json.dumps(execute(parser().parse_args())))
    except (ValueError,KeyError,OSError,subprocess.SubprocessError) as error:
        print("herdr-adapter: "+str(error),file=sys.stderr)
        sys.exit(3)
