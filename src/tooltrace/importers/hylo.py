"""Retroactive traces of hylo sessions (hylo before hylo 0.3.0; the format is the same).

A hylo session directory (``<store>/sessions/<session>/``) keeps a
``journal.jsonl`` (spawns with their specs, sends, terminations, observed
models) and one log per agent, ``agents/<agent-id>.jsonl`` (``stream_end``
tool calls and ``tool`` results with epoch timestamps). ``import_session``
rebuilds from them what toolbase's capture would have written, so a run
made before tracing existed can be exported and viewed:

- ``agents.jsonl`` and ``messages.jsonl`` from the journal;
- ``calls.jsonl`` from every toolkit tool use (``mcp__toolbase__<toolkit>__<Tool>``,
  or ``<toolkit>__<Tool>`` from the Codex engine), paired with its result.
  Files are those named in the arguments and result that exist in the sandbox
  now and have not changed since the call ended (a later version is not the
  one the call saw, so it is left out). Call ids are derived from the
  tool-use ids, so a re-import gives the same ids.

What capture writes and this cannot: toolkit versions unless given (or found
in hylo's run file, ``<sandbox>/.hylo/run.json`` (``.conjure/run.json`` before 0.3.0), or the run's
``preflight.json``), inner
calls of background jobs, and file hashes as they were at the time.

The session directory is only read.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..entries import build_call_entry, collect_files
from ..spec import AGENTS_FILE, CALLS_FILE, MESSAGES_FILE

CALL_RE = re.compile(r"^(?:mcp__toolbase__)?([a-z][a-z0-9_]*)__([A-Z]\w*)$")
HARNESS = "hylo"
RUN_DIRS = (".hylo", ".conjure")          # hylo's run directory; .conjure before 0.3.0
NATIVE_DIRS = ("hylo-native", "conjure-native")


class HyloImportError(RuntimeError):
    pass


def _iso(t: float) -> str:
    return (datetime.fromtimestamp(t, tz=timezone.utc)
            .isoformat(timespec="milliseconds").replace("+00:00", "Z"))


def _jsonl(path: Path) -> List[Dict[str, Any]]:
    out = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(r, dict):
                        out.append(r)
    except FileNotFoundError:
        pass
    return out


def _write_jsonl(path: Path, recs: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for r in recs:
            f.write(json.dumps(r, ensure_ascii=False, separators=(",", ":"), default=str) + "\n")


def find_session(path: Path) -> Path:
    """The session directory: ``path`` itself (it holds ``journal.jsonl``),
    or the only session under ``path/sessions`` or ``path/hylo-native/sessions`` (``conjure-native`` before 0.3.0)."""
    path = Path(path).expanduser()
    if (path / "journal.jsonl").is_file():
        return path
    for d in (path / "sessions", *(path / n / "sessions" for n in NATIVE_DIRS)):
        if d.is_dir():
            cands = sorted(p for p in d.iterdir() if (p / "journal.jsonl").is_file())
            if len(cands) == 1:
                return cands[0]
            if cands:
                raise HyloImportError(f"{d} holds {len(cands)} sessions; pass one of them")
    raise HyloImportError(f"{path} is not a hylo session (no journal.jsonl)")


def _sandbox_from_journal(journal: List[Dict[str, Any]]) -> Optional[Path]:
    for r in journal:
        if r.get("kind") == "spawn":
            sd = ((r.get("payload") or {}).get("spec") or {}).get("sandbox_dir")
            if sd:
                return Path(sd)
    return None


def _versions(session: Path, sandbox: Optional[Path]) -> Dict[str, str]:
    """Toolkit versions where the run left them: hylo's run file
    (``.hylo/run.json``, or ``.conjure/run.json`` before 0.3.0; ``toolkits``) in the sandbox, else a
    ``preflight.json`` (``served``) beside the store."""
    out: Dict[str, str] = {}
    if sandbox is not None:
        try:
            rj = json.loads(next((sandbox / d / "run.json" for d in RUN_DIRS
                                  if (sandbox / d / "run.json").is_file()), sandbox / RUN_DIRS[0] / "run.json").read_text())
            tk = rj.get("toolkits") or {}
            if isinstance(tk, dict):
                out.update({k: (v.get("version") if isinstance(v, dict) else v) for k, v in tk.items()
                            if (v.get("version") if isinstance(v, dict) else v)})
            elif isinstance(tk, list):
                out.update({t["name"]: t["version"] for t in tk if isinstance(t, dict) and t.get("name") and t.get("version")})
        except (OSError, ValueError, AttributeError, KeyError, TypeError):
            pass
    for d in list(session.parents)[:4]:
        try:
            pf = json.loads((d / "preflight.json").read_text())
        except (OSError, ValueError):
            continue
        for k, v in (pf.get("served") or {}).items():
            out.setdefault(k, v)
        break
    return out


def import_session(session: Path, out: Path, *, sandbox: Optional[Path] = None,
                   versions: Optional[Dict[str, str]] = None, force: bool = False,
                   hash_limit: Optional[int] = None) -> Dict[str, Any]:
    """Write a trace directory at ``out`` from a hylo session. Returns
    counts and the sandbox used."""
    session = find_session(session)
    out = Path(out).expanduser()
    if out.exists() and any(out.iterdir()):
        if not force:
            raise HyloImportError(f"{out} exists and is not empty (use --force)")
        for name in (AGENTS_FILE, CALLS_FILE, MESSAGES_FILE):
            (out / name).unlink(missing_ok=True)
    journal = _jsonl(session / "journal.jsonl")
    if not journal:
        raise HyloImportError(f"{session}/journal.jsonl is empty")
    if sandbox is None:
        sandbox = _sandbox_from_journal(journal)
    if sandbox is not None:
        sandbox = Path(sandbox).expanduser()
        if not sandbox.is_dir():
            sandbox = None
    vers = dict(_versions(session, sandbox))
    vers.update(versions or {})

    models: Dict[str, str] = {}
    for r in journal:
        meta = (r.get("payload") or {}).get("meta") or {}
        if r.get("kind") == "agent_meta" and meta.get("model"):
            models.setdefault(r["payload"]["addr"], meta["model"])
    agents: List[Dict[str, Any]] = []
    messages: List[Dict[str, Any]] = []
    for r in journal:
        p, ts = r.get("payload") or {}, _iso(r.get("ts") or 0)
        kind = r.get("kind")
        if kind == "spawn":
            aid, spec = p["addr"]["id"], p.get("spec") or {}
            parent = (p.get("parent") or {}).get("id")
            model = models.get(aid, spec.get("model"))
            agents.append({"event": "agent_started", "id": aid, "label": spec.get("label"),
                           "parent": parent, "model": model, "engine": spec.get("engine"),
                           "harness": HARNESS, "ts": ts})
            tk = spec.get("toolkits")
            messages.append({"event": "spawn", "ts": ts, "from": parent, "to": aid,
                             "label": spec.get("label"), "role_prompt": spec.get("role_prompt"),
                             "initial_message": spec.get("initial_message"), "model": model,
                             "engine": spec.get("engine"),
                             "toolkits": tk if isinstance(tk, dict) else (spec.get("toolbase_loadout") or tk)})
        elif kind == "send":
            env = p.get("envelope") or {}
            messages.append({"event": "send", "ts": ts, "from": (env.get("from") or {}).get("id"),
                             "to": (env.get("to") or {}).get("id"), "body": env.get("body"),
                             "msg_id": env.get("msg_id"), "thread_id": env.get("thread_id")})
        elif kind == "terminate":
            aid = p["addr"]["id"]
            messages.append({"event": "terminate", "ts": ts, "from": p.get("requested_by"),
                             "to": aid, "cascade": p.get("cascade")})
            agents.append({"event": "agent_ended", "id": aid, "ts": ts})
    # hylo ends every live agent when the session shuts down.
    ended = {a["id"] for a in agents if a["event"] == "agent_ended"}
    last = _iso(journal[-1].get("ts") or 0)
    for a in [a for a in agents if a["event"] == "agent_started" and a["id"] not in ended]:
        agents.append({"event": "agent_ended", "id": a["id"], "ts": last})

    calls: List[Dict[str, Any]] = []
    kw = {} if hash_limit is None else {"hash_limit": hash_limit}
    for f in sorted((session / "agents").glob("ag-*.jsonl")):
        aid = f.stem
        uses: Dict[str, Any] = {}
        results: Dict[str, Any] = {}
        for r in _jsonl(f):
            if r.get("kind") == "stream_end":
                for tc in r.get("tool_calls") or []:
                    if isinstance(tc, dict) and tc.get("id"):
                        uses.setdefault(tc["id"], (r.get("ts") or 0, tc))
            elif r.get("kind") == "tool" and r.get("tool_call_id"):
                results[r["tool_call_id"]] = r
        for tid, (t0, tc) in sorted(uses.items(), key=lambda kv: kv[1][0]):
            m = CALL_RE.match(str(tc.get("name") or ""))
            if not m:
                continue
            res = results.get(tid)
            toolkit, tool = m.group(1), m.group(2)
            t1 = res.get("ts", t0) if res else t0
            text = (res or {}).get("text") or ""
            failed = bool((res or {}).get("failed")) or text.startswith(("Error:", "Input validation error"))
            files: List[Dict[str, Any]] = []
            if sandbox is not None:
                files = collect_files(tc.get("args") or {}, text, base=sandbox, **kw)
                files = [e for e in files if _mtime(e["path"], sandbox) <= t1 + 1.0]
            cid = "c-" + hashlib.sha256(str(tid).encode()).hexdigest()[:10]
            calls.append(build_call_entry(
                id=cid, agent=aid, toolkit=toolkit, version=vers.get(toolkit), tool=tool,
                args=tc.get("args") or {}, ok=not failed, error=text[:500] if failed else None,
                result=text, ts_start=_iso(t0), ts_end=_iso(t1), files=files))
    calls.sort(key=lambda c: c["ts_start"])

    out.mkdir(parents=True, exist_ok=True)
    _write_jsonl(out / AGENTS_FILE, agents)
    _write_jsonl(out / CALLS_FILE, calls)
    _write_jsonl(out / MESSAGES_FILE, messages)
    return {"session": str(session), "out": str(out), "sandbox": str(sandbox) if sandbox else None,
            "agents": sum(1 for a in agents if a["event"] == "agent_started"),
            "calls": len(calls), "messages": len(messages), "versions": vers}


def _mtime(path: str, sandbox: Path) -> float:
    try:
        return os.stat(path if os.path.isabs(path) else sandbox / path).st_mtime
    except OSError:
        return float("inf")


ConjureImportError = HyloImportError   # the name before hylo 0.3.0
