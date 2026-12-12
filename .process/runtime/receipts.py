"""Pin authenticated snapshots observed by this broker and refuse rewind or divergent continuation."""
import json
import os
from pathlib import Path
import tempfile
import fcntl
from .dispatch import Refused


class ObservedHead:
    def __init__(self,path):
        self.path=Path(path)

    def observe(self,project,head,is_ancestor,*,commission=False):
        self.path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        with self.path.with_suffix(".lock").open("a+b") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            previous=None
            if self.path.exists():
                rec=json.loads(self.path.read_text())
                if rec["project"]!=project:
                    raise Refused("checkpoint project mismatch")
                previous=rec["head"]
            if previous==head:
                return
            if previous is None and head and not commission:
                raise Refused("existing journal requires an independently verified commissioning head")
            if previous and (head is None or not is_ancestor(previous,head)):
                raise Refused("shared journal rewound beyond trusted checkpoint")
            if head is None:
                return
            with tempfile.NamedTemporaryFile(mode="w",dir=self.path.parent,delete=False) as f:
                json.dump({"project":project,"head":head},f);f.flush();os.fsync(f.fileno())
                tmp=f.name
            os.replace(tmp,self.path)
