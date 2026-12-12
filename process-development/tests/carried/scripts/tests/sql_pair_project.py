"""A synthetic project for the SQL pair operator's retained suites: install() writes its project.json to a private temporary
folder and points PROCESS_PROJECT_ROOT at it, so the operator's modules, which read the project at load, name nothing real."""
import atexit
import json
import os
import shutil
import subprocess
import tempfile

POOLS = ["pool-1", "pool-2", "pool-3", "pool-4", "pool-5"]
SQL_POOLS = {
    "variable": "DEMO_SQL_POOL", "namePattern": "^[a-z0-9][a-z0-9-]{0,31}$", "containerPattern": "demo-<pool>-sql-<kind>",
    "kinds": ["worker", "repository"], "pools": POOLS,
    "pair": {"ownerLabel": "demo.sql-owner", "poolLabel": "demo.sql-pool",
             "memory": {"worker": 8589934592, "repository": 6442450944},
             "docker": "/Applications/Docker.app/Contents/Resources/bin/docker"}}


def install(pair=None):
    """The synthetic project's folder, made once per process; `pair` replaces sqlPools.pair when given."""
    root = os.path.realpath(tempfile.mkdtemp(prefix="sql-pair-project-"))
    atexit.register(shutil.rmtree, root, True)
    os.mkdir(os.path.join(root, ".process"))
    pools = dict(SQL_POOLS, **({"pair": pair} if pair is not None else {}))
    pools["leaseDir"] = os.path.join(root, "leases")
    with open(os.path.join(root, ".process", "project.json"), "w") as handle:
        json.dump({"repository": {"slug": "example/demo"}, "sqlPools": pools}, handle)
    subprocess.run(["git", "init", "-q", root], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    os.environ["PROCESS_PROJECT_ROOT"] = root
    return root
