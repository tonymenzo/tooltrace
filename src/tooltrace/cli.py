"""``tooltrace``: export, import, open and validate provenance traces.

    tooltrace export <trace-dir> -o <record-dir> [--sandbox DIR] [--commands KIND:PATH]... [--title T]
    tooltrace import hylo <session-dir> -o <trace-dir> [--sandbox DIR] [--live]
    tooltrace open <record>
    tooltrace validate <trace-dir>
"""

from __future__ import annotations

import argparse
import sys
import webbrowser
from pathlib import Path
from typing import List, Optional

from . import __version__


def _err(msg: str) -> int:
    print(f"tooltrace: {msg}", file=sys.stderr)
    return 1


def cmd_export(a: argparse.Namespace) -> int:
    from .export import ExportError, export, parse_size
    try:
        sizes = dict(copy_limit=parse_size(a.copy_limit), copy_total=parse_size(a.copy_total),
                     hash_limit=parse_size(a.hash_limit) if a.hash_limit else None)
        r = export(Path(a.trace_dir), Path(a.output), sandbox=Path(a.sandbox) if a.sandbox else None,
                   commands=list(a.commands or []), copy_mode=a.copy, redact=not a.no_redact,
                   redact_extra=list(a.redact or []), force=a.force, title=a.title,
                   progress=None if a.quiet else (lambda m: print(f"  {m}", file=sys.stderr)), **sizes)
    except (ExportError, ValueError, FileNotFoundError) as exc:
        return _err(str(exc))
    c = r["meta"]["counts"]
    print(f"Wrote {r['out']} ({r['record_bytes'] / 1e6:.1f} MB, {r['seconds']} s)")
    print(f"  {c['agents']} agents, {c['calls']} calls ({c['failed_calls']} failed), "
          f"{c['commands']} commands, {c['messages']} messages")
    older = f", {c['before_trace']} older than the run" if c.get("before_trace") else ""
    print(f"  {c['files']} files ({c['unknown_origin']} of unknown origin{older}), "
          f"{c['copied']} copied ({c['copied_bytes'] / 1e6:.1f} MB)")
    for w in r["meta"]["warnings"]:
        print(f"  note: {w}")
    print(f"Open {Path(r['out']) / 'index.html'}  (tooltrace open {r['out']})")
    return 0


def cmd_import(a: argparse.Namespace) -> int:
    if a.source not in ("hylo", "conjure"):
        return _err(f"unknown source {a.source!r} (known: hylo, or conjure as before hylo 0.3.0)")
    from .importers.hylo import HyloImportError, import_session
    versions = {}
    for v in a.version or []:
        k, sep, val = v.partition("=")
        if not sep:
            return _err(f"--version expects toolkit=version, got {v!r}")
        versions[k] = val
    try:
        r = import_session(Path(a.path), Path(a.output), sandbox=Path(a.sandbox) if a.sandbox else None,
                           versions=versions, force=a.force, live=a.live)
    except HyloImportError as exc:
        return _err(str(exc))
    print(f"Wrote {r['out']}: {r['agents']} agents, {r['calls']} calls, {r['messages']} messages")
    print(f"  session {r['session']}")
    print(f"  sandbox {r['sandbox'] or '(none found; calls carry no files)'}")
    if r["versions"]:
        print("  versions " + ", ".join(f"{k} {v}" for k, v in sorted(r["versions"].items())))
    if r.get("clock_offset_s"):
        print(f"  file times are {r['clock_offset_s']:+.1f} s from the log's clock (a run in a container)")
    return 0


def cmd_open(a: argparse.Namespace) -> int:
    p = Path(a.record).expanduser()
    page = p / "index.html" if p.is_dir() else p
    if not page.is_file():
        return _err(f"no index.html in {p}")
    url = page.resolve().as_uri() + (("#" + a.anchor.lstrip("#")) if a.anchor else "")
    if a.print_url or not webbrowser.open(url):
        print(url)
    return 0


def cmd_validate(a: argparse.Namespace) -> int:
    from .spec import ok, validate_dir
    counts, problems = validate_dir(Path(a.trace_dir))
    for p in problems[: a.max]:
        print(p)
    if len(problems) > a.max:
        print(f"... {len(problems) - a.max} more")
    good = ok(problems)
    print(f"{'valid' if good else 'INVALID'}: {counts['agents']} agent events, {counts['calls']} calls, "
          f"{counts['messages']} messages, {len(problems)} problem(s)")
    return 0 if good else 1


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="tooltrace", description="Provenance traces of agent runs: "
                                 "export a trace as the run's record with an offline viewer, import one "
                                 "from a hylo session, validate the format.")
    ap.add_argument("--version", action="version", version=f"tooltrace {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    e = sub.add_parser("export", help="write a self-contained record with a viewer")
    e.add_argument("trace_dir")
    e.add_argument("-o", "--output", required=True, help="the record's directory (must be empty unless --force)")
    e.add_argument("--sandbox", help="the agents' working directory: hash its files, match them "
                   "to the calls and commands that wrote them, copy the small ones")
    e.add_argument("--commands", action="append", metavar="KIND:PATH",
                   help="shell commands from transcripts: claude:<path>, codex:<path>, "
                   "hylo:<session dir> (conjure: before hylo 0.3.0; repeatable)")
    e.add_argument("--title", help="the run's name in the viewer")
    e.add_argument("--copy", choices=["graph", "all", "none"], default="graph",
                   help="which small files to copy (default: those a call or command names)")
    e.add_argument("--copy-limit", default="1MB", help="copy files up to this size (default 1MB)")
    e.add_argument("--copy-total", default="256MB", help="stop copying at this total (default 256MB)")
    e.add_argument("--hash-limit", default=None, help="do not hash sandbox files larger than this")
    e.add_argument("--redact", action="append", metavar="STRING",
                   help="also replace this string everywhere (repeatable)")
    e.add_argument("--no-redact", action="store_true",
                   help="keep absolute paths and account names (default: <sandbox>, ~, user)")
    e.add_argument("--force", action="store_true", help="replace an existing record")
    e.add_argument("-q", "--quiet", action="store_true")
    e.set_defaults(fn=cmd_export)

    i = sub.add_parser("import", help="build a trace directory from another log")
    i.add_argument("source", choices=["hylo", "conjure"], help="hylo (conjure: its name before 0.3.0)")
    i.add_argument("path", help="a hylo session directory (or a run or project holding one)")
    i.add_argument("-o", "--output", required=True, help="trace directory to write")
    i.add_argument("--sandbox", help="the agents' working directory (default: from the session)")
    i.add_argument("--version", action="append", metavar="TOOLKIT=VERSION",
                   help="toolkit version to record when the run did not (repeatable)")
    i.add_argument("--live", action="store_true",
                   help="the session is still running: leave agents with no termination open")
    i.add_argument("--force", action="store_true")
    i.set_defaults(fn=cmd_import)

    o = sub.add_parser("open", help="open a record's viewer in the browser")
    o.add_argument("record")
    o.add_argument("anchor", nargs="?", help="a node to open, e.g. c-7f3a9e01bc")
    o.add_argument("--print-url", action="store_true", help="print the file:// URL instead")
    o.set_defaults(fn=cmd_open)

    v = sub.add_parser("validate", help="check a trace directory against the format")
    v.add_argument("trace_dir")
    v.add_argument("--max", type=int, default=50, help="problems to print (default 50)")
    v.set_defaults(fn=cmd_validate)
    return ap


def main(argv: Optional[List[str]] = None) -> int:
    a = build_parser().parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    raise SystemExit(main())
