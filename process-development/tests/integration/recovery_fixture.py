"""Native tracker, branch and worker readbacks for isolated Director transport tests."""
from contextlib import ExitStack,contextmanager
from pathlib import Path
import subprocess
import tempfile
from unittest.mock import patch


@contextmanager
def recovery_sources(project,terminal):
    with tempfile.TemporaryDirectory() as tmp,ExitStack() as stack:
        root=Path(tmp)
        git=["git","-C",tmp]
        subprocess.run([*git,"init","-qb","main"],check=True)
        subprocess.run([*git,"-c","user.name=Fixture","-c","user.email=test@localhost","commit","--allow-empty","-qm","base"],check=True)
        subprocess.run([*git,"remote","add","origin",tmp],check=True)
        binding=dict(slug=project,root=root,branch="main")
        def lookup(key,*_):
            address=terminal(key)
            return dict(address=address,state="live") if address else None
        stack.enter_context(patch("kit.runtime.resume_sources.project_binding",return_value=binding))
        stack.enter_context(patch("kit.runtime.resume_sources.task_status",return_value="In Progress"))
        stack.enter_context(patch("kit.runtime.resume_sources.linked_pull_inventory",return_value=dict(state="OPEN",pulls=[])))
        stack.enter_context(patch("kit.runtime.resume_sources.launch_info",side_effect=lookup))
        yield
