import argparse
import json
import sys
from pathlib import Path

from .compare import compare
from .report import PARTIAL, render, scan


def positive(arg):
    n = int(arg)
    if n <= 0:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return n


def main(argv=None):
    parser = argparse.ArgumentParser(prog="asyncblockcheck")
    commands = parser.add_subparsers(dest="command", required=True)
    s = commands.add_parser("scan")
    s.add_argument("target")
    s.add_argument("--src-root")
    s.add_argument("--entry", action="append", nargs="+")
    s.add_argument("--rules")
    s.add_argument("--verify", action="store_true")
    s.add_argument("--contracts")
    for mode in ("static", "verify"):
        s.add_argument(f"--{mode}-timeout-ms", type=positive, default=30000)
    c = commands.add_parser("compare")
    c.add_argument("before", type=Path)
    c.add_argument("after", type=Path)
    for cmd in (s, c):
        cmd.add_argument("--format", choices=["json", "text"], default="text")
        cmd.add_argument("--output", default="-")
        cmd.add_argument("--require-complete", action="store_true")
    opt = parser.parse_args(argv)
    try:
        if opt.output != "-":
            dest = Path(opt.output).resolve()
            sources = (
                [opt.target, opt.contracts, opt.rules]
                if opt.command == "scan"
                else [opt.before, opt.after]
            )
            if any(p and Path(p).resolve() == dest for p in sources) or (
                opt.command == "scan" and dest.suffix.lower() == ".py" and dest.exists()
            ):
                raise ValueError("refusing to overwrite source or input")
        if opt.command == "scan":
            entries = [v for group in opt.entry or [] for v in group]
            result = scan(
                opt.target,
                opt.src_root,
                entries,
                opt.rules,
                opt.verify,
                opt.contracts,
                opt.static_timeout_ms,
                opt.verify_timeout_ms,
            )
            issue = bool(result["diagnostics"])
        else:
            result = compare(
                *(json.loads(p.read_text(encoding="utf-8")) for p in (opt.before, opt.after))
            )
            issue = bool(result["counts"]["introduced"])
        output = (
            json.dumps(result, ensure_ascii=False, indent=2)
            if opt.format == "json"
            else render(result)
        ) + "\n"
        if opt.output == "-":
            sys.stdout.buffer.write(output.encode("utf-8"))
        else:
            Path(opt.output).write_text(output, encoding="utf-8")
        if opt.require_complete and result["status"] == PARTIAL:
            return 2
        return int(issue)
    except (OSError, ValueError, OverflowError, RecursionError) as exc:
        print(f"asyncblockcheck: {exc}", file=sys.stderr)
        return 2
