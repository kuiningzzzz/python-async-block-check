"""Index source without importing it. Resolve re-exports lazily after indexing."""

import ast
import os
import symtable
import tokenize
import warnings
from pathlib import Path
from time import perf_counter

from .domain import UNKNOWN, Atom, literal
from .ir import Function, FunctionId, SiteId
from .lower import Lower
from .models import ASYNC
from .objects import ClassInfo, collect_hints, decorated, lookup
from . import frameworks

EXCLUDE = {"__pycache__", "venv", "build", "dist"}
MAX_FILES = 1000


def files(root):
    def fail(exc):
        raise exc

    for folder, dirs, names in os.walk(root, onerror=fail):
        base = Path(folder)
        dirs[:] = sorted(
            d
            for d in dirs
            if d not in EXCLUDE
            and not d.startswith(".")
            and not (base / d).is_symlink()
            and not (base / d).is_junction()
        )
        for name in sorted(names):
            if name.endswith(".py") and not (base / name).is_symlink():
                yield base / name


def site(lines, path, n):
    def column(line, col):
        return 1 + len(lines[line - 1].encode()[:col].decode())

    return SiteId(
        path,
        n.lineno,
        column(n.lineno, n.col_offset),
        n.end_lineno,
        column(n.end_lineno, n.end_col_offset),
        type(n).__name__,
    )


class Project:
    def __init__(self, target, root, policy, deadline=float("inf"), enable_frameworks=False):
        target = Path(target)
        if (
            target.is_symlink()
            or target.is_junction()
            or not (target.is_dir() or target.is_file() and target.suffix == ".py")
        ):
            raise ValueError("expected Python file or directory")
        target = target.resolve()
        root = Path(root).resolve() if root else target if target.is_dir() else target.parent
        if not root.is_dir() or not target.is_relative_to(root):
            raise ValueError("invalid source root")
        self.policy = policy
        self.root = root
        self.trees = {}
        self.api_names = ASYNC | policy.user | set(policy.blocking)
        self.frameworks = enable_frameworks
        self.routes = {}
        self.route_decorators = set()
        self.registrations = []
        if self.frameworks:
            self.api_names.update(frameworks.SYMBOLS)
        self.modules = {}
        self.packages = set()
        self.functions = {}
        self.classes = {}
        self.entries = {}
        self.scope = set()
        self.sites = {}
        self.gaps = []
        self.ambiguous = set()
        self.patched = set()
        self.count = 0
        # Parse the target first so a budget cutoff can still yield an entry report.
        paths = sorted(
            files(root),
            key=lambda p: (not p.is_relative_to(target), p.relative_to(root).as_posix()),
        )
        for path in paths:
            if self.count >= MAX_FILES or (self.scope and perf_counter() >= deadline):
                self.gap(
                    "analysis_budget", "file limit" if self.count >= MAX_FILES else "static timeout"
                )
                break
            rel = path.relative_to(root)
            parts = list(rel.with_suffix("").parts)
            if parts[-1] == "__init__" and len(parts) > 1:
                parts.pop()
                self.packages.add(".".join(parts))
            module = ".".join(parts)
            self.count += 1
            if module in self.modules:
                self.ambiguous.add(module)
                self.gap("ambiguous_module", module)
                continue
            self.modules[module] = {}
            if path.is_relative_to(target) and any(
                not (parent / "__init__.py").is_file()
                for parent in path.parents
                if parent != root and parent.is_relative_to(root)
            ):
                self.gap("unsupported_syntax", f"namespace package: {rel.as_posix()}")
            try:
                with tokenize.open(path) as f:
                    source = f.read()
                name = rel.as_posix()
                # ast.parse and symtable alone accept e.g. duplicate keywords
                # and break outside loops. Never execute the compiled object.
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", SyntaxWarning)
                    tree = ast.parse(source, name)
                    compile(tree, name, "exec", dont_inherit=True)
                    table = symtable.symtable(source, name, "exec")
                lines = source.split("\n")
                for node in ast.walk(tree):
                    if hasattr(node, "lineno") and getattr(node, "end_lineno", None):
                        self.sites[node] = site(lines, name, node)
                self.index(module, tree, table)
                self.trees[name] = (module, tree)
            except (
                SyntaxError,
                UnicodeError,
                LookupError,
                RecursionError,
                ValueError,
                OverflowError,
            ) as exc:
                line = max(1, getattr(exc, "lineno", 1) or 1)
                col = max(1, getattr(exc, "offset", 1) or 1)
                self.gap(
                    "parse_error",
                    str(exc),
                    SiteId(rel.as_posix(), line, col, line, col + 1, "Error"),
                )
            if path.is_relative_to(target):
                self.scope.add(module)
        for mod, env in self.modules.items():
            for name, v in env.items():
                if v.tag == "fn" and v.data.module == mod and v.data.name == name:
                    self.entries[v.data.label] = v.data
                if v.tag == "class" and v.data == (mod, name):
                    for fid in self.classes[v].methods.values():
                        self.entries[fid.label] = fid
        if self.frameworks:
            frameworks.discover(self)

    def gap(self, kind, detail, loc=None):
        self.gaps.append(
            dict(kind=kind, entry=None, location=loc.location if loc else None, detail=detail)
        )

    def imports(self, mod, node):
        if isinstance(node, ast.Import):
            for a in node.names:
                name = a.asname or a.name.split(".")[0]
                yield name, Atom("module", a.name if a.asname else name)
        else:
            base = node.module or ""
            if node.level:
                parent = mod.split(".")
                up = node.level - 1 if mod in self.packages else node.level
                if up >= len(parent):
                    base = "?"
                else:
                    base = ".".join(parent[: len(parent) - up] + ([base] if base else []))
            for a in node.names:
                yield a.asname or a.name, Atom("attr", (Atom("module", base), a.name))

    def index(self, mod, tree, table):
        env = self.modules[mod]

        def expr(n):
            if (
                self.frameworks
                and isinstance(n, ast.Call)
                and isinstance(n.func, (ast.Name, ast.Attribute))
            ):
                return Atom("factory", expr(n.func))
            if isinstance(n, ast.Name):
                return env.get(n.id, self.builtin(n.id))
            if isinstance(n, ast.Attribute):
                return Atom("attr", (expr(n.value), n.attr))
            if isinstance(n, (ast.Constant, ast.UnaryOp)):
                try:
                    v = ast.literal_eval(n)
                    if type(v) in (bool, int, str, type(None)):
                        return literal(v)
                except (ValueError, TypeError):
                    pass
            return UNKNOWN

        def function(n, tables, prefix=""):
            fid = FunctionId(mod, prefix + n.name, self.sites[n])
            t = tables.get((n.name, n.lineno))
            if t and t.get_type() != "function":
                t = next((x for x in t.get_children() if x.get_name() == n.name), None)
            self.functions[fid] = Function(
                fid, n, set(t.get_locals()) if t else set(), Lower(n).code
            )
            return fid

        tables = {(t.get_name(), t.get_lineno()): t for t in table.get_children()}
        for n in tree.body:
            if self.frameworks and isinstance(n, (ast.Expr, ast.Assign, ast.AnnAssign)):
                self.registrations.extend(
                    (mod, node) for node in ast.walk(n) if isinstance(node, ast.Call)
                )
            if isinstance(n, (ast.Import, ast.ImportFrom)):
                env.update(self.imports(mod, n))
            elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                env[n.name] = Atom("fn", function(n, tables))
            elif isinstance(n, ast.ClassDef):
                cls = env[n.name] = Atom("class", (mod, n.name))
                info = self.classes[cls] = ClassInfo(n)
                scope = tables.get((n.name, n.lineno))
                if scope and scope.get_type() != "class":
                    scope = next((x for x in scope.get_children() if x.get_type() == "class"), None)
                children = (
                    {(t.get_name(), t.get_lineno()): t for t in scope.get_children()}
                    if scope
                    else {}
                )
                for member in n.body:
                    if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        info.methods[member.name] = function(member, children, n.name + ".")
                    elif isinstance(member, (ast.Assign, ast.AnnAssign)) and member.value:
                        for target in (
                            member.targets if isinstance(member, ast.Assign) else [member.target]
                        ):
                            if isinstance(target, ast.Name):
                                value = expr(member.value)
                                if value != UNKNOWN:
                                    info.attributes[target.id] = value
                collect_hints(info, mod)
            elif isinstance(n, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                value = UNKNOWN if isinstance(n, ast.AugAssign) else expr(n.value)
                for target in n.targets if isinstance(n, ast.Assign) else [n.target]:
                    if isinstance(target, ast.Name):
                        env[target.id] = value
                    elif isinstance(target, ast.Attribute):
                        self.patched.add(expr(target))
            else:
                for sub in ast.walk(n):
                    if isinstance(sub, ast.Name) and isinstance(sub.ctx, (ast.Store, ast.Del)):
                        env[sub.id] = UNKNOWN

    @staticmethod
    def builtin(name):
        if name in (
            "open",
            "len",
            "range",
            "Exception",
            "ValueError",
            "RuntimeError",
            "TypeError",
            "IndexError",
            "AssertionError",
        ):
            return Atom("api", "builtins." + name)
        return UNKNOWN

    def resolve(self, v, seen=frozenset()):
        if v in self.patched or v in seen or len(seen) > 80:
            return UNKNOWN
        if v.tag == "factory":
            factory = self.resolve(v.data, seen | {v})
            if factory.tag == "api" and factory.data in frameworks.ROUTERS:
                return Atom("router", frameworks.ROUTERS[factory.data])
            return UNKNOWN
        if v.tag == "attr":
            base, attr = v.data
            base = self.resolve(base, seen | {v})
            return self.attr(base, attr, seen | {v})
        if v.tag == "fn":
            name = v.data.module + "." + v.data.name
            if name in self.policy.user:
                return Atom("api", name)
        return v

    def attr(self, base, attr, seen=frozenset()):
        if base.tag in ("class", "instance"):
            return lookup(self, base, attr)
        if base.tag == "loop" and attr in (
            "run_in_executor",
            "set_default_executor",
            "create_task",
        ):
            return Atom("api", "loop." + attr)
        if base.tag == "path" or base == Atom("api", "pathlib.Path"):
            name = "pathlib.Path." + attr
            return Atom("api", name) if name in self.api_names else UNKNOWN
        if base.tag != "module" or Atom("attr", (base, attr)) in self.patched:
            return UNKNOWN
        mod = base.data
        name = mod + "." + attr
        if mod in self.ambiguous or name in self.ambiguous:
            return UNKNOWN
        if mod in self.modules and attr in self.modules[mod]:
            value = self.modules[mod][attr]
            if value == Atom("attr", (base, attr)) and name in self.modules:
                return Atom("module", name)  # from . import submodule in __init__
            return self.resolve(value, seen)
        if name in self.modules:
            return Atom("module", name)
        if mod.split(".")[0] in self.modules:
            return UNKNOWN
        if name in self.api_names and mod != "loop":
            return Atom("api", name)
        if any(api.startswith(name + ".") for api in self.api_names):
            return Atom("module", name)
        return UNKNOWN

    def global_value(self, fid, name):
        env = self.modules[fid.module]
        return self.resolve(env.get(name, UNKNOWN if "*" in env else self.builtin(name)))

    def select(self, explicit, include_decorated=False, include_methods=False):
        if explicit:
            for label in explicit:
                if label not in self.entries:
                    raise ValueError(f"unknown entry {label}")
            return sorted(set(explicit))
        selected = []
        for label, fid in self.entries.items():
            fn = self.functions[fid]
            if "." in fid.name and not include_methods:
                continue
            if fid.module in self.scope and (fn.asynchronous or fid in self.routes):
                if decorated(fn) and not include_decorated and fid not in self.routes:
                    self.gap("decorated_entry", label, fid.site)
                else:
                    selected.append(label)
        if not selected:
            details = "; ".join(g["detail"] for g in self.gaps[:3])
            hint = (
                "use --include-decorated or --entry for decorated functions"
                if any(g["kind"] == "decorated_entry" for g in self.gaps)
                else ""
            )
            raise ValueError("; ".join(filter(None, ["no async entry found", details, hint])))
        return sorted(selected)
