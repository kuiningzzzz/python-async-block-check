from time import perf_counter

from .frontend import Project, MAX_FILES
from .models import Policy, digest
from .solver import Solver, MAX_CONTEXTS, MAX_VALUES
from .verify.contracts import contracts
from .verify.engine import Engine, blank, LIMITS
from .incremental import impact

FULL = "complete_within_scope"
PARTIAL = "partial"


def order(row):
    loc = row["location"] or {}
    return (
        loc.get("file", ""),
        loc.get("line", 0),
        loc.get("column", 0),
        loc.get("end_line", 0),
        loc.get("end_column", 0),
        row["entry"] or "",
        row.get("context", ""),
        row.get("api", ""),
        row.get("kind", ""),
        row.get("detail", ""),
    )


def scan(
    target,
    src_root=None,
    entry=None,
    rules=None,
    verify=False,
    contracts_path=None,
    static_timeout_ms=30000,
    verify_timeout_ms=30000,
    include_decorated=False,
    include_methods=False,
    frameworks=False,
    since=None,
    graph=False,
):
    if entry and include_decorated:
        raise ValueError("--include-decorated is for inferred entries only")
    if contracts_path and not verify:
        raise ValueError("--contracts requires --verify")
    policy = Policy(rules)
    start = perf_counter()
    deadline = start + static_timeout_ms / 1000
    if frameworks:
        policy.digest = digest([policy.digest, "frameworks-v1"])
    p = Project(target, src_root, policy, deadline, frameworks)
    entries = p.select(entry, include_decorated, include_methods)
    specs = contracts(p, contracts_path)
    scope = {}
    if since is not None:
        entries, scope["incremental"] = impact(p, entries, since, deadline, [rules, contracts_path])
    status = {}
    obs = []
    gaps = p.gaps.copy()
    contexts = 0
    if graph:
        scope["call_graph"] = {}
    for name in entries:
        solver = Solver(p, name, deadline)
        obs.extend(solver.solve())
        if graph:
            scope["call_graph"][name] = list(solver.graph())
        gaps.extend(solver.gaps.values())
        contexts += len(solver.contexts)
        status[name] = PARTIAL if solver.gaps else FULL
    obs.sort(key=order)
    gaps.sort(key=order)
    static_end = perf_counter()
    diagnostics = []
    for o in obs:
        if o["context"] == "LOOP":
            rule = policy.blocking[o["api"]]
            d = dict(
                o,
                rule="AB001",
                message=rule["message"],
                hint=rule["hint"],
                category=rule["category"],
            )
            spec = specs.get(o["entry"])
            d["verification"] = (
                Engine(p, d, static_end + verify_timeout_ms / 1000).run(spec)
                if verify
                else blank(None)
            )
            diagnostics.append(d)
    end = perf_counter()
    return dict(
        **scope,
        schema="asyncblockcheck.scan",
        status=PARTIAL if gaps else FULL,
        entry_mode="explicit" if entry else "inferred",
        entries=entries,
        entry_status=status,
        routes={name: p.routes[p.entries[name]] for name in entries if p.entries[name] in p.routes},
        policy_digest=policy.digest,
        limits=dict(
            files=MAX_FILES,
            contexts_per_entry=MAX_CONTEXTS,
            values=MAX_VALUES,
            static_timeout_ms=static_timeout_ms,
            verify_timeout_ms=verify_timeout_ms,
            **LIMITS,
        ),
        stats=dict(
            files=p.count,
            entries=len(entries),
            contexts=contexts,
            static_ms=round(1000 * (static_end - start), 3),
            verify_ms=round(1000 * (end - static_end), 3) if verify else 0,
            elapsed_ms=round(1000 * (end - start), 3),
        ),
        diagnostics=diagnostics,
        observations=obs,
        coverage_gaps=gaps,
    )


def position(loc):
    return f"{loc['file']}:{loc['line']}:{loc['column']}" if loc else "-"


def chain(trace):
    return " ".join(f"-{e['kind']}@{position(e['location'])}→ {e['callee'] or ''}" for e in trace)


def render(report):
    lines = []
    if "incremental" in report:
        inc = report["incremental"]
        lines.append(
            f"Git {inc['base'][:12]} · {len(inc['changed_files'])} changed Python files · "
            f"{len(report['entries'])} analyzed · {len(inc['skipped_entries'])} skipped"
        )
        if inc["fallback"]:
            lines.append("Full scan · " + inc["fallback"])
    for name, routes in report.get("routes", {}).items():
        for route in routes:
            lines.append(
                f"[{route['framework']}] {route['method']} {route['path'] or '?'} → {name}"
            )
    for d in report.get("diagnostics", []):
        v = d["verification"]
        lines.extend(
            [
                f"{position(d['location'])}: warning AB001: {d['message']} ({d['api']})",
                f"  [{d['context']}] {d['entry']} {chain(d['trace'])}",
                f"  {v['status']} {' '.join(v['reasons'])}",
                "  " + d["hint"],
            ]
        )
        if v["inputs"] is not None:
            lines.append(f"  {v['inputs']} {chain(v['witness_trace'])}")
    for o in report.get("observations", []):
        if o["context"] != "LOOP":
            lines.append(f"[{o['context']}] {o['entry']} {chain(o['trace'])}")
    for g in report.get("coverage_gaps", []):
        lines.append(f"{position(g['location'])} [{g['entry'] or '*'}] {g['kind']} {g['detail']}")
    for row in report.get("changes", []):
        locations = row["before_locations"] or row["after_locations"]
        lines.append(
            f"{row['classification']} {row['entry']} {position(locations[0])} {row['detail']}"
        )
        if row["offload_trace"]:
            lines.append(chain(row["offload_trace"]))
    lines.extend(report.get("notes", []))
    if "entry_mode" in report:
        lines.append(f"{report['entry_mode']} entries: {', '.join(report['entries'])}")
    lines.append(report["status"])
    return "\n".join(lines)
