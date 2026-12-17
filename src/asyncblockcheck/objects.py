"""Static descriptors for project classes, without importing or instantiating them."""

import ast
from dataclasses import dataclass, field
from .domain import Atom, UNKNOWN, PATH
from .models import params


@dataclass
class ClassInfo:
    node: ast.ClassDef
    methods: dict = field(default_factory=dict)
    attributes: dict = field(default_factory=dict)
    hints: dict = field(default_factory=dict)


def descriptor(fn):
    if "." in fn.id.name:
        for d in fn.node.decorator_list:
            if isinstance(d, ast.Name) and d.id in ("staticmethod", "classmethod"):
                return d.id
        return "instance"
    return "function"


def decorated(fn):
    return any(
        not (
            isinstance(d, ast.Name)
            and d.id == descriptor(fn)
            and d.id in ("staticmethod", "classmethod")
        )
        for d in fn.node.decorator_list
    )


def entry_params(fn):
    return params(fn.node.args)[int(descriptor(fn) in ("instance", "classmethod")) :]


def receiver(fn):
    kind = descriptor(fn)
    if kind in ("function", "staticmethod"):
        return None
    cls = Atom("class", (fn.id.module, fn.id.name.split(".")[0]))
    return cls if kind == "classmethod" else Atom("instance", (cls, fn.id.site))


def symbol(p, mod, n):
    if isinstance(n, ast.Name):
        return p.resolve(p.modules[mod].get(n.id, p.builtin(n.id)))
    if isinstance(n, ast.Attribute):
        return p.attr(symbol(p, mod, n.value), n.attr)
    return UNKNOWN


def hint(p, mod, n, site):
    if isinstance(n, ast.Constant) and isinstance(n.value, str):
        try:
            n = ast.parse(n.value, mode="eval").body
        except (SyntaxError, ValueError):
            return UNKNOWN
    value = symbol(p, mod, n)
    if value.tag == "class":
        return Atom("instance", (value, site))
    if value == Atom("api", "pathlib.Path"):
        return PATH
    return UNKNOWN


def hierarchy(p, cls):
    """Single inheritance only. Stop at an unknown base or a cycle."""
    seen = set()
    while cls.tag == "class" and cls not in seen:
        seen.add(cls)
        info = p.classes[cls]
        yield info
        if len(info.node.bases) != 1:
            return
        cls = symbol(p, cls.data[0], info.node.bases[0])


def lookup(p, obj, name, *, infer=False):
    cls = obj.data[0] if obj.tag == "instance" else obj
    for info in hierarchy(p, cls):
        if name in info.methods:
            fid = info.methods[name]
            kind = descriptor(p.functions[fid])
            if kind == "classmethod":
                return Atom("bound", (fid, cls))
            if kind == "instance" and obj.tag == "instance":
                return Atom("bound", (fid, obj))
            return Atom("fn", fid)
        if name in info.attributes:
            return p.resolve(info.attributes[name])
        if infer and name in info.hints:
            mod, node = info.hints[name]
            return hint(p, mod, node, p.sites[info.node])
    return UNKNOWN


def collect_hints(info, mod):
    # An independently selected method has no constructor call on its trace.
    # Use simple constructor annotations and assignments only as static hints.
    for n in info.node.body:
        if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name):
            info.hints[n.target.id] = (mod, n.annotation)
        if not isinstance(n, ast.FunctionDef) or n.name != "__init__" or not params(n.args):
            continue
        args = params(n.args)
        types = {a.arg: a.annotation for a in args}
        for stmt in n.body:
            if not isinstance(stmt, (ast.Assign, ast.AnnAssign)):
                continue
            for target in stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]:
                if not (
                    isinstance(target, ast.Attribute)
                    and isinstance(target.value, ast.Name)
                    and target.value.id == args[0].arg
                ):
                    continue
                v = stmt.value
                annotation = getattr(stmt, "annotation", None)
                if isinstance(v, ast.Call):
                    annotation = v.func
                elif isinstance(v, ast.Name):
                    annotation = types.get(v.id) or annotation
                if annotation:
                    info.hints[target.attr] = (mod, annotation)
