from ..models import read_toml
from ..objects import entry_params


def contracts(project, path):
    data = read_toml(path) if path else {}
    table = data.get("entry_contract", {})
    if data.keys() - {"entry_contract"} or not isinstance(table, dict):
        raise ValueError("invalid contract table")
    for name, spec in table.items():
        if name not in project.entries or not isinstance(spec, dict):
            raise ValueError(f"invalid contract entry {name}")
        args = project.functions[project.entries[name]].node.args
        if (
            set(spec) != {a.arg for a in entry_params(project.functions[project.entries[name]])}
            or args.vararg
            or args.kwarg
        ):
            raise ValueError(f"contract parameter mismatch for {name}")
        for v in spec.values():
            t = v.get("type") if isinstance(v, dict) else None
            if t not in ("int", "bool", "int_list", "bool_list"):
                raise ValueError("invalid contract type")
            fields = {"type"}
            if t.endswith("_list"):
                fields.add("length")
                if type(v.get("length")) is not int or not 0 <= v["length"] <= 16:
                    raise ValueError("invalid list length")
            if t.startswith("int"):
                fields.update(("min", "max"))
                if any(type(v.get(k)) is not int for k in ("min", "max")) or v["min"] > v["max"]:
                    raise ValueError("invalid integer interval")
            if v.keys() != fields:
                raise ValueError("unexpected contract fields")
    for name, fid in project.entries.items():
        args = project.functions[fid].node.args
        if not (entry_params(project.functions[fid]) or args.vararg or args.kwarg):
            table[name] = {}
    return table
