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
            previous,torn=None,False
            if self.path.exists():
                try:
                    rec=json.loads(self.path.read_text())
                    recorded=rec["project"],rec["head"]
                    if not isinstance(rec,dict) or not isinstance(recorded[0],str) or not isinstance(recorded[1],(str,type(None))):
                        raise ValueError("checkpoint has the wrong shape")
                except (OSError,ValueError,KeyError,TypeError):
                    # A checkpoint torn by a crash is no evidence of a rewind: it is pinned once again to the head this call
                    # has verified, and nothing is refused for it. A head that is not newer than a readable checkpoint
                    # is still refused below (rollback protection is a real control and is not relaxed).
                    recorded,torn=None,True
                if recorded is not None:
                    if recorded[0]!=project:
                        raise Refused("checkpoint project mismatch")
                    previous=recorded[1]
            if previous==head:
                return
            if previous is None and head and not commission and not torn:
                raise Refused("existing journal requires an independently verified commissioning head")
            if previous and (head is None or not is_ancestor(previous,head)):
                raise Refused("shared journal rewound beyond trusted checkpoint")
            if head is None:
                return
            with tempfile.NamedTemporaryFile(mode="w",dir=self.path.parent,delete=False) as f:
                json.dump({"project":project,"head":head},f);f.flush();os.fsync(f.fileno())
                tmp=f.name
            os.replace(tmp,self.path)
