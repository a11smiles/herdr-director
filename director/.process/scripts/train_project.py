"""Select the project checkout for installed and repository-local train commands."""
import os
from pathlib import Path


def project_file(scripts=None):
    override = os.environ.get("PROCESS_PROJECT_ROOT")
    if override is not None:
        root = Path(override)
        if not root.is_absolute():
            raise ValueError("PROCESS_PROJECT_ROOT must name an absolute checkout")
        return str(root / ".process/project.json")
    scripts = Path(scripts) if scripts is not None else Path(__file__).resolve().parent
    adjacent = scripts.parent / "project.json"
    if not (adjacent.parent / "release-manifest.json").is_file() and (adjacent.is_file() or adjacent.parent.name == ".process"):
        return str(adjacent)
    current = Path.cwd()
    for root in (current, *current.parents):
        if (root / ".git").exists():
            return str(root / ".process/project.json")
    return str(adjacent)


def checkout_for(scripts):
    """Keep the repository-local invocation while allowing an installed release to select the project."""
    directory=Path(scripts).resolve()
    if directory.parent.name==".process" and not (directory.parent/"release-manifest.json").is_file():
        return str(directory.parent.parent)
    return str(Path(project_file(directory)).parent.parent)
