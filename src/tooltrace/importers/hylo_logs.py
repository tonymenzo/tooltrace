"""hylo's per-agent logs (Conjure's before hylo 0.3.0, the same format): ``<session>/agents/<agent-id>.jsonl``.

hylo logs every agent's tool calls in its own format, for every engine:
``{"kind": "stream_end", "tool_calls": [{"id", "name", "args"}], "ts"}`` when
the model asks for tools, and ``{"kind": "tool", "tool_call_id", "text",
"failed", "ts"}`` when each returns (``ts`` in epoch seconds). The file name is
the agent id, so attribution is exact. ``Bash`` and ``shell`` uses become
commands; ``Write``/``Edit``/``MultiEdit``/``NotebookEdit`` and Codex's ``edit``
commands that name their files; every other harness tool (``Read``, ``Grep``,
``Skill``, ``ToolSearch``, …) a command marked ``builtin``, so nothing an agent
did is left out. The messaging tools are in the journal and are not repeated.

Accepts the session directory (holding ``agents/``), the ``agents/``
directory itself, a run directory with ``hylo-native/sessions/*/``
(``conjure-native`` before 0.3.0), or a project with ``.hylo/store/sessions/*/``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .common import (
    AGENT_ID_RE, SHELL_TOOLS, WRITE_TOOLS, Session, epoch, iter_jsonl,
    make_command, shell_text, split_mcp_name, text_of, write_label, write_paths,
)


def agent_files(path: Path) -> List[Path]:
    path = Path(path).expanduser()
    if path.is_file():
        return [path]
    for d in (path / "agents", path):
        if d.is_dir():
            fs = sorted(p for p in d.glob("ag-*.jsonl") if p.is_file())
            if fs:
                return fs
    out: List[Path] = []
    for pattern in ("*-native/sessions/*/agents", ".hylo/store/sessions/*/agents", ".conjure/store/sessions/*/agents"):
        for d in sorted(path.glob(pattern)):
            out += sorted(d.glob("ag-*.jsonl"))
    return out


def read(path: Path) -> List[Session]:
    out = []
    for f in agent_files(path):
        aid = f.stem if AGENT_ID_RE.match(f.stem) else None
        s = Session(source="hylo", session=f.stem, path=str(f), agent=aid)
        _read_file(f, s)
        out.append(s)
    return out


# Tools hylo offers for the agents to talk to each other. Their effect is in
# the journal (spawns, sends, terminations), so they are not repeated as
# commands unless they failed.
MESSAGING_TOOLS = {"Spawn", "Send", "Recv", "WaitFor", "Terminate", "Introduce", "Call"}


def tool_uses(path: Path) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """Every tool use in one agent's log, in the order asked, each paired with
    its result: ``{"tid", "uid", "name", "args", "ts", "result"}`` where
    ``result`` is ``{"text", "failed", "ts"}`` or None when the log ends first.

    Claude's tool-use ids (``toolu_…``) are unique. Codex numbers its items per
    turn (``item_3``), so the same id comes back in a later turn and in every
    other agent: a use is paired with the next result of its id after it, and
    ``uid`` qualifies the id with the agent, and with ``#n`` from its second
    appearance on, so no two uses in a session share one."""
    agent = path.stem
    uses: List[Dict[str, Any]] = []
    waiting: Dict[str, List[Dict[str, Any]]] = {}
    seen: Dict[str, int] = {}
    engine = None
    for rec in iter_jsonl(path):
        kind = rec.get("kind")
        if kind == "stream_end":
            for tc in rec.get("tool_calls") or []:
                if not (isinstance(tc, dict) and tc.get("id")):
                    continue
                tid = str(tc["id"])
                n = seen[tid] = seen.get(tid, 0) + 1
                uid = tid if tid.startswith(("toolu_", "call_")) else f"{agent}:{tid}"
                if n > 1:
                    uid += f"#{n}"
                args = tc.get("args") if isinstance(tc.get("args"), dict) else tc.get("input")
                use = {"tid": tid, "uid": uid, "name": str(tc.get("name") or ""),
                       "args": args if isinstance(args, dict) else {},
                       "ts": epoch(rec.get("ts")), "result": None}
                uses.append(use)
                waiting.setdefault(tid, []).append(use)
        elif kind == "tool" and rec.get("tool_call_id"):
            queue = waiting.get(str(rec["tool_call_id"]))
            if queue:
                text = rec.get("text")
                queue.pop(0)["result"] = {
                    "text": text if isinstance(text, str) or text is None else text_of(text),
                    "failed": bool(rec.get("failed")), "ts": epoch(rec.get("ts"))}
        elif kind == "system_prompt" and engine is None:
            engine = rec.get("engine")
    return uses, engine


def rejected(text: Any) -> bool:
    """A toolkit tool use the harness refused before the toolkit ran."""
    t = text if isinstance(text, str) else ""
    return t.startswith(("Input validation error", "<tool_use_error>"))


def builtin_label(name: str, args: Dict[str, Any]) -> str:
    """One line for a harness tool use that is neither a shell command nor a
    file write: ``Read notes/x.md``, ``Skill phenomaton__assay``, ``Grep "width" in src``."""
    for k in ("file_path", "path", "notebook_path", "skill", "query", "pattern", "url", "task_id"):
        v = args.get(k)
        if isinstance(v, str) and v:
            extra = args.get("path") if k == "pattern" and isinstance(args.get("path"), str) else None
            return f"{name} {v}" + (f" in {extra}" if extra else "")
    if not args:
        return name
    return f"{name} " + json.dumps(args, ensure_ascii=False, default=str)[:400]


def _read_file(f: Path, s: Session) -> None:
    uses, _engine = tool_uses(f)
    for u in uses:
        name, args, res, tid = u["name"], u["args"], u["result"], u["tid"]
        mcp = split_mcp_name(name)
        common = dict(source="hylo", session=s.session, tool_use_id=u["uid"], tool=name,
                      ts_start=u["ts"], ts_end=res["ts"] if res else None,
                      ok=None if res is None else not res["failed"],
                      output=res["text"] if res else None, agent=s.agent)
        if mcp is not None:
            s.mcp.append((mcp[1], args, u["ts"]))
            if not (res and rejected(res["text"])):
                continue
            # The harness turned the request down (arguments that do not fit
            # the schema, a tool not loaded): the toolkit never saw it, so it
            # is no call entry, and it is shown as what the agent tried.
            common["tool"] = mcp[1]
            common["ok"] = False
            s.commands.append(make_command(
                command=f"{mcp[0] or 'toolkit'} {mcp[1]} " + json.dumps(args, ensure_ascii=False, default=str)[:2000],
                **common))
            s.commands[-1].update({"builtin": True, "rejected": True})
        elif name in SHELL_TOOLS:
            cmd = args.get("command", args.get("cmd"))
            if cmd is None:
                continue
            s.commands.append(make_command(
                command=shell_text(cmd), background=bool(args.get("run_in_background")),
                description=args.get("description") if isinstance(args.get("description"), str) else None,
                **common))
        elif name in WRITE_TOOLS or name == "edit":
            paths = write_paths(name, args)
            s.commands.append(make_command(
                command=f"{name} {' '.join(paths)}" if name == "edit" and paths else write_label(name, args),
                writes=paths, **common))
        elif name in MESSAGING_TOOLS and not (res and res["failed"]):
            continue
        else:
            s.commands.append(make_command(command=builtin_label(name, args), **common))
            s.commands[-1]["builtin"] = True
        s.commands[-1]["native_id"] = tid
