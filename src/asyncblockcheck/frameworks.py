"""Opt-in framework conventions, only for fully resolved symbols."""

import ast

from .domain import Atom, UNKNOWN
from .models import params
from .objects import symbol

ROUTERS = {
    "fastapi.FastAPI": "fastapi",
    "fastapi.APIRouter": "fastapi",
    "fastapi.routing.APIRouter": "fastapi",
    "starlette.applications.Starlette": "starlette",
    "starlette.routing.Router": "starlette",
}
POOL = {
    "starlette.concurrency.run_in_threadpool",
    "fastapi.concurrency.run_in_threadpool",
    "anyio.to_thread.run_sync",
}
SYMBOLS = (
    set(ROUTERS) | POOL | {"fastapi.Depends", "fastapi.params.Depends", "starlette.routing.Route"}
)
VERBS = {
    "get",
    "post",
    "put",
    "patch",
    "delete",
    "head",
    "options",
    "trace",
    "api_route",
    "websocket",
    "route",
}


def argument(call, index, key):
    if len(call.args) > index:
        return call.args[index]
    return next((k.value for k in call.keywords if k.arg == key), None)


def discover(p):
    def register(fid, framework, method, call):
        path = argument(call, 0, "path")
        p.routes.setdefault(fid, []).append(
            dict(
                framework=framework,
                method=method,
                path=path.value
                if isinstance(path, ast.Constant) and isinstance(path.value, str)
                else None,
                location=p.sites[call].location,
            )
        )

    for fid, fn in p.functions.items():
        for d in fn.node.decorator_list:
            if not isinstance(d, ast.Call) or not isinstance(d.func, ast.Attribute):
                continue
            router = symbol(p, fid.module, d.func.value)
            if router.tag == "router" and d.func.attr in VERBS:
                register(fid, router.data, d.func.attr.upper(), d)
                p.route_decorators.add(d)
    for mod, call in p.registrations:
        factory = symbol(p, mod, call.func)
        if factory == Atom("api", "starlette.routing.Route"):
            framework = "starlette"
        elif isinstance(call.func, ast.Attribute) and call.func.attr in (
            "add_route",
            "add_api_route",
        ):
            router = symbol(p, mod, call.func.value)
            if router.tag != "router":
                continue
            framework = router.data
        else:
            continue
        handler = symbol(p, mod, argument(call, 1, "endpoint"))
        if handler.tag == "fn":
            register(handler.data, framework, "ROUTE", call)
        elif mod in p.scope:
            p.gap("unsupported_model_call", "dynamic route endpoint", p.sites[call])


def dependencies(p, fn):
    """Yield (injected name or None, Depends site, project callable)."""
    args = fn.node.args
    defaults = (
        [None] * (len(args.args) + len(args.posonlyargs) - len(args.defaults))
        + args.defaults
        + args.kw_defaults
    )
    candidates = []
    for arg, default in zip(params(args), defaults):
        candidates.append((arg.arg, default))
        if isinstance(arg.annotation, ast.Subscript) and isinstance(
            arg.annotation.slice, ast.Tuple
        ):
            candidates.extend((arg.arg, n) for n in arg.annotation.slice.elts[1:])
    for d in fn.node.decorator_list:
        if d in p.route_decorators:
            for kw in d.keywords:
                if kw.arg == "dependencies" and isinstance(kw.value, (ast.List, ast.Tuple)):
                    candidates.extend((None, x) for x in kw.value.elts)
    for name, call in candidates:
        if not isinstance(call, ast.Call):
            continue
        dep = symbol(p, fn.id.module, call.func)
        if dep.tag == "api" and dep.data in ("fastapi.Depends", "fastapi.params.Depends"):
            target = symbol(p, fn.id.module, argument(call, 0, "dependency"))
            yield name, p.sites[call], target if target.tag == "fn" else UNKNOWN
