import ast
import hashlib
import json
import keyword
import tomllib
from pathlib import Path

ASYNC = {
    "asyncio.to_thread",
    "asyncio.sleep",
    "asyncio.run",
    "asyncio.create_task",
    "asyncio.gather",
    "asyncio.ensure_future",
    "asyncio.shield",
    "asyncio.get_event_loop",
    "loop.create_task",
    "pathlib.Path",
    "pathlib.Path.joinpath",
    "asyncio.get_running_loop",
    "loop.run_in_executor",
    "loop.set_default_executor",
    "builtins.len",
    "builtins.range",
}


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def read_toml(path):
    with Path(path).open("rb") as f:
        return tomllib.load(f)


class Policy:
    def __init__(self, path=None):
        self.blocking = {}
        self.boundaries = {}
        self.user = set()
        self.load(read_toml(Path(__file__).with_name("rules.toml")), True)
        if path:
            self.load(read_toml(path), False)
        self.digest = digest([self.blocking, self.boundaries, sorted(ASYNC), "async-semantics-v2"])

    def load(self, data, builtin):
        if data.keys() - {"blocking", "worker_boundary"}:
            raise ValueError("unknown rule table")
        for kind, rows in data.items():
            if not isinstance(rows, list):
                raise ValueError("expected rule array")
            for row in rows:
                if not isinstance(row, dict):
                    raise ValueError("expected rule table")
                s = row.get("symbol")
                if (
                    not isinstance(s, str)
                    or "." not in s
                    or any(not x.isidentifier() or keyword.iskeyword(x) for x in s.split("."))
                    or s in ASYNC
                    or s in self.blocking
                    or s in self.boundaries
                ):
                    raise ValueError(f"invalid or duplicate symbol {s}")
                if kind == "blocking":
                    fields = {"symbol", "message", "hint"}
                    if builtin:
                        fields.add("category")
                    if row.keys() != fields or not all(
                        isinstance(v, str) and v.strip() for v in row.values()
                    ):
                        raise ValueError(f"invalid blocking rule {s}")
                    self.blocking[s] = {"category": "user_defined", **row}
                else:
                    if (
                        row.keys() != {"symbol", "callback_arg", "dispatch"}
                        or type(row["callback_arg"]) is not int
                        or row["callback_arg"] < 0
                        or row["dispatch"] not in ("eager", "deferred")
                    ):
                        raise ValueError(f"invalid boundary {s}")
                    self.boundaries[s] = row
                if not builtin:
                    self.user.add(s)


def params(args):
    return args.posonlyargs + args.args + args.kwonlyargs


class Unsupported(Exception):
    pass


def bind(args, pos, kw, literal, list_default=None):
    """None denotes a definitely invalid call. Defaults use the consumer's domain."""
    if args.vararg or args.kwarg:
        raise Unsupported("variadic signature")
    names = [a.arg for a in args.posonlyargs + args.args]
    allowed = {a.arg for a in args.args + args.kwonlyargs}
    if len(pos) > len(names) or kw.keys() - allowed or kw.keys() & set(names[: len(pos)]):
        return None
    env = dict(zip(names, pos))
    env.update(kw)
    defaults = [None] * (len(names) - len(args.defaults)) + args.defaults + args.kw_defaults
    for arg, d in zip(params(args), defaults):
        if arg.arg not in env:
            if d is None:
                return None
            try:
                v = ast.literal_eval(d)
            except (ValueError, TypeError):
                raise Unsupported("dynamic default")
            if (
                isinstance(v, list)
                and list_default
                and (all(type(x) is int for x in v) or all(type(x) is bool for x in v))
            ):
                env[arg.arg] = list_default(d, v)
                continue
            if type(v) not in (int, bool, str, type(None)):
                raise Unsupported("unsupported default")
            env[arg.arg] = literal(v)
    return env
