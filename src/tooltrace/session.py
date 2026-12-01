"""A hylo session as the viewer's data, without writing a record.

A host that shows the viewer in its own page (hylo's web UI) calls this
instead of the command line::

    from tooltrace import session, viewer
    data = session.viewer_data(session_dir, sandbox=workspace, live=True)
    viewer.assets()            # the stylesheet and the script to serve

``data`` is JSON-serialisable and is what ``TooltraceViewer.mount`` takes as
``{data}`` (or serves at the ``{url}`` it is given).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Iterable, Optional

from .export import build, read_trace
from .importers.hylo import find_session, read_session
from .spec import CALLS_FILE
from .viewer import data as _viewer_data

# A session view hashes the sandbox each time it is built. Hashes are cached
# by path, size and mtime for the life of the process, so only files that
# changed are read again; files over this are listed without a hash.
DEFAULT_HASH_LIMIT = 64 * 1024 * 1024


def record(session: Path, *, sandbox: Optional[Path] = None, trace_dir: Optional[Path] = None,
           live: bool = False, title: Optional[str] = None, commands: Iterable[str] = (),
           versions: Optional[Dict[str, str]] = None, hash_limit: Optional[int] = DEFAULT_HASH_LIMIT,
           redact: bool = False, files: bool = True) -> Dict[str, Any]:
    """The record of a hylo session, in memory: ``{"trace": {schema, meta,
    nodes, edges}, "files": [rows]}`` as ``tooltrace export`` would write to
    ``trace.json`` and ``files.json``. Nothing is written and nothing copied.

    ``session`` is the session directory (or a run or project holding one
    session). ``sandbox`` is where the agents worked; left out, it is found
    from the journal, or under the project when the journal has a container's
    path. ``trace_dir`` is the trace toolbase captured for the session, when
    there is one: its call entries (files as they were, inner calls) are used
    in place of those rebuilt from hylo's logs. ``live`` reads a session that
    is still running: open agents and calls with no result yet are shown as
    such, and the result can be built again at any time. ``commands`` adds
    transcript readers (``codex:<path>``, ``claude:<path>``) to hylo's own
    logs. ``files=False`` leaves the sandbox unread (no file list, no
    hashing): the cheapest view of a running session. ``redact`` replaces
    paths and account names as ``tooltrace export`` does by default; it is
    off here, for a view on the machine the session ran on."""
    sdir = find_session(Path(session))
    r = read_session(sdir, sandbox=sandbox, versions=versions, hash_limit=hash_limit, live=live, files=files)
    entries: Dict[str, Any] = {"agents": r["agents"], "calls": r["calls"], "messages": r["messages"],
                               "commands": [], "warnings": [], "torn": False}
    if trace_dir is not None and (Path(trace_dir) / CALLS_FILE).is_file():
        captured = read_trace(Path(trace_dir))
        entries["calls"] = captured["calls"]
        entries["commands"] = captured["commands"]
        entries["warnings"] = captured["warnings"]
        entries["torn"] = captured["torn"]
        if captured["agents"]:
            # hylo's journal has the sandbox path and the session's end; the
            # capture has the same agents
            known = {a["id"] for a in entries["agents"]}
            entries["agents"] += [a for a in captured["agents"] if a.get("id") not in known]
    b = build(entries, sandbox=r["sandbox"] if files else None,
              commands=[f"hylo:{sdir}", *commands], hash_limit=hash_limit, redact=redact,
              title=title or sdir.name, session=sdir.name, trace_dir=Path(trace_dir) if trace_dir else None,
              live=live)
    return {"trace": b["trace"], "files": b["files"]}


def viewer_data(session: Path, **options: Any) -> Dict[str, Any]:
    """What the viewer takes, for a hylo session: ``{"meta", "nodes",
    "edges", "files"}``. Options as for ``record``."""
    r = record(session, **options)
    return _viewer_data(r["trace"], r["files"])
