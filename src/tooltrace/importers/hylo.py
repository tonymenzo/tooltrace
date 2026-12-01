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
in the session's ``manifest.json``, hylo's run file ``<sandbox>/.hylo/run.json``
(``.conjure/run.json`` before 0.3.0), or the run's ``preflight.json``), inner
calls of background jobs, file hashes as they were at the time, and when a
call began: the log has when the model asked for it, which is earlier when
calls queue.

``read_session`` returns the entries without writing them (``tooltrace.session``
builds a viewer's data from them); ``import_session`` writes the trace directory.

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
from .common import WRITE_TOOLS, clock_offset, write_paths
from .hylo_logs import rejected, tool_uses

CALL_RE = re.compile(r"^(?:mcp__toolbase__)?([a-z][a-z0-9_]*)__([A-Z]\w*)$")
HARNESS = "hylo"
RUN_DIRS = (".hylo", ".conjure")          # hylo's run directory; .conjure before 0.3.0
NATIVE_DIRS = ("hylo-native", "conjure-native")
# A project keeps its sessions in ``<project>/.hylo/store/sessions/<name>/``.
STORE_DIRS = (".hylo/store", ".conjure/store")
# toolbase ends a result with the id of the call entry it wrote.
FOOTER_RE = re.compile(r"\n*\[toolbase call (c-[0-9a-f]{6,})\]\s*$")
NO_RESULT = "no result in the log (the call was still running, or the run ended first)"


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
    or the only session under ``path/sessions``, ``path/hylo-native/sessions``
    (``conjure-native`` before 0.3.0) or a project's ``path/.hylo/store/sessions``."""
    path = Path(path).expanduser()
    if (path / "journal.jsonl").is_file():
        return path
    for d in (path / "sessions", *(path / n / "sessions" for n in NATIVE_DIRS + STORE_DIRS)):
        if d.is_dir():
            cands = sorted(p for p in d.iterdir() if (p / "journal.jsonl").is_file())
            if len(cands) == 1:
                return cands[0]
            if cands:
                names = ", ".join(p.name for p in cands[:8]) + (", …" if len(cands) > 8 else "")
                raise HyloImportError(f"{d} holds {len(cands)} sessions ({names}); pass one of them")
    raise HyloImportError(f"{path} is not a hylo session (no journal.jsonl)")


def _sandbox_from_journal(journal: List[Dict[str, Any]]) -> Optional[Path]:
    for r in journal:
        if r.get("kind") == "spawn":
            sd = ((r.get("payload") or {}).get("spec") or {}).get("sandbox_dir")
            if sd:
                return Path(sd)
    return None


def find_sandbox(session: Path, recorded: Optional[Path]) -> Optional[Path]:
    """Where the agents worked. The journal's own path when it exists here;
    else, for a session run in a container or moved with its project
    (``<project>/.hylo/store/sessions/<name>``), the directory under the
    project that ends as the recorded path does: ``/work/workspace/<name>``
    gives ``<project>/workspace/<name>``, ``/work/workspace`` gives
    ``<project>/workspace``; with nothing recorded, ``workspace/<name>`` then
    ``workspace``."""
    if recorded is not None and recorded.is_dir():
        return recorded
    session = Path(session).absolute()
    roots = [p for p in list(session.parents)[1:5]]
    for root in roots:
        if recorded is not None:
            parts = [x for x in recorded.parts if x not in ("/", "")]
            for k in range(min(len(parts), 3), 0, -1):
                cand = root.joinpath(*parts[-k:])
                if parts[-k] in ("workspace", "sandboxes", "sandbox") and cand.is_dir():
                    return cand
        else:
            for cand in (root / "workspace" / session.name, root / "workspace"):
                if cand.is_dir() and (root / ".hylo").is_dir():
                    return cand
    return None


def _versions(session: Path, sandbox: Optional[Path]) -> Dict[str, str]:
    """Toolkit versions where the run left them: the session's ``manifest.json``
    (``toolbase.toolkits``), hylo's run file (``.hylo/run.json``, or
    ``.conjure/run.json`` before 0.3.0; ``toolkits``) in the sandbox, else a
    ``preflight.json`` (``served``) beside the store."""
    out: Dict[str, str] = {}
    try:
        tk = (json.loads((session / "manifest.json").read_text(encoding="utf-8")).get("toolbase") or {}).get("toolkits")
        if isinstance(tk, dict):
            out.update({str(k): str(v) for k, v in tk.items() if isinstance(v, (str, int, float))})
    except (OSError, ValueError, AttributeError):
        pass
    if sandbox is not None:
        try:
            rj = json.loads(next((sandbox / d / "run.json" for d in RUN_DIRS
                                  if (sandbox / d / "run.json").is_file()), sandbox / RUN_DIRS[0] / "run.json").read_text())
            tk = rj.get("toolkits") or {}
            if isinstance(tk, dict):
                for k, v in tk.items():
                    v = v.get("version") if isinstance(v, dict) else v
                    if v:
                        out.setdefault(k, v)
            elif isinstance(tk, list):
                for t in tk:
                    if isinstance(t, dict) and t.get("name") and t.get("version"):
                        out.setdefault(t["name"], t["version"])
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


def read_session(session: Path, *, sandbox: Optional[Path] = None,
                 versions: Optional[Dict[str, str]] = None, hash_limit: Optional[int] = None,
                 live: bool = False, files: bool = True) -> Dict[str, Any]:
    """A hylo session as trace entries, nothing written: ``{"agents",
    "calls", "messages", "session", "sandbox", "sandbox_recorded", "versions",
    "clock_offset_s"}``.

    ``live`` reads a session that is still going: agents with no termination
    are left open instead of being closed at the journal's last event. A tool
    use the log has no result for becomes a call with ``pending: true``.
    ``files=False`` skips looking for (and hashing) the files calls name."""
    session = find_session(session)
    journal = _jsonl(session / "journal.jsonl")
    recorded = _sandbox_from_journal(journal)
    if sandbox is None:
        sandbox = find_sandbox(session, recorded)
    if sandbox is not None:
        sandbox = Path(sandbox).expanduser()
        if not sandbox.is_dir():
            sandbox = None
    # The path the agents saw, when it is not where the files are now.
    alias = str(recorded) if recorded is not None and sandbox is not None and \
        os.path.realpath(recorded) != os.path.realpath(sandbox) else None
    vers = dict(_versions(session, sandbox))
    vers.update(versions or {})

    models: Dict[str, str] = {}
    for r in journal:
        meta = (r.get("payload") or {}).get("meta") or {}
        if r.get("kind") == "agent_meta" and meta.get("model"):
            addr = r["payload"].get("addr")
            models.setdefault(addr.get("id") if isinstance(addr, dict) else addr, meta["model"])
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
            msg = {"event": "spawn", "ts": ts, "from": parent, "to": aid,
                   "label": spec.get("label"), "role_prompt": spec.get("role_prompt"),
                   "initial_message": spec.get("initial_message"), "model": model,
                   "engine": spec.get("engine"),
                   "toolkits": tk if isinstance(tk, dict) else (spec.get("toolbase_loadout") or tk)}
            if spec.get("sandbox_dir"):
                msg["sandbox_dir"] = spec["sandbox_dir"]
            messages.append(msg)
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
    if not live and journal:
        # hylo ends every live agent when the session shuts down.
        ended = {a["id"] for a in agents if a["event"] == "agent_ended"}
        last = _iso(journal[-1].get("ts") or 0)
        for a in [a for a in agents if a["event"] == "agent_started" and a["id"] not in ended]:
            agents.append({"event": "agent_ended", "id": a["id"], "ts": last})

    logs = [(f.stem, tool_uses(f)[0]) for f in sorted((session / "agents").glob("ag-*.jsonl"))]
    # File times against log times: a session run in a container can have the
    # two clocks apart. The files the agents wrote with Write/Edit say by how much.
    offset = 0.0
    if sandbox is not None:
        gaps = []
        for _aid, uses in logs:
            for u in uses:
                res = u["result"]
                if (u["name"] in WRITE_TOOLS or u["name"] == "edit") and res and not res["failed"] and res["ts"]:
                    for w in write_paths(u["name"], u["args"]):
                        mt = _mtime(_alias(w, alias, sandbox), sandbox)
                        if mt != float("inf"):
                            gaps.append(mt - res["ts"])
        offset = clock_offset(gaps)[0]

    calls: List[Dict[str, Any]] = []
    taken = set()
    kw = {} if hash_limit is None else {"hash_limit": hash_limit}
    for aid, uses in logs:
        for u in uses:
            m = CALL_RE.match(u["name"])
            if not m:
                continue
            res = u["result"]
            if res and rejected(res["text"]):
                continue    # refused by the harness: never a toolkit call (see hylo_logs)
            toolkit, tool = m.group(1), m.group(2)
            t0 = u["ts"] or 0
            t1 = (res.get("ts") or t0) if res else t0
            text = (res or {}).get("text") or ""
            cid = None
            foot = FOOTER_RE.search(text)
            if foot:
                text = text[:foot.start()]
                if foot.group(1) not in taken:
                    cid = foot.group(1)
            if cid is None:
                cid = "c-" + hashlib.sha256(u["uid"].encode()).hexdigest()[:10]
            taken.add(cid)
            failed = bool((res or {}).get("failed")) or text.startswith("Error:")
            found: List[Dict[str, Any]] = []
            if sandbox is not None and files and res is not None:
                found = collect_files(u["args"], text, base=sandbox, aliases=[alias] if alias else (), **kw)
                found = [e for e in found if _mtime(e["path"], sandbox) <= t1 + 1.0 + offset]
            entry = build_call_entry(
                id=cid, agent=aid, toolkit=toolkit, version=vers.get(toolkit), tool=tool,
                args=u["args"], ok=not failed and res is not None,
                error=NO_RESULT if res is None else (text[:500] if failed else None),
                result=text, ts_start=_iso(t0), ts_end=_iso(t1), files=found)
            if res is None:
                entry["pending"] = True
            # the harness's own id for this use, so a host that shows the same
            # log (a chat) can open the call it is looking at
            entry["tool_use_id"] = u["uid"]
            calls.append(entry)
    calls.sort(key=lambda c: c["ts_start"])
    # the manifest lists every toolkit installed; keep those this run called or was told
    used = {c["toolkit"] for c in calls} | set(versions or {})
    vers = {k: v for k, v in vers.items() if k in used}
    return {"session": session, "sandbox": sandbox, "sandbox_recorded": str(recorded) if recorded else None,
            "agents": agents, "calls": calls, "messages": messages, "versions": vers,
            "clock_offset_s": offset}


def import_session(session: Path, out: Path, *, sandbox: Optional[Path] = None,
                   versions: Optional[Dict[str, str]] = None, force: bool = False,
                   hash_limit: Optional[int] = None, live: bool = False) -> Dict[str, Any]:
    """Write a trace directory at ``out`` from a hylo session. Returns
    counts and the sandbox used."""
    session = find_session(session)
    out = Path(out).expanduser()
    if out.exists() and any(out.iterdir()):
        if not force:
            raise HyloImportError(f"{out} exists and is not empty (use --force)")
        for name in (AGENTS_FILE, CALLS_FILE, MESSAGES_FILE):
            (out / name).unlink(missing_ok=True)
    if not _jsonl(session / "journal.jsonl"):
        raise HyloImportError(f"{session}/journal.jsonl is empty")
    r = read_session(session, sandbox=sandbox, versions=versions, hash_limit=hash_limit, live=live)
    out.mkdir(parents=True, exist_ok=True)
    _write_jsonl(out / AGENTS_FILE, r["agents"])
    _write_jsonl(out / CALLS_FILE, r["calls"])
    _write_jsonl(out / MESSAGES_FILE, r["messages"])
    return {"session": str(r["session"]), "out": str(out),
            "sandbox": str(r["sandbox"]) if r["sandbox"] else None,
            "agents": sum(1 for a in r["agents"] if a["event"] == "agent_started"),
            "calls": len(r["calls"]), "messages": len(r["messages"]), "versions": r["versions"],
            "clock_offset_s": r["clock_offset_s"]}


def _alias(path: str, alias: Optional[str], sandbox: Path) -> str:
    """``path`` with the sandbox's recorded location replaced by its real one."""
    if alias and (path == alias or path.startswith(alias.rstrip("/") + "/")):
        return str(sandbox) + path[len(alias.rstrip("/")):]
    return path


def _mtime(path: str, sandbox: Path) -> float:
    try:
        return os.stat(path if os.path.isabs(path) else sandbox / path).st_mtime
    except OSError:
        return float("inf")


ConjureImportError = HyloImportError   # the name before hylo 0.3.0
