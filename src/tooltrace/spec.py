"""The trace format: file names, schema identifiers, required keys, and a
validator. ``docs/FORMAT.md`` is the written spec; this module is its
executable form.

A *trace directory* holds append-only JSONL files:

``agents.jsonl``
    ``agent_started`` / ``agent_ended`` events.
``calls.jsonl``
    one ``toolbase-call/1`` entry per toolkit call.
``messages.jsonl`` (optional)
    harness events: ``spawn``, ``send``, ``terminate``.

A *record* (``tooltrace export``) holds ``trace.json``
(``tooltrace-record/1``), ``files.json`` (``tooltrace-files/1``),
``prov.json`` (W3C PROV-JSON), ``files/`` and ``index.html``.

Version policy: a schema id ends in ``/<major>``. Adding optional keys or new
event kinds keeps the major; readers ignore keys and events they do not know.
Removing or renaming a key, or changing its meaning or type, bumps the major,
and readers reject majors they do not know.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

AGENTS_FILE = "agents.jsonl"
CALLS_FILE = "calls.jsonl"
MESSAGES_FILE = "messages.jsonl"
# Shell commands a harness wrote as they ran (Conjure): id, agent, tool,
# tool_use_id, ts_start, ts_end, command, ok.
COMMANDS_FILE = "commands.jsonl"

CALL_SCHEMA = "toolbase-call/1"
RECORD_SCHEMA = "tooltrace-record/1"
FILES_SCHEMA = "tooltrace-files/1"
KNOWN_CALL_MAJORS = {"toolbase-call": 1}

# Required keys per entry kind; values may be null where FORMAT.md says so.
AGENT_STARTED_KEYS = ("event", "id", "label", "parent", "model", "engine", "harness", "ts")
AGENT_ENDED_KEYS = ("event", "id", "ts")
CALL_KEYS = ("schema", "id", "agent", "ts_start", "ts_end", "toolkit", "version", "tool",
             "args", "ok", "error", "result", "files", "parent")
CALL_RESULT_KEYS = ("sha256", "head")
CALL_FILE_KEYS = ("path", "bytes", "mtime", "sha256")
MESSAGE_KEYS = ("event", "ts", "from", "to")
MESSAGE_EVENT_KEYS = {
    "spawn": ("label", "role_prompt", "initial_message"),
    "send": ("body",),
    "terminate": (),
}

RESULT_HEAD_CHARS = 2048


def _is_ts(v: Any) -> bool:
    if not isinstance(v, str):
        return False
    from datetime import datetime
    try:
        datetime.fromisoformat(v.replace("Z", "+00:00"))
        return True
    except ValueError:
        return False


def _missing(rec: Dict[str, Any], keys: Iterable[str]) -> List[str]:
    return [k for k in keys if k not in rec]


def validate_agent_event(rec: Dict[str, Any]) -> List[str]:
    ev = rec.get("event")
    if ev == "agent_started":
        errs = [f"missing {k}" for k in _missing(rec, AGENT_STARTED_KEYS)]
    elif ev == "agent_ended":
        errs = [f"missing {k}" for k in _missing(rec, AGENT_ENDED_KEYS)]
    else:
        return []  # unknown events are allowed (ignored by readers)
    if "id" in rec and not (isinstance(rec["id"], str) and rec["id"]):
        errs.append("id must be a non-empty string")
    if "ts" in rec and not _is_ts(rec["ts"]):
        errs.append("ts must be an ISO 8601 timestamp")
    return errs


def validate_call(rec: Dict[str, Any]) -> List[str]:
    errs = [f"missing {k}" for k in _missing(rec, CALL_KEYS)]
    schema = rec.get("schema")
    if isinstance(schema, str) and "/" in schema:
        name, _, major = schema.rpartition("/")
        if name not in KNOWN_CALL_MAJORS:
            errs.append(f"unknown schema {schema!r}")
        elif str(KNOWN_CALL_MAJORS[name]) != major:
            errs.append(f"unsupported schema major {schema!r} (this reader knows /{KNOWN_CALL_MAJORS[name]})")
    elif "schema" in rec:
        errs.append(f"bad schema {schema!r}")
    if "id" in rec and not (isinstance(rec["id"], str) and rec["id"]):
        errs.append("id must be a non-empty string")
    for k in ("ts_start", "ts_end"):
        if k in rec and not _is_ts(rec[k]):
            errs.append(f"{k} must be an ISO 8601 timestamp")
    if "ok" in rec and not isinstance(rec["ok"], bool):
        errs.append("ok must be a boolean")
    if "args" in rec and not isinstance(rec["args"], dict):
        errs.append("args must be an object")
    res = rec.get("result")
    if "result" in rec:
        if not isinstance(res, dict):
            errs.append("result must be an object")
        else:
            errs += [f"result missing {k}" for k in _missing(res, CALL_RESULT_KEYS)]
    files = rec.get("files")
    if "files" in rec:
        if not isinstance(files, list):
            errs.append("files must be a list")
        else:
            for i, f in enumerate(files):
                if not isinstance(f, dict):
                    errs.append(f"files[{i}] must be an object")
                else:
                    errs += [f"files[{i}] missing {k}" for k in _missing(f, CALL_FILE_KEYS)]
    return errs


def validate_message(rec: Dict[str, Any]) -> List[str]:
    errs = [f"missing {k}" for k in _missing(rec, MESSAGE_KEYS)]
    ev = rec.get("event")
    errs += [f"{ev} missing {k}" for k in _missing(rec, MESSAGE_EVENT_KEYS.get(ev, ()))]
    if "ts" in rec and not _is_ts(rec["ts"]):
        errs.append("ts must be an ISO 8601 timestamp")
    return errs


def _lines(path: Path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for n, line in enumerate(f, 1):
                if line.strip():
                    yield n, line
    except FileNotFoundError:
        return


def validate_dir(path: Path) -> Tuple[Dict[str, int], List[str]]:
    """Validate a trace directory. Returns counts and problems
    (``"<file>:<line>: <problem>"``). A torn *last* line (a killed writer) is
    reported as a warning-level problem prefixed ``note:``."""
    path = Path(path)
    counts = {"agents": 0, "calls": 0, "messages": 0}
    problems: List[str] = []
    if not (path / CALLS_FILE).is_file() and not (path / AGENTS_FILE).is_file():
        return counts, [f"{path}: not a trace directory (no {CALLS_FILE} or {AGENTS_FILE})"]
    for name, check, key in ((AGENTS_FILE, validate_agent_event, "agents"),
                             (CALLS_FILE, validate_call, "calls"),
                             (MESSAGES_FILE, validate_message, "messages")):
        lines = list(_lines(path / name))
        ids = set()
        for i, (n, line) in enumerate(lines):
            try:
                rec = json.loads(line)
            except ValueError:
                last = i == len(lines) - 1
                problems.append(f"{'note: ' if last else ''}{name}:{n}: "
                                f"{'torn last line (a killed writer)' if last else 'not JSON'}")
                continue
            if not isinstance(rec, dict):
                problems.append(f"{name}:{n}: not an object")
                continue
            counts[key] += 1
            for p in check(rec):
                problems.append(f"{name}:{n}: {p}")
            if key == "calls" and isinstance(rec.get("id"), str):
                if rec["id"] in ids:
                    problems.append(f"{name}:{n}: duplicate id {rec['id']}")
                ids.add(rec["id"])
    return counts, problems


def is_trace_dir(path: Path) -> bool:
    path = Path(path)
    return (path / CALLS_FILE).is_file() or (path / AGENTS_FILE).is_file()


def read_jsonl(path: Path) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for _n, line in _lines(Path(path)):
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict):
            out.append(rec)
    return out


def ok(problems: Optional[List[str]]) -> bool:
    return not [p for p in (problems or []) if not p.startswith("note:")]
