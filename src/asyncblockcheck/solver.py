"""One-call-site interprocedural data flow with monotone return and payload dependencies."""

import ast
from collections import defaultdict, deque
from dataclasses import dataclass
from itertools import product
from time import perf_counter

from .domain import (
    ANY,
    EMPTY,
    LIST,
    LOOP,
    MISSING,
    NONE,
    NUMBER,
    PATH,
    UNKNOWN,
    UNBOUND,
    Atom,
    compute,
    join,
    literal,
    one,
    truth,
)
from .models import Unsupported, bind, digest, params
from .ir import FunctionId, SiteId
from .objects import decorated, hint, lookup, receiver
from .frameworks import POOL, dependencies

MAX_CONTEXTS = 1024
MAX_VALUES = 64


def static_bind(args, pos, kw):
    return bind(args, pos, kw, lambda v: one(literal(v)), lambda node, values: one(LIST))


@dataclass(frozen=True)
class Key:
    fid: FunctionId
    context: str
    incoming: SiteId | None


def edge(kind, caller, callee, site, provenance="source"):
    return dict(
        kind=kind, caller=caller.label, callee=callee, location=site.location, provenance=provenance
    )


def anchor(fid, site, node, api):
    return digest(["AB001", site.file, fid.name, api, ast.dump(node, include_attributes=False)])


class Solver:
    def __init__(self, project, entry, deadline):
        self.p = project
        self.entry = entry
        self.deadline = deadline
        fid = project.entries[entry]
        ctx = (
            "LOOP"
            if project.functions[fid].asynchronous
            else "WORKER"
            if fid in project.routes
            else "SYNC"
        )
        self.root = Key(fid, ctx, None)
        self.contexts = set()
        self.states = {}
        self.work = deque()
        self.queued = set()
        self.results = defaultdict(frozenset)
        self.deps = defaultdict(dict)
        self.payloads = defaultdict(dict)
        self.edges = defaultdict(dict)
        self.facts = {}
        self.gaps = {}
        self.reconfigured = False
        self.executors = set()
        self.key = self.root
        self.site = fid.site

    def gap(self, kind, detail):
        self.gaps[kind, self.site, detail] = dict(
            kind=kind, entry=self.entry, location=self.site.location, detail=detail
        )

    def merge(self, a, b):
        if b <= a:
            return a
        values = a | b
        if len(values - {UNKNOWN}) > MAX_VALUES:
            self.gap("value_budget", "more than 64 alternatives")
            keep = a - {UNKNOWN}
            values = (
                keep
                | set(sorted(values - keep - {UNKNOWN}, key=repr)[: MAX_VALUES - len(keep)])
                | ANY
            )
        return frozenset(values)

    def enqueue(self, point):
        if point not in self.queued:
            self.queued.add(point)
            self.work.append(point)

    def push(self, key, pc, env):
        if key not in self.contexts:
            if len(self.contexts) >= MAX_CONTEXTS:
                self.gap("analysis_budget", "function context limit")
                return
            self.contexts.add(key)
        point = (key, pc)
        live = self.p.functions[key.fid].live[pc]
        env = {k: v for k, v in env.items() if k in live}
        old = self.states.get(point)
        merged = join(old, env, self.merge)
        if old != merged:
            self.states[point] = merged
            self.enqueue(point)

    def publish(self, identity, values):
        new = self.merge(self.results[identity], values)
        if new != self.results[identity]:
            self.results[identity] = new
            for point in self.deps[identity]:
                self.enqueue(point)

    def subscribe(self, identity):
        self.deps[identity][self.point] = None
        return self.results[identity]

    def ref(self, tag):
        return Atom(tag, (self.key, self.site))

    def defer(self, tag, target, pos, kw, source):
        # Keep references finite even for a coroutine passed to its own creation site.
        ref = self.ref(tag)
        key = (target, source)
        old = self.payloads[ref].get(key)
        data = kw | dict(enumerate(pos))
        new = join(old, data, self.merge)
        if old != new:
            self.payloads[ref][key] = new
            for point in self.deps[ref]:
                self.enqueue(point)
        return one(ref)

    def consume(self, values, kind, *, wrap=True):
        out = EMPTY
        for ref in sorted(values, key=repr):
            if ref.tag == "task" and (kind == "await" or not wrap):
                result = self.subscribe(ref)
            elif ref.tag in ("coro", "thread", "sleep"):
                self.subscribe(ref)
                result = EMPTY
                for (target, source), data in list(self.payloads[ref].items()):
                    pos = [data[k] for k in sorted(i for i in data if isinstance(i, int))]
                    kw = {k: v for k, v in data.items() if isinstance(k, str)}
                    if ref.tag == "sleep":
                        current = data.get(1, kw.get("result", one(NONE)))
                    elif ref.tag == "thread":
                        current = self.call(target, pos, kw, "WORKER", "offload", source)
                    else:
                        current = self.call(
                            target, pos, kw, "LOOP", kind, "builtin_model", execute=True
                        )
                    result = self.merge(result, current)
            elif ref in (UNKNOWN, UNBOUND) or ref.tag == "module":
                self.gap("unsupported_model_call", f"unknown awaitable at {kind}")
                result = ANY
            else:
                result = EMPTY
            out = self.merge(out, result)
        if kind == "schedule" and wrap:
            task = self.ref("task")
            self.publish(task, out)
            return one(task)
        return out

    def schedule_future(self, api, pos, kw, ctx):
        # Scheduling is eager. Existing tasks supply their result summary
        # without re-running the original coroutine. Only the aggregate list
        # is published for gather, never a child's scalar return value.
        if ctx != "LOOP":
            self.gap("unsupported_model_call", f"{api} outside a known running loop")
            return ANY
        if api == "asyncio.gather":
            if kw.keys() - {"return_exceptions"}:
                self.gap("unsupported_model_call", "invalid gather arguments")
                return EMPTY
            returns = []
            for group in pos:
                if not any(v.tag in ("coro", "task", "sleep", "thread", "unknown") for v in group):
                    self.gap("unsupported_model_call", "invalid gather argument")
                    return EMPTY
                returns.append(self.consume(group, "schedule", wrap=False))
            # An awaited gather cannot continue normally past a raising child
            # unless return_exceptions allows exceptions in the result.
            catch = any(truth(v) is not False for v in kw.get("return_exceptions", EMPTY))
            result = one(LIST) if all(returns) or catch else EMPTY
        else:
            param = "arg" if api == "asyncio.shield" else "coro_or_future"
            if api == "asyncio.ensure_future" and "loop" in kw:
                loop = kw.pop("loop")
                if not loop <= one(NONE) | one(LOOP):
                    self.gap("unsupported_model_call", "unknown target loop")
                    return ANY
            if len(pos) > 1 or bool(pos) == (param in kw) or kw.keys() - {param}:
                self.gap("unsupported_model_call", f"invalid {api} arguments")
                return EMPTY
            result = self.consume(pos[0] if pos else kw[param], "schedule", wrap=False)
        task = self.ref("task")
        self.publish(task, result)
        return one(task)

    def boundary(self, pos, kw, index, eager, source):
        if index >= len(pos):
            self.gap("unsupported_model_call", "missing callback")
            return ANY
        result = EMPTY
        for cb in sorted(pos[index], key=repr):
            rest = pos[index + 1 :]
            if cb.tag not in ("fn", "api", "bound", "class"):
                self.gap("unsupported_model_call", "invalid or unknown callback")
            if cb.tag == "fn":
                try:
                    if static_bind(self.p.functions[cb.data].node.args, rest, kw) is None:
                        self.gap("unsupported_model_call", "invalid callback arguments")
                except Unsupported as exc:
                    self.gap("unsupported_model_call", str(exc))
            if eager:
                v = self.call(cb, rest, kw, "WORKER", "offload", source)
            else:
                v = self.defer("thread", cb, rest, kw, source)
            result = self.merge(result, v)
        if eager:
            task = self.ref("task")
            self.publish(task, result)
            return one(task)
        return result

    def call(self, target, pos, kw, ctx, kind="call", source="source", execute=False):
        if target.tag == "class":
            obj = Atom("instance", (target, (self.key, self.site)))
            info = self.p.classes[target]
            if (
                info.node.decorator_list
                or info.node.keywords
                or "__new__" in info.methods
                or len(info.node.bases) > 1
            ):
                self.gap("unsupported_syntax", "custom class construction")
            init = lookup(self.p, obj, "__init__")
            if init.tag == "bound":
                if not self.call(init, pos, kw, ctx, kind, source):
                    return EMPTY
            elif pos or kw or info.node.bases:
                self.gap("unsupported_syntax", "unresolved constructor")
            return one(obj)
        if target.tag == "bound":
            fid, obj = target.data
            pos = [one(obj), *pos]
            target = Atom("fn", fid)
        if target.tag == "fn":
            fid = target.data
            fn = self.p.functions[fid]
            if fn.generator:
                self.gap("unsupported_syntax", "generator")
                return ANY
            if decorated(fn):
                self.gap("unsupported_syntax", "decorated callee")
            try:
                env = static_bind(fn.node.args, pos, kw)
            except Unsupported as exc:
                self.gap("unsupported_syntax", str(exc))
                return ANY
            if env is None:
                return EMPTY
            self.infer_params(fn, env)
            if fn.asynchronous and not execute:
                return self.defer("coro", target, pos, kw, source)
            dest = Key(fid, ctx, self.site)
            self.edges[self.key][dest] = edge(kind, self.key.fid, fid.label, self.site, source)
            self.push(dest, 0, env)
            return self.subscribe(dest)
        if target.tag != "api":
            if target.tag in ("module", "unknown", "unbound"):
                self.gap("unresolved_call", "unknown callable")
                return ANY
            return EMPTY
        api = target.data
        policy = self.p.policy
        provenance = "user_contract" if api in policy.user else "builtin_model"
        if api in policy.blocking:
            last = edge(
                kind, self.key.fid, api, self.site, source if kind == "offload" else provenance
            )
            self.facts[self.key, ctx, self.site, api] = (last, self.ins.node)
            return one(NONE) if api == "time.sleep" else ANY
        if api in policy.boundaries:
            b = policy.boundaries[api]
            return self.boundary(pos, kw, b["callback_arg"], b["dispatch"] == "eager", provenance)
        if self.p.frameworks and api in POOL:
            forwarded = kw.copy()
            if not pos and "func" in forwarded:
                pos = [forwarded.pop("func")]
            if api == "anyio.to_thread.run_sync":
                if forwarded.keys() - {"limiter", "abandon_on_cancel", "cancellable"}:
                    self.gap("unsupported_model_call", "invalid AnyIO keyword")
                    return EMPTY
                forwarded = {}
            return self.boundary(pos, forwarded, 0, False, provenance)
        if api in ("pathlib.Path", "pathlib.Path.joinpath"):
            return one(PATH)
        if api in ("asyncio.gather", "asyncio.ensure_future", "asyncio.shield"):
            return self.schedule_future(api, pos, kw.copy(), ctx)
        if api == "asyncio.to_thread":
            return self.boundary(pos, kw, 0, False, provenance)
        if api == "asyncio.sleep":
            if (
                len(pos) > 2
                or kw.keys() - {"delay", "result"}
                or bool(pos) == ("delay" in kw)
                or len(pos) == 2
                and "result" in kw
            ):
                self.gap("unsupported_model_call", "invalid sleep arguments")
                return EMPTY
            return self.defer("sleep", target, pos, kw, provenance)
        if api in ("asyncio.get_running_loop", "asyncio.get_event_loop"):
            if pos or kw:
                self.gap("unsupported_model_call", "invalid get_running_loop arguments")
                return EMPTY
            if api == "asyncio.get_event_loop" and ctx != "LOOP":
                self.gap("unsupported_model_call", "event loop policy unknown")
                return ANY
            return one(LOOP) if ctx == "LOOP" else EMPTY
        if api == "loop.set_default_executor":
            if not self.reconfigured:
                self.reconfigured = True
                for pt in sorted(self.executors, key=repr):
                    self.enqueue(pt)
            self.gap("unknown_executor", "default executor reconfigured")
            return one(NONE)
        if api == "loop.run_in_executor":
            self.executors.add(self.point)
            if (
                kw.keys() - {"executor", "func"}
                or pos
                and "executor" in kw
                or len(pos) > 1
                and "func" in kw
            ):
                self.gap("unsupported_model_call", "invalid executor arguments")
                return EMPTY
            executor = pos[0] if pos else kw.get("executor", EMPTY)
            if self.reconfigured or executor != one(NONE):
                self.gap("unknown_executor", "unrecognized executor")
                if self.reconfigured or NONE not in executor:
                    return ANY
            if len(pos) < 2 and "func" in kw:
                pos = [executor, kw["func"]]
            return self.boundary(pos, {}, 1, True, provenance)
        if api in ("asyncio.run", "asyncio.create_task", "loop.create_task"):
            start = api == "asyncio.run"
            if start == (ctx == "LOOP"):
                return EMPTY
            param = "main" if start else "coro"
            allowed = {"main", "debug", "loop_factory"} if start else {"coro", "name", "context"}
            if len(pos) > 1 or bool(pos) == (param in kw) or kw.keys() - allowed:
                self.gap("unsupported_model_call", f"invalid {api} arguments")
                return EMPTY
            if start and "loop_factory" in kw and kw["loop_factory"] != one(NONE):
                self.gap("unsupported_model_call", "custom loop factory")
                return ANY
            values = pos[0] if pos else kw[param]
            if not any(v.tag in ("coro", "sleep", "thread", "unknown") for v in values):
                return EMPTY
            return self.consume(values, "run_loop" if start else "schedule")
        if api == "builtins.len":
            return one(NUMBER)
        if api.startswith("builtins.") and api.endswith(("Error", "Exception")):
            return ANY
        self.gap("unresolved_call", api)
        return ANY

    def step(self, env):
        key, pc = self.point
        op, dest, args = self.ins.op, self.ins.dest, self.ins.args
        fn = self.p.functions[key.fid]

        def read(k):
            return env.get(k, MISSING)

        out = ANY
        match op:
            case "Return":
                self.publish(key, read(args[0]) if args[0] else one(NONE))
                return
            case "Raise":
                return
            case "Jump":
                self.push(key, args[0], env)
                return
            case "Branch":
                cond, yes, no = args
                outcomes = {truth(x) for x in read(cond)}
                for b, target in ((True, yes), (False, no)):
                    if b in outcomes or None in outcomes:
                        self.push(key, target, env)
                return
            case "Const":
                out = one(literal(args[0]))
            case "Name":
                name = args[0]
                if name in fn.locals:
                    out = read(name) - MISSING
                else:
                    out = one(self.p.global_value(key.fid, name))
                    if UNKNOWN in out:
                        self.gap("unsupported_syntax", f"unknown global {name}")
            case "Bind":
                out = read(args[0])
                if dest not in fn.locals and not dest.startswith("#"):
                    self.gap("unsupported_syntax", "global assignment")
            case "Import":
                for name, v in self.p.imports(key.fid.module, self.ins.node):
                    env[name] = one(self.p.resolve(v))
            case "ReadAttr":
                obj, name = args
                out = EMPTY
                for x in sorted(read(obj), key=repr):
                    if x.tag == "instance":
                        values = self.subscribe(("field", x, name))
                        if not values:
                            values = one(lookup(self.p, x, name, infer=True))
                    else:
                        values = one(self.p.attr(x, name))
                    out = self.merge(out, values)
                if UNKNOWN in out:
                    self.gap(
                        "unknown_executor" if name == "run_in_executor" else "unsupported_syntax",
                        f"unknown attribute {name}",
                    )
            case "List" | "StoreItem":
                items = args[0] if op == "List" else [args[2]]
                for item in items:
                    if any(
                        v.tag in {"fn", "api", "coro", "task", "thread", "list", "module"}
                        for v in read(item)
                    ):
                        self.gap("unsupported_syntax", "non-scalar list element")
                out = one(LIST)
            case "LoadItem":
                out = ANY
            case "Unary" | "Binary":
                operator = args[0]
                path_div = operator == "Div" and read(args[1]) == one(PATH)
                if not path_div and operator not in {
                    "Add",
                    "Sub",
                    "Mult",
                    "Lt",
                    "LtE",
                    "Gt",
                    "GtE",
                    "Eq",
                    "NotEq",
                    "Is",
                    "IsNot",
                    "Not",
                    "USub",
                    "UAdd",
                }:
                    self.gap("unsupported_syntax", operator)
                out = EMPTY
                for vs in product(*(sorted(read(i), key=repr) for i in args[1:])):
                    out = self.merge(out, one(compute(operator, *vs)))
            case "Range":
                if read(args[0]) != one(Atom("api", "builtins.range")):
                    self.gap("unsupported_syntax", "shadowed range")
            case "Call":
                name, positions, keywords = args
                pos = [read(k) for k in positions]
                kw = {k: read(v) for k, v in keywords}
                out = EMPTY
                for v in sorted(read(name), key=repr):
                    out = self.merge(out, self.call(v, pos, kw, key.context))
            case "UnpackedCall":
                self.gap("unsupported_syntax", "argument unpacking")
                # The target may be known even though its arguments are opaque.
                # Do not infer a worker boundary or a witness from this edge.
                for v in sorted(read(args[0]), key=repr):
                    if v.tag == "api" and v.data in self.p.policy.blocking:
                        self.call(v, [], {}, key.context)
            case "Await":
                out = self.consume(read(args[0]), "await")
            case "Patch":
                obj, name, value = args
                for x in read(obj):
                    if x.tag == "instance":
                        self.publish(("field", x, name), read(value))
                    else:
                        self.gap("unsupported_syntax", "attribute write " + name)
            case "Gap":
                self.gap("unsupported_syntax", str(args[-1]))
            case _:
                raise AssertionError(op)
        if dest:
            if not out:
                return
            env[dest] = out
        self.push(key, pc + 1, env)

    def infer_params(self, fn, env):
        for arg in params(fn.node.args):
            if arg.annotation and env.get(arg.arg) == ANY:
                inferred = hint(self.p, fn.id.module, arg.annotation, self.p.sites[arg])
                if inferred != UNKNOWN:
                    env[arg.arg] = one(inferred)

    def inject(self):
        # Synthetic pre-entry point. Subscribe to dependency returns just like
        # normal calls so a returned service or callback reaches the endpoint.
        fn = self.p.functions[self.key.fid]
        self.site = fn.id.site
        env = {a.arg: ANY for a in params(fn.node.args)}
        ready = True
        for name, site, target in dependencies(self.p, fn):
            self.site = site
            if target == UNKNOWN or self.p.functions[target.data].generator:
                self.gap("unsupported_model_call", "dynamic or generator dependency")
                continue
            dep = self.p.functions[target.data]
            async_dep = dep.asynchronous
            dest = Key(dep.id, "LOOP" if async_dep else "WORKER", site)
            self.edges[self.key][dest] = edge(
                "await" if async_dep else "offload", fn.id, dep.id.label, site, "builtin_model"
            )
            if (dest, -1) not in self.states:
                self.push(dest, -1, {})
            value = self.subscribe(dest)
            if not value:
                ready = False
            elif name:
                env[name] = value
        if ready:
            self.infer_params(fn, env)
            self.push(self.key, 0, env)

    def solve(self):
        fn = self.p.functions[self.key.fid]
        args = fn.node.args
        if fn.generator:
            self.gap("unsupported_syntax", "generator entry")
            return []
        if args.vararg or args.kwarg:
            self.gap("unsupported_syntax", "variadic entry")
        if decorated(fn) and set(fn.node.decorator_list) - self.p.route_decorators:
            self.gap("decorated_entry", "analyzing original body")
        env = {a.arg: ANY for a in [*params(args), args.vararg, args.kwarg] if a}
        self.infer_params(fn, env)
        obj = receiver(fn)
        if obj and params(args):
            env[params(args)[0].arg] = one(obj)
        if any(r["framework"] == "fastapi" for r in self.p.routes.get(fn.id, [])):
            self.push(self.root, -1, {})
        else:
            self.push(self.root, 0, env)
        while self.work:
            if perf_counter() >= self.deadline:
                self.gap("analysis_budget", "static timeout")
                break
            self.point = self.work.popleft()
            self.queued.remove(self.point)
            self.key, pc = self.point
            if pc == -1:
                self.inject()
                continue
            self.ins = self.p.functions[self.key.fid].code[pc]
            self.site = self.p.sites[self.ins.node]
            self.step(self.states[self.point].copy())
        return self.observations()

    def observations(self):
        # BFS on actual execution edges, never on coroutine construction.
        paths = {self.root: []}
        todo = deque([self.root])
        while todo:
            key = todo.popleft()
            for child, e in self.edges[key].items():
                if child not in paths:
                    paths[child] = paths[key] + [e]
                    todo.append(child)
        obs = {}
        for (key, ctx, site, api), (last, node) in self.facts.items():
            ident = (ctx, site, api)
            trace = paths[key] + [last]
            if ident not in obs or len(trace) < len(obs[ident]["trace"]):
                obs[ident] = dict(
                    entry=self.entry,
                    context=ctx,
                    api=api,
                    location=site.location,
                    anchor=anchor(key.fid, site, node, api),
                    trace=trace,
                )
        return list(obs.values())

    def graph(self):
        """All discovered execution edges, including alternatives to the shortest trace."""
        for key, children in self.edges.items():
            for child, step in children.items():
                yield dict(step, context=child.context, caller_context=key.context)
        for (key, ctx, _, _), (step, _) in self.facts.items():
            yield dict(step, context=ctx, caller_context=key.context, blocking=True)
