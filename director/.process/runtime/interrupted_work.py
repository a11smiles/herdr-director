"""Keep scoped, unfinished worker files as private evidence across worker and machine changes."""
import hashlib
import io
import json
import os
from pathlib import Path,PurePosixPath
import re
import stat
import tarfile
import tempfile

from .dispatch import Refused
from .plans import extract_scope,read_plan


def include_file(archive,checkout,name):
    parts=PurePosixPath(name).parts
    directory=os.open(checkout,os.O_RDONLY|os.O_NOFOLLOW|os.O_DIRECTORY)
    try:
        for component in parts[:-1]:
            child=os.open(component,os.O_RDONLY|os.O_NOFOLLOW|os.O_DIRECTORY,dir_fd=directory)
            os.close(directory)
            directory=child
        entry=os.stat(parts[-1],dir_fd=directory,follow_symlinks=False)
        if stat.S_ISLNK(entry.st_mode):
            return dict(link=os.readlink(parts[-1],dir_fd=directory))
        if not stat.S_ISREG(entry.st_mode):
            raise Refused("interrupted scope contains a non-file entry")
        fd=os.open(parts[-1],os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=directory)
        with os.fdopen(fd,"rb") as source:
            measured=os.fstat(fd)
            if (measured.st_dev,measured.st_ino)!=(entry.st_dev,entry.st_ino):
                raise Refused("interrupted file changed during capture")
            member=tarfile.TarInfo("files/"+name)
            member.mode=0o755 if measured.st_mode&0o111 else 0o644
            member.size=measured.st_size
            archive.addfile(member,source)
            if os.fstat(fd).st_mtime_ns!=measured.st_mtime_ns:
                raise Refused("interrupted file changed during capture")
            return dict(file=member.name)
    except FileNotFoundError:
        return dict(absent=True)
    finally:
        os.close(directory)


def capture(cfg,area,action,task):
    storage=Path(cfg["witness"]).with_suffix(".interrupted-work")
    storage.mkdir(mode=0o700,parents=True,exist_ok=True)
    plan=read_plan(Path(cfg["witness"]).with_suffix(".plans"),action["plan"])
    paths=extract_scope(plan.decode(),task["criteria"])
    base=(area/"grant/base").read_text().strip()
    with tempfile.NamedTemporaryFile(dir=storage) as draft:
        with tarfile.open(fileobj=draft,mode="w") as archive:
            files={name:include_file(archive,area/"checkout",name) for name in paths}
            manifest=dict(source=action["id"],plan=action["plan"],base=base,files=files)
            data=json.dumps(manifest,sort_keys=True).encode()
            member=tarfile.TarInfo("manifest.json")
            member.size=len(data)
            archive.addfile(member,io.BytesIO(data))
        draft.flush()
        os.fsync(draft.fileno())
        draft.seek(0)
        digest=hashlib.sha256()
        for chunk in iter(lambda:draft.read(1024*1024),b""):
            digest.update(chunk)
        identity=digest.hexdigest()
        try:
            os.link(draft.name,storage/identity)
        except FileExistsError:
            pass
    return identity


def verify(cfg,source,plan,base,target=None):
    expected=source["digest"]
    if not isinstance(expected,str) or not re.fullmatch("[a-f0-9]{64}",expected):
        raise Refused("invalid interrupted work digest")
    path=Path(cfg["witness"]).with_suffix(".interrupted-work")/expected
    with path.open("rb") as stream:
        digest=hashlib.sha256()
        for chunk in iter(lambda:stream.read(1024*1024),b""):
            digest.update(chunk)
            if target is not None:
                target.write(chunk)
        if digest.hexdigest()!=expected:
            raise Refused("interrupted work differs from its journal receipt")
        snapshot=stream if target is None else target
        snapshot.seek(0)
        with tarfile.open(fileobj=snapshot,mode="r:") as archive:
            manifest=json.load(archive.extractfile("manifest.json"))
        if (manifest["source"]!=source["receipt"] or manifest["plan"]!=plan or manifest["base"]!=base):
            raise Refused("interrupted work belongs to another receipt, approved plan or source revision")


def deliver(cfg,grant,action,base):
    with tempfile.NamedTemporaryFile(dir=grant) as target:
        verify(cfg,action["interruptedWork"],action["plan"],base,target)
        os.fchmod(target.fileno(),0o444)
        os.link(target.name,grant/"interrupted-work.tar")
