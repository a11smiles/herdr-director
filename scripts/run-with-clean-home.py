#!/usr/bin/env python3
"""Run a command under a throwaway HOME and XDG folders, then fail if it wrote into the real home
or left any file in the throwaway one.
Usage: run-with-clean-home.py [--real-home DIR]... [--depth N] -- <command> [args...]"""
import argparse, os, pwd, shutil, subprocess, sys, tempfile

sys.dont_write_bytecode = True

SKIP = {"Library", ".Trash", ".git", "node_modules", ".cache", ".npm", ".docker", "Applications", "actions-runner"}
XDG = {"XDG_CONFIG_HOME": ".config", "XDG_CACHE_HOME": ".cache", "XDG_DATA_HOME": ".local/share",
       "XDG_STATE_HOME": ".local/state"}


def snapshot(home, depth):
    """Map each entry under home (to the given depth, skipping bulky app folders) to its size and mtime."""
    seen = {}

    def walk(folder, level):
        try:
            entries = list(os.scandir(folder))
        except OSError:
            return
        for entry in entries:
            if level == 0 and entry.name in SKIP:
                continue
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if entry.is_dir(follow_symlinks=False):
                seen[os.path.relpath(entry.path, home)] = None  # a folder's own timestamp is unrelated activity
                if level + 1 < depth:
                    walk(entry.path, level + 1)
            else:
                seen[os.path.relpath(entry.path, home)] = (info.st_size, info.st_mtime_ns)

    walk(home, 0)
    return seen


def changes(before, after):
    """Entries added, removed or modified between two snapshots."""
    return sorted(k for k in set(before) | set(after) if k not in before or k not in after or before[k] != after[k])


def leftovers(home):
    """Every file or symlink under the throwaway home. The pre-created empty folders are not leftovers."""
    found = []
    for root, dirs, names in os.walk(home):
        found += [os.path.relpath(os.path.join(root, n), home) for n in names]
        found += [os.path.relpath(os.path.join(root, d), home) for d in dirs if os.path.islink(os.path.join(root, d))]
    return sorted(found)


def start(real_homes=(), depth=5):
    """Create the throwaway home and snapshot the real ones. Returns a state dict with the child's environment."""
    candidates = list(real_homes) or [os.environ.get("HOME", ""), pwd.getpwuid(os.getuid()).pw_dir]
    real = {os.path.realpath(h) for h in candidates if h and os.path.isdir(h)}
    throwaway = tempfile.mkdtemp(prefix="clean-home-")
    home = os.path.join(throwaway, "home")
    env = dict(os.environ, HOME=home)
    for variable, rel in XDG.items():
        env[variable] = os.path.join(home, rel)
        os.makedirs(env[variable], mode=0o700)
    return {"throwaway": throwaway, "home": home, "env": env, "depth": depth,
            "before": {h: snapshot(h, depth) for h in real}}


def finish(state):
    """Compare the homes after the run, remove the throwaway one and return the problems found."""
    try:
        problems = []
        for h, snap in state["before"].items():
            changed = changes(snap, snapshot(h, state["depth"]))
            if changed:
                problems.append(f"the command changed the real home {h}: {changed[:10]}")
        left = leftovers(state["home"])
        if left:
            problems.append(f"the command left files in the throwaway home: {left[:10]}")
        return problems
    finally:
        shutil.rmtree(state["throwaway"], ignore_errors=True)


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--real-home", action="append", default=[],
                        help="a home folder to protect; default is $HOME and the account's home")
    parser.add_argument("--depth", type=int, default=5)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("a command is required after --")
    state = start(args.real_home, args.depth)
    status = subprocess.run(command, env=state["env"]).returncode
    problems = finish(state)
    for problem in problems:
        print("home guard: " + problem, file=sys.stderr)
    return status or (1 if problems else 0)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
