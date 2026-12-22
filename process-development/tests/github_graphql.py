"""The GraphQL half of the GitHub stub (tests/github_stub.py): a parser and an executor over the repository model.

The answer holds exactly the fields the query selects (aliases honoured). A field the model's object lacks is the
`undefinedField` validation error GitHub gives, so a query asking for something the stub does not model fails loudly
instead of answering empty. An error answer prints the body on stdout and exits 1, as `gh` does, with `data` kept when
only part of the query failed (a `node(id:)` that does not resolve is null plus a NOT_FOUND error, as recorded in
fixtures/github/gq-partial.json)."""
import base64
import json
import re

TOKEN = re.compile(r'\s*(?:(#[^\n]*)|(\.\.\.)|([{}()\[\]:,!$=@])|("(?:[^"\\]|\\.)*")|(-?\d+(?:\.\d+)?)|([A-Za-z_][A-Za-z_0-9]*))')


class Conn(list):
    """A GraphQL connection: nodes plus pageInfo, totalCount and edges, cut by first/last/after/before."""


class GraphError(Exception):
    def __init__(self, error):
        self.error = error


def tokens(text):
    pos, out = 0, []
    while pos < len(text):
        if not text[pos:].strip():
            break
        found = TOKEN.match(text, pos)
        if not found:
            raise GraphError({"message": "Parse error on %r" % text[pos:pos + 10], "extensions": {"code": "parse"}})
        pos = found.end()
        if found.group(1):
            continue
        kind = ("...", "punct", "string", "number", "name")[[i for i in range(2, 7) if found.group(i)][0] - 2]
        out.append((kind, found.group(0).strip()))
    return out


class Parser:
    def __init__(self, text):
        self.t, self.i = tokens(text), 0

    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else (None, None)

    def take(self, value=None):
        kind, got = self.peek()
        if value is not None and got != value:
            raise GraphError({"message": "Parse error: expected %s, got %s" % (value, got), "extensions": {"code": "parse"}})
        self.i += 1
        return got

    def document(self):
        op, name, variables = "query", None, {}
        kind, word = self.peek()
        if word in ("query", "mutation"):
            op = self.take()
            if self.peek()[0] == "name":
                name = self.take()
            if self.peek()[1] == "(":
                self.take("(")
                while self.peek()[1] != ")":
                    self.take("$")
                    var = self.take()
                    self.take(":")
                    type_text = ""
                    while self.peek()[1] not in (",", ")", "$", "="):
                        type_text += self.take()
                    default = None
                    if self.peek()[1] == "=":
                        self.take("=")
                        default = self.value()
                    variables[var] = (type_text, default)
                    if self.peek()[1] == ",":
                        self.take(",")
                self.take(")")
        return op, name, variables, self.selection()

    def selection(self):
        self.take("{")
        fields = []
        while self.peek()[1] != "}":
            if self.peek()[0] == "...":
                self.take()
                cond = None
                if self.peek()[1] == "on":
                    self.take()
                    cond = self.take()
                fields.append(dict(fragment=cond, selection=self.selection()))
            else:
                name = self.take()
                alias = name
                if self.peek()[1] == ":":
                    self.take(":")
                    name = self.take()
                args = {}
                if self.peek()[1] == "(":
                    self.take("(")
                    while self.peek()[1] != ")":
                        key = self.take()
                        self.take(":")
                        args[key] = self.value()
                        if self.peek()[1] == ",":
                            self.take(",")
                    self.take(")")
                sub = self.selection() if self.peek()[1] == "{" else None
                fields.append(dict(name=name, alias=alias, args=args, selection=sub))
            if self.peek()[1] == ",":
                self.take(",")
        self.take("}")
        return fields

    def value(self):
        kind, got = self.peek()
        if got == "$":
            self.take()
            return ("var", self.take())
        if got == "[":
            self.take()
            out = []
            while self.peek()[1] != "]":
                out.append(self.value())
                if self.peek()[1] == ",":
                    self.take(",")
            self.take("]")
            return out
        if got == "{":
            self.take()
            out = {}
            while self.peek()[1] != "}":
                key = self.take()
                self.take(":")
                out[key] = self.value()
                if self.peek()[1] == ",":
                    self.take(",")
            self.take("}")
            return out
        self.take()
        if kind == "string":
            return json.loads(got)
        if kind == "number":
            return float(got) if "." in got else int(got)
        return {"true": True, "false": False, "null": None}.get(got, ("enum", got))


def bind(value, variables):
    if isinstance(value, tuple) and value and value[0] == "var":
        return variables.get(value[1])
    if isinstance(value, tuple) and value and value[0] == "enum":
        return value[1]
    if isinstance(value, list):
        return [bind(v, variables) for v in value]
    if isinstance(value, dict):
        return {k: bind(v, variables) for k, v in value.items()}
    return value


def cursor(i):
    return base64.b64encode(("cursor:v2:%d" % i).encode()).decode()


def uncursor(text):
    return int(base64.b64decode(text).decode().rpartition(":")[2])


class Executor:
    def __init__(self, root, variables, errors):
        self.root, self.variables, self.errors = root, variables, errors

    def run(self, selection, obj, typename, path):
        out = {}
        for field in selection:
            if "name" not in field:
                cond = field["fragment"]
                if cond is None or cond == typename or cond in (obj.get("__implements__") or ()):
                    out.update(self.run(field["selection"], obj, typename, path))
                continue
            name = field["name"]
            if name == "__typename":
                out[field["alias"]] = typename
                continue
            args = {k: bind(v, self.variables) for k, v in field["args"].items()}
            if name not in obj:
                self.errors.append({"path": path + [field["alias"]], "extensions": {"code": "undefinedField", "typeName": typename, "fieldName": name},
                                    "locations": [{"line": 1, "column": 1}],
                                    "message": "Field '%s' doesn't exist on type '%s'" % (name, typename)})
                raise GraphError(None)
            value = obj[name]
            if callable(value):
                value = value(args)
            out[field["alias"]] = self.shape(value, field, path + [field["alias"]], args)
        return out

    def shape(self, value, field, path, args):
        sub = field["selection"]
        if isinstance(value, Exception):
            self.errors.append({"type": getattr(value, "kind", "NOT_FOUND"), "path": path, "locations": [{"line": 1, "column": 1}],
                                "message": str(value)})
            return None
        if value is None or sub is None:
            return value
        if isinstance(value, Conn):
            return self.connection(value, sub, path, args)
        if isinstance(value, list):
            return [self.shape(v, field, path + [i], args) for i, v in enumerate(value)]
        return self.run(sub, value, value.get("__typename", "Object"), path)

    def connection(self, rows, sub, path, args):
        start, stop = 0, len(rows)
        if args.get("after"):
            start = uncursor(args["after"]) + 1
        if args.get("before"):
            stop = uncursor(args["before"])
        window = list(range(start, stop))
        if args.get("first") is not None:
            window = window[:args["first"]]
        if args.get("last") is not None:
            window = window[-args["last"]:] if args["last"] else []
        result = {}
        for field in sub:
            alias, name = field["alias"], field["name"]
            if name == "nodes":
                result[alias] = [self.shape_node(rows[i], field, path + [alias, i]) for i in window]
            elif name == "edges":
                result[alias] = [self.edge(rows[i], i, field, path + [alias, i]) for i in window]
            elif name == "totalCount":
                result[alias] = len(rows)
            elif name == "pageInfo":
                info = dict(hasNextPage=bool(window) and window[-1] < len(rows) - 1 or (not window and start < len(rows)),
                            hasPreviousPage=bool(window) and window[0] > 0, startCursor=cursor(window[0]) if window else None,
                            endCursor=cursor(window[-1]) if window else None)
                result[alias] = {f["alias"]: info[f["name"]] for f in field["selection"]}
            else:
                self.errors.append({"path": path + [alias], "extensions": {"code": "undefinedField", "typeName": "Connection", "fieldName": name},
                                    "message": "Field '%s' doesn't exist on type 'Connection'" % name})
                raise GraphError(None)
        return result

    def shape_node(self, row, field, path):
        return self.run(field["selection"], row, row.get("__typename", "Object"), path) if isinstance(row, dict) else row

    def edge(self, row, i, field, path):
        out = {}
        for f in field["selection"]:
            out[f["alias"]] = cursor(i) if f["name"] == "cursor" else self.shape_node(row, f, path + [f["alias"]])
        return out


def required_missing(variables_declared, given):
    return [name for name, (kind, default) in variables_declared.items() if kind.endswith("!") and default is None and name not in given]


def graphql(state, fields):
    from github_graph_model import Model
    text = fields.get("query", "")
    variables = {k: v for k, v in fields.items() if k != "query"}
    row = dict(method="POST", path="graphql", body=None, status=200, write=False)
    errors = []
    try:
        op, name, declared, selection = Parser(text).document()
        row["write"] = op == "mutation"
        row["body"] = {"mutation": [f["name"] for f in selection], "variables": variables} if op == "mutation" else None
        if op == "mutation":
            row["method"], row["path"] = "MUTATION", ",".join(f["name"] for f in selection)
        missing = required_missing(declared, variables)
        if missing:
            body = {"errors": [{"message": "Variable $%s of type %s was provided invalid value" % (missing[0], declared[missing[0]][0]),
                                "extensions": {"code": "variableMismatch"}}]}
            return json.dumps(body) + "\n", "gh: %s\n" % body["errors"][0]["message"], 1, row
        for key, (kind, default) in declared.items():
            if key not in variables and default is not None:
                variables[key] = bind(default, {})
        if state["faults"]:
            from github_stub import Service
            service = Service(state)
            service.apply_faults("%s graphql" % ("POST",))
            if op == "mutation":
                # A fault may name one mutation: "MUTATION resolveReviewThread" (several are joined by commas).
                service.apply_faults("MUTATION " + row["path"])
        model = Model(state, op == "mutation")
        if row["write"] and state["switches"].get("eventual_consistency") and not state["stale"]:
            import copy
            state["snapshot"], state["stale"] = copy.deepcopy(state["m"]), 1
        executor = Executor(model.root(op), variables, errors)
        data = {}
        try:
            data = executor.run(selection, model.root(op), "Mutation" if op == "mutation" else "Query", [])
        except GraphError as error:
            if error.error is not None:
                errors.append(error.error)
            data = None if not errors or errors[0].get("extensions", {}).get("code") == "undefinedField" else data
        body = {}
        if data is not None:
            body["data"] = data
        if errors:
            body["errors"] = errors
        if errors and "data" in body and not any(e.get("type") for e in errors):
            body.pop("data")
        row["status"] = 200
        out = json.dumps(body) + "\n"
        return out, ("gh: %s\n" % errors[0]["message"]) if errors else "", 1 if errors else 0, row
    except GraphError as error:
        body = {"errors": [error.error]}
        return json.dumps(body) + "\n", "gh: %s\n" % error.error["message"], 1, row
    except Exception as error:  # a fault answer
        from github_stub import Failure
        if isinstance(error, Failure):
            row["status"] = error.status or 599
            if error.status == 0:
                return "", "error connecting to api.github.com\n", 1, row
            return json.dumps(error.body) + "\n", "gh: %s (HTTP %d)\n" % (error.body.get("message", ""), error.status), 1, row
        raise
