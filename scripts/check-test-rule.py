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
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            continue  # `folder / "name"` locates a file inside the result; the test observes the file, not the function
        else:
            stack.extend(ast.iter_child_nodes(node))
    return names


def stored(target):
    return {n.id for n in ast.walk(target) if isinstance(n, ast.Name)}


def called_names(function, resolve=lambda name: {name}):
    """Names this test calls as the subject of an assertion.

    A call is the subject when it sits inside an assertion (or inside a `with self.assertRaises(...)` body), or when
    its result is assigned to a name that an assertion reads directly. A result that is also passed on as an input
    (an argument of, or the receiver of, another call outside the assertions) is a fixture, not a subject, and a call
    that only prepares state (a bare statement, or a result never asserted) does not count. Names are resolved through
    import aliases and test helpers by `resolve`, so renaming or wrapping a call does not hide it."""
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
    inputs = set()
    for n in nodes:
        if isinstance(n, ast.Call) and id(n) not in inside and not is_assertion(n):
            for a in list(n.args) + [k.value for k in n.keywords]:
                inputs.update(m.id for m in ast.walk(a) if isinstance(m, ast.Name))
            if isinstance(n.func, ast.Attribute):
                inputs.update(m.id for m in ast.walk(n.func.value) if isinstance(m, ast.Name))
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
            bound_names = tainted_by.get(id(n), set())
            if id(n) in inside or (bound_names & asserted_reads and not bound_names & inputs):
                result |= resolve(call_name(n))
    if not subjects and not any(is_assertion(n) for n in nodes) and function.body:
        # A test with no assertion at all is a "must not raise" test of the call it ends with.
        last = function.body[-1]
        if isinstance(last, ast.Expr) and isinstance(last.value, ast.Call) and call_name(last.value):
            result |= resolve(call_name(last.value))
    return result | set().union(*map(resolve, extra)) if extra else result


def tests_in(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name.startswith("test"):
                    yield node.name, item


def aliases_in(tree):
    """Local name -> original name for `import X as Y` (anywhere in the file) and module-level `Y = X`."""
    out = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for a in node.names:
                if a.asname:
                    out[a.asname] = a.name.split(".")[-1]
        elif node in tree.body and isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            v = node.value
            if isinstance(v, ast.Name):
                out[node.targets[0].id] = v.id
            elif isinstance(v, ast.Attribute):
                out[node.targets[0].id] = v.attr
    return out


def direct_calls(function, aliases):
    return {aliases.get(call_name(n), call_name(n)) for n in ast.walk(function) if isinstance(n, ast.Call) and call_name(n)}


def test_context(repository):
    """Parse every test file once; return (trees, helper definitions: name -> [(function node, file aliases)])."""
    trees, helpers = {}, {}
    for root in TEST_ROOTS:
        for path in python_files(os.path.join(repository, root), False):
            tree = parse(path)
            if not tree:
                continue
            aliases = aliases_in(tree)
            trees[path] = (tree, aliases)
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("test"):
                    helpers.setdefault(node.name, []).append((node, aliases))
    return trees, helpers


def thin_wrappers(helpers, unique):
    """Helpers that only rename a shipped function: a single `return f(a, b)` whose arguments are the helper's own
    parameters, passed through unchanged. Renaming a call this way must not hide it, so a call to the helper counts as
    a call to that function. Helpers that bind fixtures or constants into the call are real test helpers and are not
    resolved."""
    out = {}
    for name, definitions in helpers.items():
        targets = set()
        for node, aliases in definitions:
            body = [b for b in node.body if not (isinstance(b, ast.Expr) and isinstance(b.value, ast.Constant))]
            params = {a.arg for a in node.args.args + node.args.kwonlyargs}
            if node.args.vararg:
                params.add(node.args.vararg.arg)
            if node.args.kwarg:
                params.add(node.args.kwarg.arg)
            call = body[0].value if len(body) == 1 and isinstance(body[0], (ast.Return, ast.Expr)) else None
            passthrough = isinstance(call, ast.Call) and call_name(call) is not None and all(
                (isinstance(x, ast.Name) and x.id in params) or (isinstance(x, ast.Starred) and isinstance(x.value, ast.Name))
                for x in list(call.args) + [k.value for k in call.keywords])
            if passthrough and aliases.get(call_name(call), call_name(call)) in unique:
                targets.add(aliases.get(call_name(call), call_name(call)))
            else:
                targets = None
                break
        if targets:
            out[name] = targets
    return out


def make_resolver(aliases, wrappers, unique):
    def resolve(name):
        name = aliases.get(name, name)
        if name in wrappers:
            return set(wrappers[name])
        return {name} if name in unique else set()
    return resolve


def count_tests(repository, unique):
    """Map name -> sorted list of 'file::Class.test' that call it directly (through aliases and wrappers too)."""
    trees, helpers = test_context(repository)
    shadowed = {n for n in helpers if n in unique}  # a test-folder fake that reuses a shipped name is not the shipped one
    wrappers = thin_wrappers(helpers, unique - shadowed)
    found = {}
    for path, (tree, aliases) in trees.items():
        resolve = make_resolver(aliases, wrappers, unique - shadowed)
        for cls, fn in tests_in(tree):
            for name in called_names(fn, resolve):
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
    found = count_tests(repository, unique)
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
