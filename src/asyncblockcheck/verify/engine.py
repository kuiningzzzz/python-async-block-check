"""Depth-first symbolic execution. Fork all mutable path state, sharing immutable SMT terms."""

from dataclasses import dataclass, field
from time import perf_counter

import z3 as z

from ..domain import Atom, LOOP, NONE, OPS, PATH, UNKNOWN, literal
from ..models import Unsupported, bind
from ..solver import edge
from ..frameworks import dependencies
from ..objects import decorated, lookup, receiver
from ..models import params

LIMITS = dict(call_depth=4, back_edges=2, paths=32, steps=2000, candidate_ms=2000, smt_ms=200)


class Dead(Exception):
    """A known exception or infeasible branch ends this prefix."""


@dataclass
class Frame:
    fid: object
    env: dict
    pc: int = 0
    dest: str | None = None
    loops: dict = field(default_factory=dict)
    constructing: Atom | None = None

    def copy(self):
        return Frame(
            self.fid, self.env.copy(), self.pc, self.dest, self.loops.copy(), self.constructing
        )


@dataclass
class Path:
    stack: list
    heap: dict = field(default_factory=dict)
    constraints: list = field(default_factory=list)
    trace: list = field(default_factory=list)
    consumed: list = field(default_factory=list)
    defaults: dict = field(default_factory=dict)
    fields: dict = field(default_factory=dict)

    def fork(self):
        return Path(
            [f.copy() for f in self.stack],
            self.heap.copy(),
            self.constraints.copy(),
            self.trace.copy(),
            self.consumed.copy(),
            self.defaults.copy(),
            self.fields.copy(),
        )

    def allocate(self, values):
        i = len(self.heap)
        self.heap[i] = tuple(values)
        return Atom("array", i)

    def default_list(self, node, values):
        if node not in self.defaults:
            self.defaults[node] = self.allocate(map(constant, values))
        return self.defaults[node]


def constant(v):
    if type(v) is int:
        return z.IntVal(v)
    if type(v) is bool:
        return z.BoolVal(v)
    return literal(v)


def resolve(v):
    if v == UNKNOWN:
        raise Unsupported("unknown binding")
    return constant(v.data) if v.tag in ("bool", "int") else v


def boolean(x, heap):
    if z.is_bool(x):
        return x
    if z.is_int(x):
        return x != 0
    if isinstance(x, Atom):
        if x.tag == "array":
            return z.BoolVal(bool(heap[x.data]))
        if x.tag in ("str", "bytes", "float", "NoneType"):
            return z.BoolVal(bool(x.data))
        if x.tag in ("fn", "api", "loop", "coro", "sleep", "path"):
            return z.BoolVal(True)
    raise Unsupported("unknown truth value")


def binary(op, x, y):
    if (
        op == "Div"
        and isinstance(x, Atom)
        and x == PATH
        and isinstance(y, Atom)
        and y.tag in ("str", "path")
    ):
        return PATH
    if op in ("Eq", "NotEq", "Is", "IsNot"):
        if z.is_bool(x) and z.is_bool(y):
            same = x == y
        elif z.is_int(x) and z.is_int(y) and op in ("Eq", "NotEq"):
            same = x == y
        elif (
            isinstance(x, Atom)
            and isinstance(y, Atom)
            and (
                x.tag == y.tag == "str"
                and op in ("Eq", "NotEq")
                or x.tag == y.tag == "array"
                and op in ("Is", "IsNot")
                or "NoneType" in (x.tag, y.tag)
            )
        ):
            same = z.BoolVal(x == y)
        elif any(isinstance(v, Atom) and v.tag == "NoneType" for v in (x, y)):
            same = z.BoolVal(False)
        else:
            raise Unsupported("comparison types")
        return same if op in ("Eq", "Is") else z.Not(same)
    if not (z.is_int(x) and z.is_int(y)) or op not in OPS:
        raise Unsupported(f"unsupported operation {op}")
    if op == "Mult" and not any(z.is_int_value(z.simplify(v)) for v in (x, y)):
        raise Unsupported("nonlinear product")
    return OPS[op](x, y)


def extract(model, v):
    if isinstance(v, list):
        return [extract(model, x) for x in v]
    value = model.eval(v, model_completion=True)
    return z.is_true(value) if z.is_bool(value) else value.as_long()


def blank(contract):
    result = dict(
        status="not_run",
        inputs=None,
        input_contract=contract,
        checked_paths=0,
        reasons=[],
        witness_trace=[],
    )
    if contract and any(s["type"].endswith("_list") for s in contract.values()):
        result["assumptions"] = ["初始形参列表不互相别名"]
    return result


class Engine:
    def __init__(self, p, diag, deadline):
        self.p = p
        self.diag = diag
        self.deadline = min(deadline, perf_counter() + LIMITS["candidate_ms"] / 1000)
        self.steps = 0
        self.reasons = set()
        self.inputs = {}
        self.paths = []
        self.found = False

    def check(self, path):
        ms = int(1000 * (self.deadline - perf_counter()))
        if ms <= 0:
            raise Unsupported("verification timeout")
        solver = z.Solver()
        solver.set(timeout=min(ms, LIMITS["smt_ms"]))
        solver.add(*path.constraints)
        result = solver.check()
        if result == z.unknown:
            raise Unsupported("SMT " + solver.reason_unknown())
        if result == z.unsat:
            raise Dead()
        return solver.model()

    def initial(self, spec):
        env = {}
        path = Path([Frame(self.p.entries[self.diag["entry"]], env)])
        fn = self.p.functions[path.stack[0].fid]
        obj = receiver(fn)
        if obj and params(fn.node.args):
            env[params(fn.node.args)[0].arg] = obj
            self.report.setdefault("assumptions", []).append("入口接收者已存在，未假定实例字段值")
        for name, s in spec.items():

            def symbol(index):
                key = f"{name}:{index}"
                if s["type"].startswith("bool"):
                    return z.Bool(key)
                v = z.Int(key)
                path.constraints.extend([s["min"] <= v, v <= s["max"]])
                return v

            if "length" in s:
                self.inputs[name] = [symbol(i) for i in range(s["length"])]
                env[name] = path.allocate(self.inputs[name])
            else:
                env[name] = self.inputs[name] = symbol(0)
        return path

    def run(self, spec):
        self.report = blank(spec)
        fid = self.p.entries[self.diag["entry"]]
        if fid in self.p.routes and any(dependencies(self.p, self.p.functions[fid])):
            self.reasons.add("framework dependency injection")
        elif spec is None:
            self.reasons.add("missing contract")
        elif perf_counter() >= self.deadline:
            self.reasons.add("verification timeout")
        else:
            self.paths.append(self.initial(spec))
        while self.paths:
            if self.report["checked_paths"] >= LIMITS["paths"]:
                self.reasons.add("path budget")
                break
            path = self.paths.pop()
            try:
                self.check(path)
                while path.stack and not self.found:
                    if self.steps >= LIMITS["steps"]:
                        raise Unsupported("step budget")
                    if perf_counter() >= self.deadline:
                        raise Unsupported("verification timeout")
                    self.steps += 1
                    self.step(path)
            except Dead:
                pass
            except Unsupported as exc:
                self.reasons.add(str(exc))
            self.report["checked_paths"] += 1
            if self.found:
                self.report["status"] = "model_witness"
                return self.report
            if self.steps >= LIMITS["steps"] or perf_counter() >= self.deadline:
                self.reasons.add(
                    "step budget" if self.steps >= LIMITS["steps"] else "verification timeout"
                )
                break
        self.report["status"] = (
            "inconclusive"
            if self.reasons or not self.report["checked_paths"]
            else "checked_paths_unsat"
        )
        self.report["reasons"] = sorted(self.reasons)
        return self.report

    def enter(self, path, fid, env, kind):
        if len(path.stack) > LIMITS["call_depth"]:
            raise Unsupported("call depth")
        path.trace.append(
            edge(
                kind,
                self.frame.fid,
                fid.label,
                self.site,
                "source" if kind == "call" else "builtin_model",
            )
        )
        path.stack.append(Frame(fid, env, dest=self.ins.dest))

    def consume(self, path, v, kind):
        # Coroutine objects are single-use even when several names alias one.
        if any(item is v for item in path.consumed):
            raise Dead()
        path.consumed.append(v)
        if isinstance(v, Atom) and v.tag == "coro":
            fid, env = v.data
            self.enter(path, fid, env.copy(), kind)
        elif isinstance(v, Atom) and v.tag == "sleep":
            path.trace.append(
                edge(kind, self.frame.fid, "asyncio.sleep", self.site, "builtin_model")
            )
            return v.data
        elif isinstance(v, Atom) and v.tag == "thread":
            raise Unsupported("worker execution")
        else:
            raise Unsupported("unknown awaitable")

    def call(self, path, target, pos, kw):
        if not isinstance(target, Atom):
            raise Dead()
        if target.tag == "class":
            info = self.p.classes[target]
            if (
                info.node.bases
                or info.node.decorator_list
                or info.node.keywords
                or "__new__" in info.methods
            ):
                raise Unsupported("custom class construction")
            obj = Atom("instance", (target, self.steps))
            init = lookup(self.p, obj, "__init__")
            if init == UNKNOWN and not pos and not kw:
                return obj
            if init.tag != "bound" or self.p.functions[init.data[0]].asynchronous:
                raise Unsupported("constructor")
            self.call(path, init, pos, kw)
            path.stack[-1].constructing = obj
            return
        if target.tag == "bound":
            fid, obj = target.data
            target = Atom("fn", fid)
            pos = [obj, *pos]
        if target.tag == "fn":
            fn = self.p.functions[target.data]
            if fn.generator:
                raise Unsupported("generator")
            if decorated(fn):
                raise Unsupported("decorated function")
            env = bind(fn.node.args, pos, kw, constant, path.default_list)
            if env is None:
                raise Dead()
            if fn.asynchronous:
                return Atom("coro", (fn.id, env))
            return self.enter(path, fn.id, env, "call")
        if target.tag != "api":
            raise Unsupported("unresolved call")
        api = target.data
        loop = any(self.p.functions[f.fid].asynchronous for f in path.stack)
        if api in self.p.policy.blocking:
            if loop and api == self.diag["api"] and self.site.location == self.diag["location"]:
                model = self.check(path)
                path.trace.append(
                    edge(
                        "call",
                        self.frame.fid,
                        api,
                        self.site,
                        "user_contract" if api in self.p.policy.user else "builtin_model",
                    )
                )
                self.report.update(
                    inputs={k: extract(model, v) for k, v in self.inputs.items()},
                    witness_trace=path.trace,
                )
                self.found = True
                return NONE
            raise Unsupported("prior blocking operation")
        if api == "builtins.len" and len(pos) == 1 and not kw and isinstance(pos[0], Atom):
            if pos[0].tag == "array":
                return z.IntVal(len(path.heap[pos[0].data]))
            if pos[0].tag == "str":
                return z.IntVal(len(pos[0].data))
        if api in ("pathlib.Path", "pathlib.Path.joinpath") and not kw:
            if all(isinstance(arg, Atom) and arg.tag in ("str", "path") for arg in pos):
                return PATH
            raise Unsupported("unknown path component")
        if api in ("asyncio.get_running_loop", "asyncio.get_event_loop") and not pos and not kw:
            if not loop:
                if api == "asyncio.get_event_loop":
                    raise Unsupported("event loop policy unknown")
                raise Dead()
            return LOOP
        if api == "asyncio.run" and len(pos) <= 1 and not kw.keys() - {"main", "debug"}:
            if loop or (len(pos) + ("main" in kw) != 1):
                raise Dead()
            return self.consume(path, pos[0] if pos else kw["main"], "run_loop")
        if api == "asyncio.sleep":
            if (
                len(pos) > 2
                or kw.keys() - {"delay", "result"}
                or bool(pos) == ("delay" in kw)
                or len(pos) == 2
                and "result" in kw
            ):
                raise Dead()
            if not z.is_int(pos[0] if pos else kw["delay"]):
                raise Unsupported("sleep delay")
            return Atom("sleep", pos[1] if len(pos) == 2 else kw.get("result", NONE))
        if api == "asyncio.to_thread" and pos:
            return Atom("thread")
        raise Unsupported(f"unmodeled effects: {api}")

    def item(self, path, base, i, value=None):
        if not isinstance(base, Atom) or base.tag != "array" or not z.is_int(i):
            raise Unsupported("subscript type")
        old = path.heap[base.data]
        if not old:
            raise Dead()
        idx = z.If(i < 0, i + len(old), i)
        path.constraints.extend([idx >= 0, idx < len(old)])
        self.check(path)
        if value is None:
            result = old[0]
            for k, x in enumerate(old[1:], 1):
                result = z.If(idx == k, x, result)
            return result
        if not (z.is_int(value) and z.is_int(old[0]) or z.is_bool(value) and z.is_bool(old[0])):
            raise Unsupported("heterogeneous write")
        path.heap[base.data] = tuple(z.If(idx == k, value, x) for k, x in enumerate(old))

    def step(self, path):
        self.frame = f = path.stack[-1]
        fn = self.p.functions[f.fid]
        self.ins = ins = fn.code[f.pc]
        self.site = self.p.sites[ins.node]
        a = ins.args
        env = f.env
        pc = f.pc
        f.pc += 1
        out = None
        match ins.op:
            case "Return":
                path.stack.pop()
                if path.stack:
                    result = env[a[0]] if a[0] else NONE
                    if f.constructing and not (isinstance(result, Atom) and result == NONE):
                        raise Dead()
                    path.stack[-1].env[f.dest] = f.constructing or result
            case "Raise":
                raise Dead()
            case "Jump":
                if a[0] <= pc:
                    f.loops[pc] = f.loops.get(pc, 0) + 1
                    if f.loops[pc] > LIMITS["back_edges"]:
                        raise Unsupported("back edge budget")
                f.pc = a[0]
            case "Branch":
                cond = z.simplify(boolean(env[a[0]], path.heap))
                if not z.is_true(cond) and not z.is_false(cond):
                    other = path.fork()
                    other.constraints.append(z.Not(cond))
                    other.stack[-1].pc = a[2]
                    other.trace.append(edge("branch_false", f.fid, None, self.site))
                    self.paths.append(other)
                    path.constraints.append(cond)
                    self.check(path)
                yes = not z.is_false(cond)
                f.pc = a[1] if yes else a[2]
                path.trace.append(
                    edge("branch_true" if yes else "branch_false", f.fid, None, self.site)
                )
            case "Name":
                if a[0] in fn.locals:
                    if a[0] not in env:
                        raise Dead()
                    out = env[a[0]]
                else:
                    out = resolve(self.p.global_value(f.fid, a[0]))
            case "Import":
                for name, v in self.p.imports(f.fid.module, ins.node):
                    env[name] = resolve(self.p.resolve(v))
            case "ReadAttr":
                base = env[a[0]]
                if not isinstance(base, Atom) or base.tag not in (
                    "module",
                    "loop",
                    "path",
                    "api",
                    "class",
                    "instance",
                ):
                    raise Unsupported("unknown attribute")
                if base.tag == "instance" and (base, a[1]) in path.fields:
                    out = path.fields[base, a[1]]
                else:
                    out = resolve(self.p.attr(base, a[1]))
            case "Patch":
                base = env[a[0]]
                if not isinstance(base, Atom) or base.tag != "instance":
                    raise Unsupported("attribute write")
                path.fields[base, a[1]] = env[a[2]]
            case "Const":
                out = constant(a[0])
            case "Bind":
                if not ins.dest.startswith("#") and ins.dest not in fn.locals:
                    raise Unsupported("global assignment")
                out = env[a[0]]
            case "Unary":
                x = env[a[1]]
                if a[0] == "Not":
                    out = z.Not(boolean(x, path.heap))
                elif z.is_int(x) and a[0] in ("USub", "UAdd"):
                    out = -x if a[0] == "USub" else x
                else:
                    raise Unsupported("unary operation")
            case "Binary":
                out = binary(a[0], env[a[1]], env[a[2]])
            case "Range":
                v = env[a[0]]
                if not isinstance(v, Atom) or v != Atom("api", "builtins.range"):
                    raise Unsupported("shadowed range")
            case "List":
                values = [env[k] for k in a[0]]
                if not (all(map(z.is_int, values)) or all(map(z.is_bool, values))):
                    raise Unsupported("list element type")
                out = path.allocate(values)
            case "LoadItem" | "StoreItem":
                out = self.item(path, *(env[k] for k in a))
            case "Call":
                out = self.call(
                    path, env[a[0]], [env[k] for k in a[1]], {k: env[v] for k, v in a[2]}
                )
            case "Await":
                out = self.consume(path, env[a[0]], "await")
            case _:
                raise Unsupported(f"unsupported {a[-1]}")
        if ins.dest and out is not None:
            env[ins.dest] = out
