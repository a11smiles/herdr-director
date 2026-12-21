"""What a test sees when the kit starts one of its own scripts.

The kit names the interpreter of every `#!` script it starts (`launch_argv.argv_for`), so a recorded command reads
`[python, "-B", script, *args]` and not `[script, *args]`. `past_interpreter` drops that prefix, so a test compares the
program and its arguments whether or not the program is a `#!` file. Every test that reads a launched argv uses it."""
import os

INTERPRETERS = ("sh", "bash", "node")


def is_interpreter(word):
    name = os.path.basename(str(word))
    return name in INTERPRETERS or name.startswith("python")


def past_interpreter(argv):
    """The command without the interpreter (and its `-B` / `-I` flags) the kit put in front of a script."""
    argv = list(argv)
    if len(argv) > 1 and is_interpreter(argv[0]):
        argv = argv[1:]
        while argv and str(argv[0]).startswith("-") and len(str(argv[0])) == 2:
            argv = argv[1:]
    return argv
