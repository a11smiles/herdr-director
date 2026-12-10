"""Use the mounted Director mailbox through its packaged client."""
import json
from pathlib import Path
import subprocess

from .dispatch import Refused


def request(*args):
    client=Path(__file__).resolve().parents[1]/"bin/process-director"
    result=subprocess.run([client,*map(str,args)],capture_output=True,text=True,timeout=1805)
    if result.returncode:
        raise Refused(result.stderr.strip() or result.stdout.strip() or "Director refused the request")
    return json.loads(result.stdout)
