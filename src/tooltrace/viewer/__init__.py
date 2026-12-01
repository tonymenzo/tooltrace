"""The viewer: one stylesheet and one script, used two ways.

``viewer.css`` and ``viewer.js`` (plain JavaScript, no library, no build
step) are the whole viewer. A host application serves them as static files
(``assets()`` says where they are) and mounts the viewer in an element of its
own page::

    TooltraceViewer.mount(element, {data} | {url}, options)

``render`` makes the record's standalone ``index.html`` from the same two
files: both inlined with the record's data, so it opens from disk with no
server and no network.

``data`` is what either takes: the record's graph with its file index
compacted. ``tooltrace.session.viewer_data`` builds it for a hylo session
without writing a record.
"""

from __future__ import annotations

import html as _html
import json
from pathlib import Path
from typing import Any, Dict, List

HERE = Path(__file__).resolve().parent
CSS_FILE = "viewer.css"
JS_FILE = "viewer.js"
# The element the script mounts into when it finds it (the standalone page).
ROOT_ID = "tooltrace-root"
DATA_ID = "tooltrace-data"

_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="generator" content="tooltrace export">
<title>{title} · tooltrace</title>
<style>
{css}
</style>
</head>
<body class="tooltrace-page">
<script>try {{ if (localStorage.getItem("tooltrace-theme") === "light") document.body.dataset.theme = "light"; }} catch (_) {{}}</script>
<div id="{root}" data-tooltrace-standalone></div>
<script type="application/json" id="{data_id}">{data}</script>
<script>
{js}
</script>
</body>
</html>
"""


def assets() -> Dict[str, Any]:
    """Where the viewer's static files are, for a host to serve: ``{"dir":
    Path, "css": Path, "js": Path, "files": ["viewer.css", "viewer.js"],
    "global": "TooltraceViewer", "root_class": "tooltrace"}``. Serve the two
    files from one origin with the page (``style-src 'self'`` and
    ``script-src 'self'`` are enough; the script uses no ``eval`` and adds no
    inline script or handler attribute)."""
    return {"dir": HERE, "css": HERE / CSS_FILE, "js": HERE / JS_FILE,
            "files": [CSS_FILE, JS_FILE], "global": "TooltraceViewer", "root_class": "tooltrace"}


def _asset(name: str) -> str:
    return (HERE / name).read_text(encoding="utf-8")


def compact_files(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """files.json rows as ``{"dirs": [...], "rows": [[dir index, name, bytes,
    sha256, mtime, origin, generator, basis, node, copied, present,
    before_trace, copy_redacted], ...]}``: directories are shared, which halves the size for
    a sandbox of tens of thousands of files."""
    dirs: Dict[str, int] = {}
    out = []
    for r in rows:
        d, _, name = r["path"].rpartition("/")
        i = dirs.setdefault(d, len(dirs))
        gen = (r.get("generated_by") or [None])[0]
        out.append([i, name, r.get("bytes"), r.get("sha256"), r.get("mtime"), r.get("origin"),
                    gen, r.get("basis"), r.get("node"), 1 if r.get("copied") else 0,
                    1 if r.get("present") else 0, 1 if r.get("before_trace") else 0,
                    1 if r.get("copy_redacted") else 0])
    return {"dirs": list(dirs), "rows": out}


def data(trace_doc: Dict[str, Any], file_rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """What the viewer takes: ``{"meta", "nodes", "edges", "files"}`` from a
    record's ``trace.json`` document and its ``files.json`` rows."""
    return {"meta": trace_doc.get("meta", {}), "nodes": trace_doc.get("nodes", []),
            "edges": trace_doc.get("edges", []), "files": compact_files(file_rows)}


def embed_json(obj: Any) -> str:
    """JSON safe inside a ``<script>`` element: no ``</`` and no ``<!--``."""
    s = json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str)
    return s.replace("<!--", "\\u003c!--").replace("</", "<\\/")


def render(trace_doc: Dict[str, Any], file_rows: List[Dict[str, Any]]) -> str:
    """The standalone page: the stylesheet, the data and the script inlined.
    It is dark from its first paint; a reader's remembered choice of light is
    put on the body by a one-line script before anything is drawn."""
    d = data(trace_doc, file_rows)
    meta = d["meta"]
    title = _html.escape(str(meta.get("title") or meta.get("session") or "trace"))
    js = _asset(JS_FILE).replace("</script", "<\\/script")
    return _PAGE.format(title=title, css=_asset(CSS_FILE), root=ROOT_ID, data_id=DATA_ID,
                        data=embed_json(d), js=js)
