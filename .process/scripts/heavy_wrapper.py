"""Resolve the trusted machine heavy-run wrapper while retaining project-specific overrides."""
from pathlib import Path
import runpy


def project_with_wrapper(project):
    scripts = Path(__file__).resolve().parent
    if (scripts.parent / "config.json").is_file():
        project = runpy.run_path(str(scripts / "train_project.py"))["effective_project"](project)
    runs = project.get("heavyRuns")
    if not isinstance(runs, dict) or runs.get("wrapper") != "@process":
        return project
    return {**project, "heavyRuns": {**runs, "wrapper": str(scripts / "heavy-lane.sh")}}
