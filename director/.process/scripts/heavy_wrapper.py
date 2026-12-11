"""Resolve the trusted machine heavy-run wrapper while retaining project-specific overrides."""
from pathlib import Path
import runpy


def project_with_wrapper(project, *, resolve_matrix=False):
    scripts = Path(__file__).resolve().parent
    if (scripts.parent / "config.json").is_file():
        adapter = runpy.run_path(str(scripts / "train_project.py"))
        project = adapter["effective_project"](project)
        if resolve_matrix and isinstance(project.get("matrix"), list):
            rows = []
            for row in project["matrix"]:
                if isinstance(row, dict) and isinstance(row.get("command"), list):
                    argv = [adapter["shared_argument"](word) if isinstance(word, str) else word for word in row["command"]]
                    row = {**row, "command": argv}
                rows.append(row)
            project = {**project, "matrix": rows}
    runs = project.get("heavyRuns")
    if not isinstance(runs, dict) or runs.get("wrapper") != "@process":
        return project
    # The shipped wrapper is the one heavy-*.sh next to this resolver; kit text does not name project terms.
    wrapper, = sorted(Path(scripts).glob("heavy-*.sh"))
    return {**project, "heavyRuns": {**runs, "wrapper": str(wrapper)}}
