"""The project settings of the SQL pair operator (sql_pair.py and its capacity and state modules), read from the
sqlPools section of project.json: the names every pair resource has, the labels it carries, the memory each kind of
container gets, the pinned docker and sqlcmd executables, and the folders the operator trusts. One place, so the three
modules never name a project.

sqlPools keys used (docs/project-contract.md): pools and containerPattern (a pair container's name is the pattern with
<pool> and <kind>), kinds and server.poolLabel / server.sqlcmd where given, leaseDir; and the section sqlPools.pair:
  ownerLabel   the label that carries the run's nonce on every container it creates (required)
  memory       {kind: bytes} of the container's memory limit, one per kind in order (required)
  docker       the absolute path of the pinned docker executable (required)
  poolLabel    the label that carries the pool name (default: sqlPools.server.poolLabel)
  sqlcmd       the absolute path of the SQL client inside the container (default: sqlPools.server.sqlcmd, else
               /opt/mssql-tools18/bin/sqlcmd)
  authority    the private folder of the machine-wide capacity ledger, "<uid>" standing for the user's numeric ID
               (default: <system temporary folder>/sql-vm-capacity-<uid>)
A project that leaves a required key out gets a ValueError naming it, so the operator refuses before it touches docker.
"""
import os
import re
import runpy
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
DEFAULT_SQLCMD = "/opt/mssql-tools18/bin/sqlcmd"


def settings(allocator=None):
    """The operator's settings dict, from this project's project.json (the one sql-lease.py reads)."""
    api = allocator or runpy.run_path(str(HERE / "sql-lease.py"))
    try:
        pools = api["load_pools"]()
    except api["Failure"] as error:
        raise ValueError(str(error)) from None
    pair = pools.get("pair")
    server = pools.get("server") if isinstance(pools.get("server"), dict) else {}
    if not pools or not isinstance(pair, dict):
        raise ValueError("project.json sqlPools.pair is required for the SQL pair operator")
    pattern = pools.get("containerPattern")
    kinds = pair.get("memory")
    if not (isinstance(pattern, str) and "<pool>" in pattern and "<kind>" in pattern):
        raise ValueError("project.json sqlPools.containerPattern must contain <pool> and <kind>")
    if not (isinstance(kinds, dict) and kinds and all(isinstance(kind, str) and NAME.fullmatch(kind)
                                                     and type(size) is int and size > 0 for kind, size in kinds.items())):
        raise ValueError("project.json sqlPools.pair.memory must map each server kind to a memory limit in bytes")
    owner = pair.get("ownerLabel")
    pool_label = pair.get("poolLabel", server.get("poolLabel"))
    docker = pair.get("docker")
    sqlcmd = pair.get("sqlcmd", server.get("sqlcmd", DEFAULT_SQLCMD))
    if not all(isinstance(value, str) and NAME.fullmatch(value) for value in (owner, pool_label)):
        raise ValueError("project.json sqlPools.pair.ownerLabel and a pool label (pair.poolLabel or server.poolLabel) must be names")
    if not (isinstance(docker, str) and docker.startswith("/") and "\0" not in docker):
        raise ValueError("project.json sqlPools.pair.docker must be the absolute path of the pinned docker executable")
    if not (isinstance(sqlcmd, str) and sqlcmd.startswith("/") and "\0" not in sqlcmd):
        raise ValueError("project.json sqlPools.pair.sqlcmd must be an absolute path")
    authority = pair.get("authority")
    if authority is None:
        authority = str(Path(tempfile.gettempdir()).resolve() / ("sql-vm-capacity-%d" % os.getuid()))
    if not (isinstance(authority, str) and authority.startswith("/") and "\0" not in authority):
        raise ValueError("project.json sqlPools.pair.authority must be an absolute path")
    names = pools["pools"]

    def container(pool, kind):
        return pattern.replace("<pool>", pool).replace("<kind>", kind)

    return {"pools": list(names), "kinds": list(kinds), "memory": dict(kinds), "container": container,
            "pool_label": pool_label, "owner_label": owner, "docker": docker, "sqlcmd": sqlcmd,
            "authority": Path(authority.replace("<uid>", str(os.getuid()))),
            "lease_directory": Path(api["project_lease_dir"](pools))}
