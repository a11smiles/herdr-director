"""Run a project's Claude workers as the account its owner selected in the Herdr Director configuration.

The selection is `repos[].identity` of `<installed Herdr>/director/config.json`, resolved through `identities[]` to
that account's Claude config folder. It is read, never written, at every launch, so a changed selection reaches the
next worker without a restart. The Director terminal's own environment answers only when that file cannot be read."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
try:
    from .seat_yield import fault
except ImportError:
    # This file is also loaded by its path, outside the package: the same words are made here.
    def fault(error):
        import traceback
        from pathlib import Path
        frames = traceback.extract_tb(error.__traceback__)
        place = f"{Path(frames[-1].filename).name}:{frames[-1].lineno} in {frames[-1].name}" if frames else "an unknown place"
        missed = " " + " ".join(str(error).split())[:80] if isinstance(error, LookupError) and str(error) else ""
        return f"{type(error).__name__}{missed} at {place}"


class IdentityUnavailable(ValueError):
    """The selected account cannot be used. The launch stops: no other account stands in for it."""


_bound={}
_said={}
REPEAT=600


def bind(cfg,store=None):
    """Name the project this process launches workers for."""
    _bound.clear()
    if cfg and cfg.get("project"):
        _bound.update(cfg=cfg,store=store)


def say(message,*,clock=time.monotonic,out=None):
    """Print one reason to the broker log, again only after ten minutes."""
    now=clock()
    if message in _said and now-_said[message]<REPEAT:
        return False
    _said[message]=now
    print(message,file=out or sys.stderr,flush=True)
    return True


def selection(cfg):
    """(identity key or None, its config folder or None) as the Herdr Director configuration selects for this project.
    A file that cannot be read is an OSError or ValueError; a selected identity it does not define is unavailable."""
    data=json.loads((Path(cfg["installedHerdr"])/"director/config.json").read_text())
    if not isinstance(data,dict) or not isinstance(data.get("repos"),list):
        raise ValueError("the Herdr Director configuration lists no repositories")
    project=cfg["project"].casefold()
    entry=next((row for row in data["repos"] if isinstance(row,dict) and str(row.get("repo","")).casefold()==project),None)
    key=(entry or {}).get("identity")
    if not key:
        return None,None
    chosen=next((row for row in data.get("identities") or [] if isinstance(row,dict) and row.get("key")==key),None)
    folder=(chosen or {}).get("configDir")
    if not isinstance(key,str) or not isinstance(folder,str) or not folder.strip():
        raise IdentityUnavailable(f"the Herdr Director configuration selects Claude identity {key!r} for {cfg['project']}, "
                                  "and defines no config folder for it")
    return key,os.path.expanduser(folder.strip())


def director_environment(cfg,store,*,run=subprocess.run):
    """(identity key or None, config folder or None) as the project's live Director terminal was started; None when
    that cannot be told."""
    try:
        terminal=((store.read()[1] or {}).get("owner") or {}).get("terminal") if store else None
        if not terminal:
            return None
        reply=run(["hc","get","--json",terminal],capture_output=True,text=True,timeout=5,check=True)
        words=json.loads(reply.stdout).get("argv") or []
    except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError):
        return None
    found={}
    for word in words:
        for part in str(word).split():
            match=re.fullmatch(r"(CLAUDE_CONFIG_DIR|DIRECTOR_IDENTITY)=(\S+)",part)
            if match:
                found[match[1]]=match[2]
    folder=found.get("CLAUDE_CONFIG_DIR")
    return (found.get("DIRECTOR_IDENTITY"),folder) if folder else (None,None)


def signed_in(folder,*,run=subprocess.run,platform=sys.platform):
    """Whether that config folder holds a signed-in Claude account. Nothing secret is read."""
    home=Path(folder)
    if not home.is_absolute() or not home.is_dir():
        return False
    if (home/".credentials.json").is_file():
        return True
    try:
        if isinstance(json.loads((home/".claude.json").read_text()).get("oauthAccount"),dict):
            return True
    except (OSError,ValueError,AttributeError):
        pass
    if platform=="darwin":
        service="Claude Code-credentials-"+hashlib.sha256(str(home).encode()).hexdigest()[:8]
        try:
            return run(["security","find-generic-password","-s",service],capture_output=True,timeout=5).returncode==0
        except (OSError,subprocess.SubprocessError):
            return False
    return False


def resolve(cfg,store=None,*,run=subprocess.run,check=signed_in):
    """(identity key, config folder) the project's Claude workers run as; (None, None) is the default account, and
    None means nothing is known, so the launch keeps the environment it has."""
    try:
        key,folder=selection(cfg)
        source="the Herdr Director configuration"
    except IdentityUnavailable:
        raise
    except (OSError,ValueError,KeyError,TypeError) as error:
        seen=director_environment(cfg,store,run=run)
        if seen is None:
            say(f"Claude identity for {cfg.get('project')} unknown: the Herdr Director configuration cannot be read "
                f"({fault(error)}) and the Director terminal does not show one; workers keep their environment")
            return None
        key,folder=seen
        source="the Director terminal's environment"
    if folder is None:
        return None,None
    if any(mark in folder for mark in "\0\n\r") or not check(folder):
        raise IdentityUnavailable(f"{source} selects Claude identity {key or folder!r} for {cfg['project']}, and "
                                  f"{folder} is not a signed-in Claude config folder; sign in with "
                                  f"CLAUDE_CONFIG_DIR={folder} claude")
    return key,folder


def current(*,run=subprocess.run,check=signed_in):
    """resolve() for the project this process is bound to; None when it is bound to none. An unusable selection is
    said once in the broker log and raised."""
    if not _bound:
        return None
    try:
        return resolve(_bound["cfg"],_bound.get("store"),run=run,check=check)
    except IdentityUnavailable as error:
        say("Claude worker launch refused: "+str(error))
        raise


def supervisor_variables(harness,*,found=current):
    """The variables a hosted Claude supervisor starts with: the selected account's own config folder, as Herdr gives
    the Director, or an empty credential scope for the default account. Other harnesses, and an unknown selection,
    add none."""
    if harness!="claude":
        return []
    chosen=found()
    if chosen is None:
        return []
    key,folder=chosen
    if folder is None:
        return ["CLAUDE_SECURESTORAGE_CONFIG_DIR="]
    return ["CLAUDE_CONFIG_DIR="+folder,"CLAUDE_SECURESTORAGE_CONFIG_DIR="+folder,*(["DIRECTOR_IDENTITY="+key] if key else [])]


def session_variables(harness,*,found=current):
    """The variables a Claude call made by this process itself runs with: the selected account's own config folder."""
    if harness!="claude":
        return {}
    chosen=found()
    if chosen is None or chosen[1] is None:
        return {}
    key,folder=chosen
    return dict(CLAUDE_CONFIG_DIR=folder,**({"DIRECTOR_IDENTITY":key} if key else {}))
