"""Select impacted entry points from a Git tree and the current source index.

Only the current tree is analyzed. Historical blobs are parsed, never checked
out or imported. Structural changes conservatively invalidate all entries.
"""

import ast
from copy import copy
from collections import defaultdict, deque
from pathlib import Path
import subprocess
from time import perf_counter

from .objects import symbol

DEFS = (ast.FunctionDef, ast.AsyncFunctionDef)


def fingerprint(tree):
    """Separate top-level bodies from module-level bindings and signatures."""
    bodies = {}
    structure = []
    for n in tree.body:
        if isinstance(n, DEFS) and n.name not in bodies:
            bodies[n.name] = ast.dump(n)
            # Preserve the binding's position relative to other definitions.
            structure.append((type(n).__name__, n.name))
        elif isinstance(n, ast.ClassDef):
            shell = copy(n)
            shell.body = []
            members = []
            for child in n.body:
                if isinstance(child, DEFS) and f"{n.name}.{child.name}" not in bodies:
                    bodies[f"{n.name}.{child.name}"] = ast.dump(child)
                    members.append((type(child).__name__, child.name))
                else:
                    members.append(ast.dump(child))
            structure.append((ast.dump(shell), members))
        else:
            structure.append(ast.dump(n))
    return structure, bodies


def impact(p, entries, ref, deadline, config_files):
    def git(*args):
        try:
            result = subprocess.run(
                ["git", "-C", str(p.root), *args],
                capture_output=True,
                timeout=max(0.1, deadline - perf_counter()),
            )
        except subprocess.TimeoutExpired as exc:
            raise ValueError("Git change detection timed out") from exc
        if result.returncode:
            raise ValueError("Git: " + result.stderr.decode("utf-8", "replace").strip())
        return result.stdout

    if not ref or ref.startswith("-"):
        raise ValueError("expected Git revision")
    base = git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()
    prefix = git("rev-parse", "--show-prefix").decode().rstrip("\n")
    diff = git(
        "diff",
        "--no-ext-diff",
        "--no-textconv",
        "--no-renames",
        "--relative",
        "--name-only",
        "-z",
        base,
        "--",
        ".",
    )
    other = git("ls-files", "--others", "--exclude-standard", "-z", "--", ".")
    untracked = {part.decode("utf-8") for part in other.split(b"\0") if part}
    paths = untracked | {part.decode("utf-8") for part in diff.split(b"\0") if part}
    changed = sorted(f for f in paths if f.endswith(".py"))
    info = dict(
        base=base, changed_files=changed, changed_functions=[], skipped_entries=[], fallback=None
    )

    def full(reason):
        info["fallback"] = reason
        return entries, info

    if any(g["kind"] in ("parse_error", "ambiguous_module", "analysis_budget") for g in p.gaps):
        return full("incomplete source index")
    for file in config_files:
        if file:
            path = Path(file).resolve()
            if not path.is_relative_to(p.root) or path.relative_to(p.root).as_posix() in paths:
                return full("configuration changed or outside source root")
    seeds = set()
    for file in changed:
        if file not in p.trees or file in untracked:
            return full("file added, removed or outside index")
        module, tree = p.trees[file]
        try:
            old = ast.parse(git("cat-file", "blob", base + ":" + prefix + file), file)
            structure, previous = fingerprint(old)
        except (SyntaxError, ValueError, RecursionError, UnicodeError):
            return full("new file or unreadable base")
        current, bodies = fingerprint(tree)
        if current != structure:
            return full("module bindings, classes or imports changed")
        for name, body in bodies.items():
            if body != previous[name]:
                label = f"{module}:{name}"
                if label not in p.entries:
                    return full("ambiguous definition")
                if name.endswith((".__init__", ".__new__")):
                    return full("constructor changed")
                seeds.add(p.entries[label])
    info["changed_functions"] = sorted(fid.label for fid in seeds)
    if not seeds:
        info["skipped_entries"] = entries
        return [], info

    # Include function values (callbacks, aliases, defaults and decorators),
    # not only direct Call nodes. Dynamic receivers conservatively match all
    # methods with that name; re-exports resolve through the project index.
    reverse = defaultdict(set)
    by_name = defaultdict(set)
    for env in p.modules.values():
        for name, value in env.items():
            dep = p.resolve(value)
            if dep.tag == "fn":
                by_name[name].add(dep.data)
    for cls in p.classes.values():
        for name, value in cls.attributes.items():
            dep = p.resolve(value)
            if dep.tag == "fn":
                by_name[name].add(dep.data)
    for fid in p.functions:
        by_name[fid.name.split(".")[-1]].add(fid)
    for fid, fn in p.functions.items():
        if perf_counter() >= deadline:
            return full("dependency budget")
        for n in ast.walk(fn.node):
            if isinstance(n, (ast.Name, ast.Attribute)) and isinstance(n.ctx, ast.Load):
                v = symbol(p, fid.module, n)
                if v.tag == "fn":
                    reverse[v.data].add(fid)
                elif v.tag == "bound":
                    reverse[v.data[0]].add(fid)
                elif v.tag == "class":
                    for method in p.classes[v].methods.values():
                        reverse[method].add(fid)
                if isinstance(n, ast.Attribute) or v.tag == "unknown":
                    for dep in by_name[n.attr if isinstance(n, ast.Attribute) else n.id]:
                        reverse[dep].add(fid)
            elif isinstance(n, (ast.Import, ast.ImportFrom)):
                for _, value in p.imports(fid.module, n):
                    dep = p.resolve(value)
                    if dep.tag == "fn":
                        reverse[dep.data].add(fid)
    impacted = set(seeds)
    todo = deque(seeds)
    while todo:
        for caller in reverse[todo.popleft()]:
            if caller not in impacted:
                impacted.add(caller)
                todo.append(caller)
    info["skipped_entries"] = [e for e in entries if p.entries[e] not in impacted]
    return [e for e in entries if p.entries[e] in impacted], info
