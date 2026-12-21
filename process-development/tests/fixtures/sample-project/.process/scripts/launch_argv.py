"""Start a kit script by naming its interpreter.

On macOS the kernel leaks 1 KiB (zone data.kalloc.1024) every time a `#!` file is exec'd by a process that has a
`#!`-started process in its own history, and the taint is inherited through binaries and a re-exec. A process that is
itself started with an explicit interpreter (`python3 -B path`, `/bin/sh path`, `node path`) has no such history, so
nothing of ours may exec a `#!` file: every launch of a kit script is `argv_for(path, ...)`, never the bare path.
The same function is copied, byte for byte in its body, into director/bin scripts that run without the kit
(tests/unit/no_shebang_launch.test.py keeps the copies equal)."""
import functools, os, shutil, sys


@functools.lru_cache(maxsize=512)
def _interpreter(path, stamp):
    try:
        with open(path, "rb") as handle:
            first = handle.readline(256)
    except OSError:
        return None
    if not first.startswith(b"#!"):
        return None
    words = first[2:].decode("utf-8", "replace").split()
    if not words:
        return None
    program, rest = words[0], words[1:]
    if os.path.basename(program) == "env":
        rest = [word for word in rest if not word.startswith("-")]
        if not rest:
            return None
        program, rest = rest[0], rest[1:]
        if "/" not in program:
            program = shutil.which(program) or program
    name = os.path.basename(program)
    if name.startswith("python"):
        return (sys.executable or program, "-B", *rest)
    return (program, *rest)


def argv_for(path, *args):
    """`[interpreter..., path, *args]` for a `#!` file, `[path, *args]` for anything else (a binary, a missing file)."""
    name = os.fspath(path)
    if os.sep not in name:
        return [path, *args]  # a bare name is looked up on PATH: a real program, or the gateway's shim
    try:
        stamp = os.stat(name).st_mtime_ns
    except OSError:
        return [path, *args]
    return [*(_interpreter(name, stamp) or ()), path, *args]
