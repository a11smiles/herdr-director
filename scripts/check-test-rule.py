#!/usr/bin/env python3
"""Enforce the testing rule: at most three direct unit tests per function of the shipped runtime.

A function is counted when its name is defined exactly once under `.process/` (any def, any class). A test is a
`test*` method that calls that name, as `name(...)` or `obj.name(...)`, as the subject of an assertion (see called_names). Calls made through helpers are
not attributed (conservative), names that collide with builtin or common standard-library names, or with any helper/fake defined in the test folders, are ignored, and a test using
`subTest` still counts once. Scanned tests: process-development/tests/unit and tests/ (`*.py`).

Exceptions live in scripts/test-rule-allowlist.txt, one `name<TAB>limit<TAB>reason` per line (blank lines and `#`
comments ignored); the reason is mandatory. Usage: check-test-rule.py [<repository folder>] [--list]"""
import ast, base64, contextlib, datetime, fcntl, functools, hashlib, io, itertools, json, os, pathlib, re, select
import shutil, signal, socket, stat, subprocess, sys, tempfile, threading, time, unittest, unittest.mock, uuid

sys.dont_write_bytecode = True

LIMIT = 3
SOURCES = (".process",)
COLLISION_SOURCES = ("director/bin", "mods")  # other shipped Python: widens the collision check only
TEST_ROOTS = ("process-development/tests/unit", "tests")
ALLOWLIST = "scripts/test-rule-allowlist.txt"
IGNORED = set()
for _t in (str, bytes, list, dict, set, frozenset, tuple, int, float, object, type, bytearray, pathlib.Path,
           subprocess.Popen, threading.Thread, datetime.datetime, unittest.TestCase, unittest.mock.Mock):
    IGNORED.update(dir(_t))
for _m in (os, sys, shutil, subprocess, json, time, threading, fcntl, signal, tempfile, socket, re, io, hashlib,
           select, itertools, functools, contextlib, base64, uuid, stat, unittest, unittest.mock, ast):
    IGNORED.update(n for n in dir(_m) if not n.startswith("_"))
IGNORED.update({"open", "read", "write", "close", "get", "run", "main", "start", "stop", "join", "send", "wait", "kill"})


def is_python(path, name, accept_scripts):
    if name.endswith(".py") or name.endswith(".py.fixture"):
        return True
    if accept_scripts and "." not in name and not os.path.islink(path):
        try:
            with open(path, "rb") as h:
                first = h.readline(200)
        except OSError:
            return False
        return first.startswith(b"#!") and b"python" in first
    return False


def python_files(root, accept_scripts):
    for base, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in {"__pycache__", ".git", "node_modules"})
        for name in sorted(files):
            path = os.path.join(base, name)
            if is_python(path, name, accept_scripts):
                yield path


def parse(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as h:
            return ast.parse(h.read(), path)
    except (SyntaxError, ValueError):
        return None


def definitions(repository):
    """Return (name -> number of definitions in all shipped Python, names defined under SOURCES)."""
    counts, owned = {}, set()
    for source in SOURCES + COLLISION_SOURCES:
        for path in python_files(os.path.join(repository, source), True):
            tree = parse(path)
            for node in ast.walk(tree) if tree else ():
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    counts[node.name] = counts.get(node.name, 0) + 1
                    if source in SOURCES:
                        owned.add(node.name)
    return counts, owned


def call_name(call):
    f = call.func
    return f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None


def is_assertion(node):
    """An `assert` statement, a `self.assert*`/`pytest.raises`-style call, or a `with` over one."""
    if isinstance(node, ast.Assert):
        return True
    if isinstance(node, ast.Call):
        name = call_name(node) or ""
        return name.startswith("assert") or name in {"raises", "fail"}
    return False


def own_nodes(function):
    """Every node of this test's own body (nested defs, lambdas and classes are separate scopes)."""
    out, stack = [], list(function.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            continue
        out.append(node)
        stack.extend(ast.iter_child_nodes(node))
    return out


def read_as_result(roots):
    """Names an assertion reads as a value (also through subscripts, attributes, receivers), not as a call's input."""
    names, stack = set(), list(roots)
    while stack:
        node = stack.pop()
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Call):
            stack.append(node.func)
        else:
            stack.extend(ast.iter_child_nodes(node))
    return names


def stored(target):
    return {n.id for n in ast.walk(target) if isinstance(n, ast.Name)}


def called_names(function):
    """Names this test calls as the subject of an assertion.

    A call is the subject when it sits inside an assertion (or inside a `with self.assertRaises(...)` body), or when
    its result is assigned to a name that an assertion reads directly (no further propagation, which would count setup). A call that only prepares state (a
    bare statement, or a result never asserted) does not count: that is setup, not a test of the function."""
    nodes = own_nodes(function)
    subjects, extra = [], set()
    for n in nodes:
        if isinstance(n, ast.Assert):
            subjects.append(n.test)
        elif isinstance(n, ast.Call) and is_assertion(n) and n.args:
            name = call_name(n)
            subjects.append(n.args[0])
            if name.endswith(("In", "Contains")) and len(n.args) > 1:
                subjects.append(n.args[1])
            if name.startswith("assertRaises") and len(n.args) > 1 and isinstance(n.args[1], (ast.Name, ast.Attribute)):
                extra.add(n.args[1].id if isinstance(n.args[1], ast.Name) else n.args[1].attr)
        elif isinstance(n, (ast.With, ast.AsyncWith)) and any(is_assertion(i.context_expr) for i in n.items):
            subjects.extend(n.body)
    inside = {id(x) for r in subjects for x in ast.walk(r)}
    asserted_reads = read_as_result(subjects)
    bound = {}
    for n in nodes:
        if isinstance(n, (ast.Assign, ast.AnnAssign, ast.AugAssign)) and n.value is not None:
            targets = n.targets if isinstance(n, ast.Assign) else [n.target]
            bound[id(n)] = (set().union(*map(stored, targets)), n.value)
        elif isinstance(n, (ast.For, ast.AsyncFor)):
            bound[id(n)] = (stored(n.target), n.iter)
        elif isinstance(n, ast.withitem) and n.optional_vars is not None:
            bound[id(n)] = (stored(n.optional_vars), n.context_expr)
    for n in nodes:
        if isinstance(n, (ast.With, ast.AsyncWith)):
            for item in n.items:
                if item.optional_vars is not None:
                    bound[id(item)] = (stored(item.optional_vars), item.context_expr)
    tainted_by = {}
    for names, value in bound.values():
        for call in (c for c in ast.walk(value) if isinstance(c, ast.Call)):
            tainted_by.setdefault(id(call), set()).update(names)
    # A call passed as an argument of another (non-assertion) call is an input, not the subject.
    argument = set()
    for n in nodes:
        if isinstance(n, ast.Call) and not is_assertion(n):
            for a in list(n.args) + [k.value for k in n.keywords]:
                argument.update(id(c) for c in ast.walk(a) if isinstance(c, ast.Call))
    result = set()
    for n in nodes:
        if isinstance(n, ast.Call) and call_name(n) and id(n) not in argument:
            if id(n) in inside or tainted_by.get(id(n), set()) & asserted_reads:
                result.add(call_name(n))
    if not subjects and not any(is_assertion(n) for n in nodes) and function.body:
        # A test with no assertion at all is a "must not raise" test of the call it ends with.
        last = function.body[-1]
        if isinstance(last, ast.Expr) and isinstance(last.value, ast.Call) and call_name(last.value):
            result.add(call_name(last.value))
    return result | extra


def tests_in(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name.startswith("test"):
                    yield node.name, item


def helper_names(repository):
    """Every function name defined in the test folders; those are helpers or fakes, so calls to them are not attributed."""
    names = set()
    for root in TEST_ROOTS:
        for path in python_files(os.path.join(repository, root), False):
            tree = parse(path)
            for node in ast.walk(tree) if tree else ():
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("test"):
                    names.add(node.name)
    return names


def count_tests(repository, unique):
    """Map name -> sorted list of 'file::Class.test' that call it directly."""
    found = {}
    for root in TEST_ROOTS:
        for path in python_files(os.path.join(repository, root), False):
            tree = parse(path)
            for cls, fn in tests_in(tree) if tree else ():
                for name in called_names(fn) & unique:
                    found.setdefault(name, []).append("%s::%s.%s" % (os.path.relpath(path, repository), cls, fn.name))
    return {k: sorted(set(v)) for k, v in found.items()}


def read_allowlist(repository):
    allowed, problems = {}, []
    path = os.path.join(repository, ALLOWLIST)
    if not os.path.exists(path):
        return allowed, problems
    with open(path, encoding="utf-8") as h:
        for number, line in enumerate(h, 1):
            line = line.rstrip("\n")
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) != 3 or not parts[0].strip() or not parts[1].strip().isdigit() or not parts[2].strip():
                problems.append("%s:%d: expected `name<TAB>limit<TAB>reason` with a non-empty reason" % (ALLOWLIST, number))
                continue
            allowed[parts[0].strip()] = int(parts[1])
    return allowed, problems


def violations(repository):
    """Return (over-limit name -> tests, allow-list problems, every name -> tests)."""
    counts, owned = definitions(repository)
    unique = {n for n, c in counts.items() if c == 1 and n in owned and n not in IGNORED and not (n.startswith("__") and n.endswith("__"))}
    allowed, problems = read_allowlist(repository)
    found = count_tests(repository, unique - helper_names(repository))
    bad = {n: t for n, t in found.items() if len(t) > allowed.get(n, LIMIT)}
    stale = [n for n, limit in allowed.items() if len(found.get(n, ())) <= LIMIT]
    return bad, problems + ["%s: `%s` no longer needs an exception" % (ALLOWLIST, n) for n in sorted(stale)], found


def main(argv):
    args = [a for a in argv if not a.startswith("--")]
    repository = args[0] if args else os.getcwd()
    bad, problems, found = violations(repository)
    allowed = read_allowlist(repository)[0]
    if "--list" in argv:
        for n, t in sorted(found.items(), key=lambda kv: (-len(kv[1]), kv[0])):
            print(len(t), n)
    for n, t in sorted(bad.items()):
        print("%s has %d direct tests (limit %d):" % (n, len(t), allowed.get(n, LIMIT)), *t, sep="\n  ")
    for p in problems:
        print(p)
    if bad or problems:
        print("%d function(s) over the limit." % len(bad))
        return 1
    print("Every function has at most %d direct tests." % LIMIT)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
