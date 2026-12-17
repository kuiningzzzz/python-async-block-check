import argparse
import json
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

from .compare import compare
from .report import PARTIAL, render, scan
from .sarif import sarif
from .html_report import html_report


def write_report(path, text):
    # Stage beside the destination so replacing a report is atomic.
    tmp = NamedTemporaryFile(dir=path.parent, delete=False)
    staged = Path(tmp.name)
    try:
        with tmp:
            tmp.write(text.encode("utf-8"))
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)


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
    s.add_argument("--since", metavar="REF", help="scan entries affected by Git changes since REF")
    s.add_argument("--frameworks", action="store_true", help="model FastAPI, Starlette and AnyIO")
    s.add_argument(
        "--include-methods",
        action="store_true",
        help="infer async class methods as additional entries",
    )
    s.add_argument("--entry", action="append", nargs="+")
    s.add_argument(
        "--include-decorated",
        action="store_true",
        help="also scan original bodies of decorated async functions",
    )
    s.add_argument("--rules")
    s.add_argument("--verify", action="store_true")
    s.add_argument("--contracts")
    for mode in ("static", "verify"):
        s.add_argument(f"--{mode}-timeout-ms", type=positive, default=30000)
    c = commands.add_parser("compare")
    c.add_argument("before", type=Path)
    c.add_argument("after", type=Path)
    for cmd in (s, c):
        formats = ["json", "text", "sarif"] if cmd is s else ["json", "text"]
        cmd.add_argument("--format", choices=[*formats, "html"], default="text")
        cmd.add_argument("--output", default="-")
        cmd.add_argument("--require-complete", action="store_true")
    opt = parser.parse_args(argv)
    try:
        if opt.output != "-":
            path = Path(opt.output)
            if path.is_symlink() or path.exists() and not path.is_file():
                raise ValueError("output must be a regular file")
            dest = path.resolve()
            sources = (
                [opt.target, opt.contracts, opt.rules]
                if opt.command == "scan"
                else [opt.before, opt.after]
            )
            if any(p and Path(p).resolve() == dest for p in sources) or dest.suffix.lower() in {
                ".py",
                ".pyi",
                ".pyw",
            }:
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
                include_decorated=opt.include_decorated,
                include_methods=opt.include_methods,
                frameworks=opt.frameworks,
                since=opt.since,
                graph=opt.format == "html",
            )
            issue = bool(result["diagnostics"])
        else:
            reports = [json.loads(p.read_text(encoding="utf-8")) for p in (opt.before, opt.after)]
            result = compare(*reports)
            if opt.format == "html":
                result["sides"] = reports
            issue = bool(result["counts"]["introduced"])
        data = sarif(result, opt.src_root or opt.target) if opt.format == "sarif" else result
        if opt.format == "html":
            output = html_report(data)
        else:
            output = (
                render(data)
                if opt.format == "text"
                else json.dumps(data, ensure_ascii=False, indent=2)
            ) + "\n"
        if opt.output == "-":
            sys.stdout.buffer.write(output.encode("utf-8"))
        else:
            write_report(path, output)
        if opt.require_complete and result["status"] == PARTIAL:
            return 2
        return int(issue)
    except (OSError, ValueError, OverflowError, RecursionError) as exc:
        print(f"asyncblockcheck: {exc}", file=sys.stderr)
        return 2
