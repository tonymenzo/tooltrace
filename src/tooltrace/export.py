"""``tooltrace export``: a finished (or crashed, or killed) run's trace
directory as a self-contained, shareable record.

Offline: reads ``agents.jsonl``, ``calls.jsonl`` and, when present,
``messages.jsonl`` from the trace directory; optionally hashes a sandbox and
reads shell commands from harness transcripts (``importers``). Writes::

    <record>/
      index.html    the viewer, data inlined; opens from disk
      trace.json    nodes and edges (schema tooltrace-record/1)
      prov.json     the same graph as W3C PROV-JSON
      files.json    every file: path, size, hash, the node that generated it
      files/        copies of small files, at their sandbox-relative paths

See ``docs/FORMAT.md`` for the formats and the PROV mapping.
"""

from __future__ import annotations

import bisect
import hashlib
import json
import os
import re
import shutil
import stat as statmod
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from .entries import _arg_strings, sha256_file
from .spec import AGENTS_FILE, COMMANDS_FILE, RECORD_SCHEMA, CALLS_FILE, FILES_SCHEMA, MESSAGES_FILE

DEFAULT_COPY_LIMIT = 1024 * 1024          # bytes per copied file
DEFAULT_COPY_TOTAL = 256 * 1024 * 1024    # bytes copied in all
COPY_MODES = ("graph", "all", "none")
PROV_NS = "urn:tooltrace:"

# A file whose mtime falls in [start - BEFORE, end + AFTER] of an activity
# was written during it. ``AFTER`` covers the entry being written after the
# tool returns; ``BEFORE`` only clock granularity.
SLACK_BEFORE = 0.5
SLACK_AFTER = 1.0
MAX_NAMED_PER_COMMAND = 40
SCRIPT_EXTS = {".py", ".sh", ".bash", ".zsh", ".jl", ".r", ".R", ".m", ".wl", ".wls",
               ".C", ".cc", ".cpp", ".cxx", ".pl", ".rb", ".js", ".mjs", ".mg5",
               ".cmnd", ".ipynb", ".f", ".f90", ".tex", ".mac"}
_TOKEN_RE = re.compile(r"[^\s\"'`<>()\[\]{},;|&=]+")
# Write targets in a command: shell redirections, tee, -o/--output, and the
# usual Python writes in an inline script.
_TARGET_RES = [
    re.compile(r"(?:^|[\s;&|])(?:\d?>>?|&>)\s*([^\s;&|<>()'\"]+)"),
    re.compile(r"\btee\s+(?:-a\s+)?([^\s;&|<>()'\"]+)"),
    re.compile(r"(?:\s-o|--output|--out)[=\s]+([^\s;&|<>()'\"]+)"),
    re.compile(r"open\(\s*[rf]?['\"]([^'\"]+)['\"]\s*,\s*['\"][wax]"),
    re.compile(r"(?:savefig|to_csv|to_json|savetxt|save|dump_json|write_json)\(\s*[rf]?['\"]([^'\"]+)['\"]"),
    re.compile(r"Path\(\s*[rf]?['\"]([^'\"]+)['\"]\s*\)\.write_(?:text|bytes)"),
]
_CD_RE = re.compile(r"(?:^|[;&|(]\s*|\bthen\s+|\bdo\s+)cd\s+(\"[^\"]+\"|'[^']+'|[^\s;&|)]+)")


class ExportError(RuntimeError):
    pass


# ── reading ────────────────────────────────────────────────────────────


# ``"trace_call": "c-…"`` in a job's status, as plain or as escaped JSON.
_JOB_CALL = re.compile(r'\\?"trace_call\\?"\s*:\s*\\?"(c-[0-9a-f]{6,})')

def _read_counting(path: Path) -> Tuple[List[Dict[str, Any]], int]:
    """Entries and the number of torn or non-object lines skipped."""
    out: List[Dict[str, Any]] = []
    bad = 0
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                s = line.strip()
                if not s:
                    continue
                try:
                    rec = json.loads(s)
                except ValueError:
                    bad += 1
                    continue
                if isinstance(rec, dict):
                    out.append(rec)
                else:
                    bad += 1
    except FileNotFoundError:
        pass
    return out, bad


def _epoch(ts: Any) -> Optional[float]:
    from .importers.common import epoch
    return epoch(ts)


def _iso(t: Optional[float]) -> Optional[str]:
    from .importers.common import iso
    return iso(t)


def parse_size(text: str) -> int:
    """``1MB``, ``500k``, ``2G``, ``1048576`` -> bytes (binary multiples)."""
    s = str(text).strip().lower().replace("ib", "").rstrip("b")
    mult = 1
    if s and s[-1] in "kmgt":
        mult = 1024 ** ("kmgt".index(s[-1]) + 1)
        s = s[:-1]
    try:
        return int(float(s) * mult)
    except ValueError:
        raise ValueError(f"not a size: {text!r} (try 1MB, 500k, 0)")


# ── the sandbox ────────────────────────────────────────────────────────


def _sha256(path: str) -> Optional[str]:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
    except OSError:
        return None
    return h.hexdigest()


def scan_sandbox(root: Path, *, hash_limit: Optional[int] = None,
                 known: Optional[Dict[Tuple[str, int, str], str]] = None,
                 progress: Optional[Callable[[str], None]] = None) -> Dict[str, Dict[str, Any]]:
    """``{relative path: {bytes, mtime (epoch), sha256}}`` for every regular
    file under ``root`` (symlinks are not followed). Hashes reuse ``known``
    (path, bytes, mtime ISO) -> sha256 from the call entries where they match;
    files over ``hash_limit`` are listed without a hash."""
    files: Dict[str, Dict[str, Any]] = {}
    root_s = str(root)
    for dirpath, dirnames, filenames in os.walk(root_s, followlinks=False):
        for name in filenames:
            full = os.path.join(dirpath, name)
            try:
                st = os.lstat(full)
            except OSError:
                continue
            if not statmod.S_ISREG(st.st_mode):
                continue
            rel = os.path.relpath(full, root_s)
            files[rel] = {"bytes": st.st_size, "mtime": st.st_mtime, "sha256": None}
    todo = []
    for rel, e in files.items():
        if hash_limit is not None and e["bytes"] > hash_limit:
            continue
        hit = (known or {}).get((rel, e["bytes"], _iso(e["mtime"])))
        if hit:
            e["sha256"] = hit
        else:
            todo.append(rel)
    if progress and todo:
        total = sum(files[r]["bytes"] for r in todo)
        progress(f"hashing {len(todo)} sandbox files ({total / 1e6:.0f} MB)")
    def digest_of(rel: str) -> Optional[str]:
        # cached by path, size and mtime for the life of the process
        full = os.path.join(root_s, rel)
        try:
            return sha256_file(full, os.stat(full))
        except OSError:
            return None

    with ThreadPoolExecutor(max_workers=min(8, (os.cpu_count() or 2))) as ex:
        for rel, digest in zip(todo, ex.map(digest_of, todo)):
            files[rel]["sha256"] = digest
    return files


# ── the graph ──────────────────────────────────────────────────────────


class Graph:
    def __init__(self) -> None:
        self.nodes: Dict[str, Dict[str, Any]] = {}
        self.edges: List[Dict[str, Any]] = []
        self._edge_keys: Set[Tuple[str, str, str]] = set()

    def add(self, node: Dict[str, Any]) -> Dict[str, Any]:
        cur = self.nodes.get(node["id"])
        if cur is None:
            self.nodes[node["id"]] = node
            return node
        for k, v in node.items():
            if cur.get(k) is None and v is not None:
                cur[k] = v
        return cur

    def edge(self, kind: str, src: str, dst: str, **attrs: Any) -> None:
        key = (kind, src, dst)
        if key in self._edge_keys:
            return
        self._edge_keys.add(key)
        e = {"kind": kind, "from": src, "to": dst}
        e.update({k: v for k, v in attrs.items() if v is not None})
        self.edges.append(e)


def file_node_id(sha256: Optional[str], path: str, bytes_: Any = None, mtime: Any = None) -> str:
    """``f-`` and 12 hex digits of the content hash; a file without a hash
    gets ``f-p`` and 11 hex digits of its path, size and mtime."""
    if sha256:
        return "f-" + sha256[:12]
    key = f"{path}|{bytes_}|{mtime}"
    return "f-p" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:11]


def _ancestors(rel: str) -> List[str]:
    """``a/b/c.txt`` -> ``["a/b", "a"]`` (deepest first)."""
    parts = rel.split("/")[:-1]
    return ["/".join(parts[:i]) for i in range(len(parts), 0, -1)]


class _Resolver:
    """Map path-like strings from commands and arguments onto the sandbox."""

    def __init__(self, sandbox: Optional[Path], files: Dict[str, Dict[str, Any]],
                 aliases: Iterable[str] = ()):
        self.root = os.path.realpath(sandbox) if sandbox else None
        self.raw_root = str(sandbox) if sandbox else None
        # Other paths the sandbox was known by while the run went (a container's
        # mount point, a directory since moved): names under them land in it too.
        self.aliases = [a.rstrip(os.sep) for a in aliases
                        if a and a.rstrip(os.sep) and a.rstrip(os.sep) not in (self.root, self.raw_root)]
        self.files = files
        dirs: Set[str] = set()
        for rel in files:
            dirs.update(_ancestors(rel))
        self.dirs = dirs

    def rel(self, raw: str, cwds: Iterable[Optional[str]] = ()) -> Optional[str]:
        """Sandbox-relative path of ``raw`` if it lands inside the sandbox."""
        if not self.root or not raw or len(raw) > 4096 or "\0" in raw:
            return None
        raw = raw.strip()
        if raw.startswith("file://"):
            raw = raw[7:]
        raw = os.path.expanduser(raw)
        if self.aliases:
            raw = self.local(raw)
        cands = []
        if os.path.isabs(raw):
            cands.append(raw)
        else:
            for c in cwds:
                if c:
                    cands.append(os.path.join(self.local(c), raw))
            cands.append(os.path.join(self.root, raw))
        for c in cands:
            p = os.path.normpath(c)
            for root in {self.root, self.raw_root}:
                if root and (p == root or p.startswith(root.rstrip(os.sep) + os.sep)):
                    r = os.path.relpath(p, root)
                    if r == ".":
                        return "."
                    if r in self.files or r in self.dirs:
                        return r
        return None

    def local(self, path: str) -> str:
        """``path`` with an alias of the sandbox replaced by the sandbox."""
        for a in self.aliases:
            if path == a or path.startswith(a + os.sep):
                return self.root + path[len(a):]
        return path


def _merge_logged(cmds: List[Dict[str, Any]], logged: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Add the commands a harness logged in the trace (``commands.jsonl``) to
    those read from transcripts. A transcript's entry is richer (cwd, exit
    code, output), so it is kept and the log only fills what it lacks.

    Claude's tool-use ids give both the same command id. Codex's item ids
    (``item_5``) repeat, so the harness salts them its own way and a transcript
    reader another: there the two are matched by agent, command text and time
    (the same item id first), and the entry takes the id the harness logged,
    which is the one a note written during the run cites."""
    by_id = {c["id"]: c for c in cmds}
    counts: Dict[str, int] = {}
    for e in logged:
        counts[str(e.get("id"))] = counts.get(str(e.get("id")), 0) + 1
    loose: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for c in cmds:
        if not str(c.get("tool_use_id") or "").startswith("toolu_"):
            for key in _loose_keys(c):
                loose.setdefault(key, []).append(c)
    taken: Set[int] = set()
    for n, e in enumerate(logged):
        if not e.get("id") or not isinstance(e.get("command"), str) or not e.get("agent"):
            continue
        tid = str(e.get("tool_use_id") or "")
        if counts.get(str(e["id"]), 0) > 1 and tid and not tid.startswith("toolu_"):
            # A log written before hylo (then conjure) salted Codex item ids (item_5
            # repeats across threads and turns): give each its own id.
            e = dict(e, id="cmd-" + hashlib.sha256(
                f"{e['agent']}:{tid}:{e.get('ts_start')}:{n}".encode("utf-8")).hexdigest()[:10])
        prev = by_id.get(e["id"])
        if prev is None and not tid.startswith("toolu_"):
            t = _epoch(e.get("ts_start"))
            best = None
            for c in [c for key in _loose_keys(e) for c in loose.get(key, [])]:
                if id(c) in taken:
                    continue
                tc = _epoch(c.get("ts_start"))
                gap = abs(tc - t) if tc is not None and t is not None else 0.0
                if gap > 30.0:
                    continue
                key = (c.get("native_id") != tid, gap)
                if best is None or key < best[0]:
                    best = (key, c)
            if best is not None:
                prev = best[1]
                taken.add(id(prev))
                del by_id[prev["id"]]
                prev["id"] = e["id"]
                by_id[prev["id"]] = prev
        if prev is not None:
            for k in ("agent", "ts_start", "ts_end", "ok", "writes"):
                if not prev.get(k) and e.get(k):
                    prev[k] = e[k]
            prev["sources"] = sorted(set(prev.get("sources") or [prev.get("source")]) | {"trace"})
            continue
        by_id[e["id"]] = {"id": e["id"], "source": "trace", "session": e["agent"], "agent": e["agent"],
                          "writes": list(e.get("writes") or []),
                          "tool": e.get("tool") or "Bash", "tool_use_id": e.get("tool_use_id"),
                          "native_id": e.get("tool_use_id"), "cwd": e.get("cwd"),
                          "ts_start": e.get("ts_start"), "ts_end": e.get("ts_end"),
                          "command": e["command"], "ok": e.get("ok"), "exit_code": e.get("exit_code"),
                          "background": False, "attributed_by": "trace"}
    return sorted(by_id.values(), key=lambda c: (c.get("ts_start") or "", c["id"]))


def _loose_text(cmd: Any) -> str:
    """A command line without its quoting: two harnesses render the same
    command with different shell escapes (``$`` as ``'$'``, ``!`` as ``"'!``)."""
    return re.sub(r"\s+", " ", re.sub(r"[\"'\\]", "", str(cmd or ""))).strip()


def _loose_keys(c: Dict[str, Any]) -> List[Tuple[str, str]]:
    """What two views of one command share: its agent with its text, or with
    the files it writes (one harness says ``edit x``, another ``apply_patch x``)."""
    keys = [(str(c.get("agent")), _loose_text(c.get("command")))]
    if c.get("writes"):
        keys.append((str(c.get("agent")), "writes:" + "|".join(sorted(os.path.basename(str(w)) for w in c["writes"]))))
    return keys


def shell_targets(text: str) -> List[str]:
    """Files a command line names as write targets: redirections, ``tee``,
    ``-o``/``--output``, and the usual Python writes in an inline script."""
    out: List[str] = []
    for rx in _TARGET_RES:
        for m in rx.finditer((text or "")[:200000]):
            t = m.group(1).rstrip(".:,")
            if t and t not in out:
                out.append(t)
    return out


def _origin(origin: Any) -> Optional[Dict[str, Any]]:
    """What is kept of a call's ``origin``: its kind, the script and where it ran, its process."""
    if not isinstance(origin, dict) or not isinstance(origin.get("kind"), str):
        return None
    out: Dict[str, Any] = {"kind": origin["kind"]}
    for key in ("script", "cwd"):
        if isinstance(origin.get(key), str) and origin[key]:
            out[key] = origin[key]
    if isinstance(origin.get("pid"), int) and not isinstance(origin.get("pid"), bool):
        out["pid"] = origin["pid"]
    return out


def runs_script(command: Any, script: str) -> bool:
    """Whether a shell command runs ``script`` (a file name, or ``<stdin>``), as
    against reading or writing it: an interpreter with the script after it on
    the same command, or the file itself as the command. The viewer in a chat
    (hylo) uses the same rule, so both attach a script's calls to one command."""
    # The command as it was written: its line breaks and quotes say what is run and what is only named.
    text = " ".join(str(part) for part in command) if isinstance(command, (list, tuple)) else (command if isinstance(command, str) else "")
    if not text or not script:
        return False
    if script == "<stdin>":
        return re.search(r"(?:^|[\s;&|(])python[\d.]*\s+-(?:\s|$)", text) is not None
    name = re.escape(script)
    interpreted = rf"(?:^|[\s;&|(])(?:python[\d.]*|bash|sh|zsh|node|uv\s+run)\s(?:[^\n;|&]*[\s/])?{name}(?![\w.-])"
    itself = rf"(?:^|[;&|(\n])\s*(?:[\w.-]*/)+{name}(?![\w.-])"
    return re.search(interpreted, text) is not None or re.search(itself, text) is not None


def link_script_calls(nodes: Dict[str, Dict[str, Any]], add_edge: Any) -> None:
    """Say which command ran each call a script made: ``ran_by`` on the call,
    and a ``ran`` edge from the command. The calls of one run (an agent, a
    script, a process) go to one command: the first that runs the script and
    ended no earlier than the run's last call, since a harness may report a
    command only when it ends; failing that the last that runs it and had
    ended before the run began (a script started and left running). A run no
    command accounts for is left unlinked."""
    runs: Dict[Tuple[Any, str, Any], List[Dict[str, Any]]] = {}
    for n in nodes.values():
        o = n.get("origin") if n.get("kind") == "call" else None
        if isinstance(o, dict) and o.get("kind") == "script" and o.get("script"):
            runs.setdefault((n.get("agent"), o["script"], o.get("pid")), []).append(n)
    if not runs:
        return
    by_agent: Dict[Any, List[Tuple[float, float, Dict[str, Any]]]] = {}
    for n in nodes.values():
        if n.get("kind") != "command" or n.get("builtin"):
            continue
        t0 = _epoch(n.get("ts_start"))
        if t0 is None:
            continue
        t1 = _epoch(n.get("ts_end"))
        by_agent.setdefault(n.get("agent"), []).append((t0, t1 if t1 is not None else t0, n))
    taken: Set[str] = set()
    for (agent, script, _pid), calls in sorted(runs.items(), key=lambda kv: min(_epoch(c.get("ts_start")) or 0.0 for c in kv[1])):
        base = script.rsplit("/", 1)[-1]
        starts = [t for t in (_epoch(c.get("ts_start")) for c in calls) if t is not None]
        ends = [t for t in (_epoch(c.get("ts_end")) or _epoch(c.get("ts_start")) for c in calls) if t is not None]
        if not starts:
            continue
        first, last = min(starts), max(ends or starts)
        candidates = sorted((c for c in by_agent.get(agent, []) if runs_script(c[2].get("command"), base)), key=lambda c: c[1])
        after = [c for c in candidates if c[1] >= last - 2.0 and c[0] <= last + 600.0 and c[2]["id"] not in taken]
        before = [c for c in candidates if c[1] <= first + 2.0 and c[2]["id"] not in taken]
        chosen = after[0] if after else (before[-1] if before else None)
        if chosen is None:
            continue
        cmd = chosen[2]
        taken.add(cmd["id"])
        for c in calls:
            c["ran_by"] = cmd["id"]
            add_edge("ran", cmd["id"], c["id"])
        cmd["ran_calls"] = len(calls)
        cmd["ran_script"] = base


def _carry_cwd(cmds: List[Dict[str, Any]], sandbox: Any) -> None:
    """Give a command its agent's working directory when its transcript has none.
    A harness with a persistent shell (Claude Code's Bash) keeps the directory a
    previous ``cd`` moved to, so a later ``cat > scripts/x.py`` is relative to it.
    Follows each session's ``cd`` commands in time order; a command so placed is
    marked ``cwd_inferred``."""
    last: Dict[str, str] = {}
    for cmd in sorted(cmds, key=lambda c: _epoch(c.get("ts_start")) or 0.0):
        key = str(cmd.get("session") or cmd.get("agent"))
        cwd = cmd.get("cwd")
        if not cwd and key in last:
            cmd["cwd"] = cwd = last[key]
            cmd["cwd_inferred"] = True
        base = cwd if cwd and os.path.isabs(cwd) else os.path.join(str(sandbox or ""), cwd or "")
        for m in _CD_RE.finditer(cmd.get("command") or ""):
            t = os.path.expanduser(m.group(1).strip("\"'"))
            if "$" in t or t == "-":
                break
            base = os.path.normpath(t if os.path.isabs(t) else os.path.join(base, t))
            last[key] = base


def _command_mentions(cmd: Dict[str, Any], res: _Resolver
                      ) -> Tuple[List[str], Set[str], Optional[str], Set[str]]:
    """Files and directories a command names (sandbox-relative), its script
    (the first named file with a script extension), and the files it names
    as write targets (redirections, ``tee``, ``-o``, inline ``open(…, "w")``)."""
    text = cmd.get("command") or ""
    cwd = cmd.get("cwd")
    cwd_abs = None
    if cwd:
        cwd_abs = res.local(cwd) if os.path.isabs(cwd) else os.path.join(res.root or "", cwd)
    cwds: List[Optional[str]] = [cwd_abs]
    for m in _CD_RE.finditer(text):
        target = m.group(1).strip("\"'")
        base = cwd_abs or res.root
        t = os.path.expanduser(target)
        cwds.insert(0, res.local(t) if os.path.isabs(t) else os.path.join(base or "", t))
    files: List[str] = []
    dirs: Set[str] = set()
    script = None
    seen = set()
    for c in cwds:
        r = res.rel(c) if c else None
        if r and r != "." and r in res.dirs:
            dirs.add(r)
    for w in cmd.get("writes") or []:
        r = res.rel(w, cwds)
        if r and r in res.files and r not in seen:
            seen.add(r)
            files.append(r)
    for m in _TOKEN_RE.finditer(text[:200000]):
        tok = m.group(0).rstrip(".:,!?")
        if len(tok) < 2 or "*" in tok or "$" in tok:
            continue
        if not ("/" in tok or re.search(r"\w\.\w{1,10}$", tok)):
            continue
        r = res.rel(tok, cwds)
        if not r or r == ".":
            continue
        if r in res.files:
            if r not in seen:
                seen.add(r)
                files.append(r)
                if script is None and os.path.splitext(r)[1] in SCRIPT_EXTS:
                    script = r
        elif r in res.dirs:
            dirs.add(r)
        if len(files) >= MAX_NAMED_PER_COMMAND:
            break
    targets: Set[str] = set()
    for t in shell_targets(text):
        r = res.rel(t, cwds)
        if r and r in res.files:
            targets.add(r)
            if r not in seen:
                seen.add(r)
                files.append(r)
    return files, dirs, script, targets


def account_names() -> List[str]:
    """Who ran the export: the login name, the home directory's last
    component, and the account's full name, where known (each at least 3
    characters)."""
    names: List[str] = []
    try:
        import getpass
        names.append(getpass.getuser())
    except Exception:
        pass
    names.append(Path.home().name)
    try:
        import pwd
        pw = pwd.getpwuid(os.getuid())
        names += [pw.pw_name, pw.pw_gecos.split(",")[0].strip()]
    except Exception:
        pass
    out: List[str] = []
    for n in names:
        if n and len(n) >= 3 and n not in out and n not in ("root", "user"):
            out.append(n)
    return out


def redaction_rules(*, sandbox: Optional[Path], trace_dir: Optional[Path],
                    extra: Iterable[str] = (), names: Optional[Iterable[str]] = None,
                    aliases: Iterable[str] = ()) -> Tuple[List[Tuple[str, str]], List[Tuple["re.Pattern[str]", str]]]:
    """Literal replacements (paths) and whole-word patterns (account names,
    ``--redact`` strings), applied in that order."""
    pairs: List[Tuple[str, str]] = []
    if sandbox is not None:
        pairs += [(str(sandbox), "<sandbox>"), (os.path.realpath(sandbox), "<sandbox>")]
        pairs += [(a, "<sandbox>") for a in aliases if a and len(a) > 3]
    if trace_dir is not None:
        pairs += [(str(trace_dir), "<trace>"), (os.path.realpath(trace_dir), "<trace>")]
    home = str(Path.home())
    if home and home != "/":
        pairs += [(home, "~"), (os.path.realpath(home), "~")]
    words: List[Tuple["re.Pattern[str]", str]] = []
    for n in (account_names() if names is None else names):
        words.append((re.compile(r"(?<![A-Za-z0-9_])" + re.escape(n) + r"(?![A-Za-z0-9_])"), "user"))
    for x in extra:
        if x:
            words.append((re.compile(re.escape(x)), "<redacted>"))
    return pairs, words


def _redact_text(v: str, pairs, words) -> str:
    for a, b in pairs:
        if a in v:
            v = v.replace(a, b)
    for rx, b in words:
        v = rx.sub(b, v)
    return v


def _redactor(pairs: List[Tuple[str, str]], words=()) -> Callable[[Any], Any]:
    pairs = [(a, b) for a, b in pairs if a and len(a) > 1]
    pairs.sort(key=lambda p: -len(p[0]))
    words = list(words)

    def red(v: Any) -> Any:
        if isinstance(v, str):
            return _redact_text(v, pairs, words)
        if isinstance(v, dict):
            return {k: red(x) for k, x in v.items()}
        if isinstance(v, list):
            return [red(x) for x in v]
        return v
    return red


# ── export ─────────────────────────────────────────────────────────────


def read_trace(trace_dir: Path) -> Dict[str, Any]:
    """A trace directory's entries: ``{"agents", "calls", "messages",
    "commands", "warnings", "torn"}`` (``torn``: some line was unreadable)."""
    trace_dir = Path(trace_dir)
    agent_events, bad_a = _read_counting(trace_dir / AGENTS_FILE)
    calls, bad_c = _read_counting(trace_dir / CALLS_FILE)
    messages, bad_m = _read_counting(trace_dir / MESSAGES_FILE)
    logged, bad_k = _read_counting(trace_dir / COMMANDS_FILE)
    warnings = []
    for n, name in ((bad_a, AGENTS_FILE), (bad_c, CALLS_FILE), (bad_m, MESSAGES_FILE), (bad_k, COMMANDS_FILE)):
        if n:
            warnings.append(f"{name}: {n} torn or unreadable line(s) skipped "
                            "(a writer killed mid-line)")
    return {"agents": agent_events, "calls": calls, "messages": messages, "commands": logged,
            "warnings": warnings, "torn": bool(bad_a or bad_c or bad_m)}


def export(
    trace_dir: Path,
    out: Path,
    *,
    sandbox: Optional[Path] = None,
    commands: Iterable[str] = (),
    copy_limit: int = DEFAULT_COPY_LIMIT,
    copy_total: int = DEFAULT_COPY_TOTAL,
    copy_mode: str = "graph",
    hash_limit: Optional[int] = None,
    redact: bool = True,
    redact_extra: Iterable[str] = (),
    force: bool = False,
    title: Optional[str] = None,
    progress: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """Write the record; return a summary (counts, sizes, warnings)."""
    t_begin = time.time()
    trace_dir = Path(trace_dir).expanduser().absolute()
    out = Path(out).expanduser().absolute()
    if copy_mode not in COPY_MODES:
        raise ExportError(f"copy mode must be one of {', '.join(COPY_MODES)}")
    if not ((trace_dir / CALLS_FILE).is_file() or (trace_dir / AGENTS_FILE).is_file()):
        raise ExportError(f"{trace_dir} is not a trace directory (no {CALLS_FILE} or {AGENTS_FILE})")
    if sandbox is not None:
        sandbox = Path(sandbox).expanduser().absolute()
        if not sandbox.is_dir():
            raise ExportError(f"--sandbox {sandbox} is not a directory")
    if out.exists() and any(out.iterdir()):
        if not force:
            raise ExportError(f"{out} exists and is not empty (use --force to replace the record there)")
        if not (out / "trace.json").is_file():
            raise ExportError(f"{out} is not a record (no trace.json); refusing to overwrite it")
        for name in ("index.html", "trace.json", "prov.json", "files.json"):
            (out / name).unlink(missing_ok=True)
        shutil.rmtree(out / "files", ignore_errors=True)

    b = build(read_trace(trace_dir), sandbox=sandbox, commands=commands, copy_to=out,
              copy_limit=copy_limit, copy_total=copy_total, copy_mode=copy_mode, hash_limit=hash_limit,
              redact=redact, redact_extra=redact_extra, title=title, trace_dir=trace_dir,
              session=(trace_dir.parent.name if trace_dir.name in ("trace", "traces", ".") else trace_dir.name),
              progress=progress)
    trace_doc, rows, meta = b["trace"], b["files"], b["trace"]["meta"]
    out.mkdir(parents=True, exist_ok=True)
    _dump(out / "trace.json", trace_doc)
    _dump(out / "files.json", {"schema": FILES_SCHEMA, "sandbox": meta["sandbox"], "files": rows})
    _dump(out / "prov.json", to_prov(trace_doc["nodes"], trace_doc["edges"]))
    from .viewer import render
    (out / "index.html").write_text(render(trace_doc, rows), encoding="utf-8")

    sizes = {name: (out / name).stat().st_size
             for name in ("index.html", "trace.json", "prov.json", "files.json")}
    total = sum(sizes.values()) + meta["counts"]["copied_bytes"]
    return {"out": str(out), "meta": meta, "sizes": sizes, "record_bytes": total,
            "seconds": round(time.time() - t_begin, 1),
            "sessions": [(s.source, s.session, getattr(s, "attributed_by", None)) for s in b["sessions"]]}


def build(
    entries: Dict[str, Any],
    *,
    sandbox: Optional[Path] = None,
    commands: Iterable[str] = (),
    command_entries: Optional[List[Dict[str, Any]]] = None,
    copy_to: Optional[Path] = None,
    copy_limit: int = DEFAULT_COPY_LIMIT,
    copy_total: int = DEFAULT_COPY_TOTAL,
    copy_mode: str = "graph",
    hash_limit: Optional[int] = None,
    redact: bool = True,
    redact_extra: Iterable[str] = (),
    title: Optional[str] = None,
    session: Optional[str] = None,
    trace_dir: Optional[Path] = None,
    live: bool = False,
    progress: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """The record's graph and file index from a trace's entries
    (``read_trace``), in memory: ``{"trace": {schema, meta, nodes, edges},
    "files": [rows], "sessions": [...]}``. With ``copy_to`` the small files are
    copied under it as ``export`` does; without, nothing is written anywhere.

    ``command_entries`` are transcript commands already read (see
    ``importers.commands.collect``), used instead of reading ``commands``.
    ``live`` says the run was still going: agents with no end are expected."""
    say = progress or (lambda _m: None)
    if copy_mode not in COPY_MODES:
        raise ExportError(f"copy mode must be one of {', '.join(COPY_MODES)}")
    if sandbox is not None:
        sandbox = Path(sandbox).expanduser().absolute()
    warnings: List[str] = list(entries.get("warnings") or [])
    agent_events = list(entries.get("agents") or [])
    messages = list(entries.get("messages") or [])
    logged = list(entries.get("commands") or [])
    calls = [c for c in (entries.get("calls") or []) if c.get("id")]

    g = Graph()
    agents: Dict[str, Dict[str, Any]] = {}

    def agent(aid: str, **fields: Any) -> Dict[str, Any]:
        a = agents.get(aid)
        if a is None:
            a = agents[aid] = g.add({"id": aid, "kind": "agent", "label": None, "parent": None,
                                     "model": None, "engine": None, "harness": None,
                                     "ts_start": None, "ts_end": None})
        for k, v in fields.items():
            if v is not None and a.get(k) is None:
                a[k] = v
        return a

    for e in agent_events:
        aid = e.get("id")
        if not aid:
            continue
        if e.get("event") == "agent_started":
            agent(aid, label=e.get("label"), parent=e.get("parent"), model=e.get("model"),
                  engine=e.get("engine"), harness=e.get("harness"), ts_start=e.get("ts"))
        elif e.get("event") == "agent_ended":
            agent(aid)["ts_end"] = e.get("ts")

    # ── messages: spawns (briefs), sends, terminations ──
    aliases: List[str] = []
    for i, m in enumerate(messages):
        ev, src, dst, ts = m.get("event"), m.get("from"), m.get("to"), m.get("ts")
        if ev == "spawn" and dst:
            a = agent(str(dst), label=m.get("label"), parent=src, model=m.get("model"),
                      engine=m.get("engine"), ts_start=ts)
            mid = f"m-spawn-{dst}"
            g.add({"id": mid, "kind": "message", "event": "spawn", "from": src, "to": dst, "ts": ts,
                   "label": m.get("label"), "role_prompt": m.get("role_prompt"),
                   "initial_message": m.get("initial_message"), "model": m.get("model"),
                   "engine": m.get("engine"), "toolkits": m.get("toolkits")})
            a["spawn"] = mid
            if isinstance(m.get("sandbox_dir"), str) and m["sandbox_dir"] not in aliases:
                aliases.append(m["sandbox_dir"])
            if src:
                agent(str(src))
                g.edge("spawned", str(src), str(dst), ts=ts)
                g.edge("sent", str(src), mid, ts=ts)
            g.edge("received", mid, str(dst), ts=ts)
        elif ev == "send":
            mid = "m-" + str(m.get("msg_id") or hashlib.sha256(
                json.dumps(m, sort_keys=True, default=str).encode()).hexdigest()[:10]).removeprefix("msg-")
            g.add({"id": mid, "kind": "message", "event": "send", "from": src, "to": dst, "ts": ts,
                   "body": m.get("body"), "msg_id": m.get("msg_id"), "thread_id": m.get("thread_id")})
            for who in (src, dst):
                if who:
                    agent(str(who))
            if src:
                g.edge("sent", str(src), mid, ts=ts)
            if dst:
                g.edge("received", mid, str(dst), ts=ts)
        elif ev == "terminate" and dst:
            a = agent(str(dst))
            a["terminated"] = {"ts": ts, "by": src, "cascade": m.get("cascade")}
            if a.get("ts_end") is None:
                a["ts_end"] = ts

    # ── calls ──
    for c in calls:
        aid = c.get("agent")
        if aid:
            agent(str(aid))
    known_hashes: Dict[Tuple[str, int, str], str] = {}
    for c in calls:
        for f in c.get("files") or []:
            if f.get("sha256") and f.get("path") and f.get("bytes") is not None and f.get("mtime"):
                known_hashes[(f["path"], f["bytes"], f["mtime"])] = f["sha256"]

    # ── sandbox ──
    sb_files: Dict[str, Dict[str, Any]] = {}
    if sandbox is not None:
        say(f"scanning {sandbox}")
        sb_files = scan_sandbox(sandbox, hash_limit=hash_limit, known=known_hashes, progress=say)
        aliases = [a for a in aliases if os.path.realpath(a) != os.path.realpath(sandbox)]
    res = _Resolver(sandbox, sb_files, aliases)

    # ── commands: the trace's own log, and transcripts ──
    cmds: List[Dict[str, Any]] = []
    sessions: List[Any] = []
    commands = list(commands)
    if command_entries is not None:
        cmds = [dict(c) for c in command_entries]
    elif commands:
        from .importers.commands import collect
        say("reading transcripts")
        cmds, notes, sessions = collect(commands, agents, calls)
        warnings += notes
    for cmd in cmds:
        a = agent(cmd["agent"])
        if a.get("label") is None and cmd["agent"].startswith(("ag-claude-", "ag-codex-", "ag-hylo-", "ag-conjure-")):
            a.update({"label": f"{cmd['source']} session {cmd['session'][:8]}",
                      "harness": cmd["source"], "placeholder": True})
    cmds = _merge_logged(cmds, logged)
    for cmd in cmds:
        agent(cmd["agent"])

    for aid, a in agents.items():
        if aid.startswith("@"):
            a.setdefault("external", True)
            if a.get("label") is None:
                a["label"] = aid.lstrip("@")
        elif a.get("label") is None and not any(e.get("id") == aid for e in agent_events):
            a["unregistered"] = True

    # ── what each command names; the two clocks ──
    _carry_cwd(cmds, sandbox)
    mentions: Dict[str, Tuple[List[str], Set[str], Optional[str], Set[str], Set[str]]] = {}
    gaps: List[float] = []
    if sandbox is not None:
        for cmd in cmds:
            if _epoch(cmd.get("ts_start")) is None:
                continue
            named, dirs, script, targets = _command_mentions(cmd, res)
            writes: Set[str] = set()
            for w in cmd.get("writes") or []:
                r = res.rel(w, [cmd.get("cwd")])
                if r:
                    writes.add(r)
            mentions[cmd["id"]] = (named, dirs, script, targets, writes)
            t1 = _epoch(cmd.get("ts_end"))
            if t1 is not None and cmd.get("ok") is not False:
                gaps += [sb_files[r]["mtime"] - t1 for r in (writes | targets) if r in sb_files]
    # File times are the filesystem's and log times the harness's. A run in a
    # container can have the two apart by a constant; the files the agents
    # wrote by name measure it, and every comparison below uses file times
    # moved onto the log's clock.
    from .importers.common import clock_offset
    offset, agree = clock_offset(gaps)
    if offset:
        warnings.append(f"file times are {abs(offset):.1f} s {'ahead of' if offset > 0 else 'behind'} "
                        f"the log's clock ({agree} files the agents wrote by name agree; a run in a "
                        "container): files are matched to calls and commands with that shift")
    for e in sb_files.values():
        e["t"] = e["mtime"] - offset

    # ── file versions ──
    files_by_id: Dict[str, Dict[str, Any]] = {}

    def file_node(path: str, sha: Optional[str], bytes_: Any, mtime_iso: Optional[str]) -> str:
        # A call's unhashed entry that matches the sandbox file takes its hash.
        if not sha and path in sb_files:
            e = sb_files[path]
            if e["sha256"] and e["bytes"] == bytes_ and _iso(e["mtime"]) == mtime_iso:
                sha = e["sha256"]
        fid = file_node_id(sha, path, bytes_, mtime_iso)
        n = files_by_id.get(fid)
        if n is None:
            n = files_by_id[fid] = g.add({"id": fid, "kind": "file", "sha256": sha,
                                          "bytes": bytes_, "paths": [], "mtime": mtime_iso})
        if path not in n["paths"]:
            n["paths"].append(path)
        return fid

    def sandbox_node(rel: str) -> str:
        e = sb_files[rel]
        return file_node(rel, e["sha256"], e["bytes"], _iso(e["mtime"]))

    for c in calls:
        cid = str(c["id"])
        t0, t1 = _epoch(c.get("ts_start")), _epoch(c.get("ts_end"))
        node = {"id": cid, "kind": "call", "agent": c.get("agent"), "toolkit": c.get("toolkit"),
                "version": c.get("version"), "tool": c.get("tool"), "ts_start": c.get("ts_start"),
                "ts_end": c.get("ts_end"), "ok": c.get("ok", True), "error": c.get("error"),
                "args": c.get("args"), "result": c.get("result"), "parent": c.get("parent")}
        if c.get("pending"):
            node["pending"] = True
        if c.get("tool_use_id"):
            node["tool_use_id"] = c["tool_use_id"]
        origin = _origin(c.get("origin"))
        if origin:
            # A call a script made, not the agent itself (toolbase records where a call came from).
            node["origin"] = origin
        g.add(node)
        if c.get("agent"):
            g.edge("called", str(c["agent"]), cid, ts=c.get("ts_start"))
        if c.get("parent"):
            g.edge("child_of", cid, str(c["parent"]))
        for f in c.get("files") or []:
            path = f.get("path")
            if not path:
                continue
            fid = file_node(path, f.get("sha256"), f.get("bytes"), f.get("mtime"))
            mt = _epoch(f.get("mtime"))
            gen = (mt is not None and t0 is not None and t1 is not None
                   and t0 - SLACK_BEFORE <= mt - offset <= t1 + SLACK_AFTER)
            if gen:
                g.edge("generated", cid, fid, basis="recorded")
            else:
                g.edge("used", cid, fid, basis="recorded")
    for c in calls:
        if c.get("parent") and str(c["parent"]) not in g.nodes:
            warnings.append(f"call {c['id']}: parent {c['parent']} has no entry")

    # ── command nodes, named files, scripts ──
    cmd_info: List[Tuple[Dict[str, Any], float, float, Set[str], Set[str], Set[str]]] = []
    for cmd in cmds:
        node = {k: v for k, v in cmd.items() if k != "kind"}
        node["kind"] = "command"
        g.add(node)
        g.edge("called", cmd["agent"], cmd["id"], ts=cmd.get("ts_start"))
        t0, t1 = _epoch(cmd.get("ts_start")), _epoch(cmd.get("ts_end"))
        if cmd["id"] not in mentions or t0 is None:
            continue
        named, dirs, script, targets, writes = mentions[cmd["id"]]
        end = t1 if t1 is not None else t0
        unmatched = []
        for rel in named:
            e = sb_files[rel]
            mt = e["t"]
            if rel in writes:
                if t0 - SLACK_BEFORE <= mt <= end + SLACK_AFTER + (30 if t1 is None else 0):
                    fid = sandbox_node(rel)
                    g.edge("generated", cmd["id"], fid, basis="named")
                else:
                    unmatched.append(rel)
                continue
            if mt < t0 - SLACK_BEFORE:
                g.edge("used", cmd["id"], sandbox_node(rel), basis="named", inferred=True)
            elif mt <= end + SLACK_AFTER and not cmd.get("builtin"):
                # Named and written in its window: a candidate generator. The
                # inference below picks among all candidates (two commands
                # issued together can both name it).
                sandbox_node(rel)
        if unmatched:
            node["writes_unmatched"] = unmatched
        if script and not cmd.get("builtin"):
            e = sb_files[script]
            node["script"] = {"path": script, "sha256": e["sha256"], "bytes": e["bytes"],
                              "changed_since": e["t"] > t0 + SLACK_AFTER}
        if not cmd.get("builtin"):
            # a harness tool that only looks (Read, Grep, Skill) writes nothing
            cmd_info.append((node, t0, t1 if t1 is not None else t0, dirs, set(named), targets))

    # ── inferred generation for sandbox files nothing generated directly ──
    # Candidates: commands whose window holds the file's mtime and that name
    # the file or one of its directories; calls whose window holds it and
    # whose arguments name one of its directories. The deepest named
    # directory wins, then the shortest window, then the latest start.
    acts: List[Tuple[float, float, str, Set[str], Set[str], Set[str]]] = []
    for node, t0, t1, dirs, named, targets in cmd_info:
        acts.append((t0, t1, node["id"], dirs, named, targets))
    if sandbox is not None:
        for c in calls:
            t0, t1 = _epoch(c.get("ts_start")), _epoch(c.get("ts_end"))
            if t0 is None or t1 is None:
                continue
            strs: List[str] = []
            _arg_strings(c.get("args") or {}, strs)
            head = (c.get("result") or {}).get("head") if isinstance(c.get("result"), dict) else None
            if isinstance(head, str):
                strs += [m.group(0).rstrip(".:,!?") for m in _TOKEN_RE.finditer(head[:20000])]
            dirs = set()
            for s in strs:
                r = res.rel(s)
                if r and r != "." and r in res.files:
                    # a tool writes beside the file it is given (a card's run
                    # directory, a script's figures)
                    r = os.path.dirname(r) or "."
                if r and r != "." and r in res.dirs:
                    dirs.add(r)
            if dirs:
                acts.append((t0, t1, str(c["id"]), dirs, set(), set()))
    acts.sort(key=lambda a: a[0])
    starts = [a[0] for a in acts]
    max_dur = max((a[1] - a[0] for a in acts), default=0.0)
    gen_by_path: Dict[str, Tuple[str, str]] = {}  # rel -> (generator id, basis)
    cand_by_path: Dict[str, List[str]] = {}

    def current_id(rel: str) -> str:
        e = sb_files[rel]
        return file_node_id(e["sha256"], rel, e["bytes"], _iso(e["mtime"]))

    # Sandbox paths whose current version some activity generated.
    direct_paths: Dict[str, str] = {}
    for e in g.edges:
        if e["kind"] == "generated":
            for p in files_by_id[e["to"]]["paths"]:
                if p in sb_files and current_id(p) == e["to"]:
                    direct_paths.setdefault(p, e["from"])
    if acts:
        say(f"matching {len(sb_files)} files to {len(acts)} activities")
        for rel, fe in sb_files.items():
            if rel in direct_paths:
                continue
            mt = fe["t"]
            hi = bisect.bisect_right(starts, mt + SLACK_BEFORE)
            best = None
            window_only = []
            anc = None
            for i in range(hi - 1, -1, -1):
                t0, t1, aid, dirs, named, targets = acts[i]
                if t0 < mt - max_dur - SLACK_AFTER:
                    break
                if mt > t1 + SLACK_AFTER:
                    continue
                if anc is None:
                    anc = _ancestors(rel)
                depth = 0
                if rel in targets:
                    depth = 2000
                elif rel in named:
                    depth = 1000
                else:
                    for j, a in enumerate(anc):
                        if a in dirs:
                            depth = len(anc) - j
                            break
                if depth == 0:
                    window_only.append(aid)
                    continue
                key = (depth, -(t1 - t0), t0)
                if best is None or key > best[0]:
                    best = (key, aid, depth)
            if best is not None:
                gen_by_path[rel] = (best[1], {2000: "target+mtime", 1000: "named+mtime"}.get(
                    best[2], "dir+mtime"))
            elif window_only:
                cand_by_path[rel] = window_only[:5]

    # Inferred edges for files already in the graph (named by some call or
    # command): only those versions are graph nodes; the rest stay in files.json.
    for rel, (aid, basis) in gen_by_path.items():
        e = sb_files[rel]
        fid = file_node_id(e["sha256"], rel, e["bytes"], _iso(e["mtime"]))
        if fid in files_by_id:
            g.edge("generated", aid, fid, basis=basis, inferred=True)

    # ── files.json ──
    edges_to: Dict[str, List[Dict[str, Any]]] = {}
    for e in g.edges:
        edges_to.setdefault(e["to"], []).append(e)

    def gens(fid: str) -> List[Dict[str, Any]]:
        return [e for e in edges_to.get(fid, []) if e["kind"] == "generated"]

    t_trace0 = min((t for t in (_epoch(c.get("ts_start")) for c in calls) if t), default=None)
    for a in agents.values():
        ta = _epoch(a.get("ts_start"))
        if ta is not None and (t_trace0 is None or ta < t_trace0):
            t_trace0 = ta

    rows: List[Dict[str, Any]] = []
    present_ids: Set[str] = set()
    for rel in sorted(sb_files):
        e = sb_files[rel]
        fid = current_id(rel)
        in_graph = fid in files_by_id
        if in_graph:
            present_ids.add(fid)
        row: Dict[str, Any] = {"path": rel, "bytes": e["bytes"], "mtime": _iso(e["mtime"]),
                               "sha256": e["sha256"], "node": fid if in_graph else None,
                               "present": True}
        gl = gens(fid) if in_graph else []
        if gl:
            row["generated_by"] = [x["from"] for x in gl]
            row["basis"] = gl[0].get("basis")
            row["origin"] = "inferred" if all(x.get("inferred") for x in gl) else "recorded"
        elif rel in gen_by_path:
            row["generated_by"] = [gen_by_path[rel][0]]
            row["basis"] = gen_by_path[rel][1]
            row["origin"] = "inferred"
        else:
            row["origin"] = "unknown"
            if rel in cand_by_path:
                row["candidates"] = cand_by_path[rel]
            if t_trace0 is not None and e["t"] < t_trace0:
                row["before_trace"] = True
        if in_graph:
            row["used_by"] = [x["from"] for x in edges_to.get(fid, []) if x["kind"] == "used"]
        rows.append(row)
    for fid, n in files_by_id.items():
        n["present"] = fid in present_ids
        if fid in present_ids:
            continue
        for p in n["paths"]:
            gl = gens(fid)
            row = {"path": p, "bytes": n["bytes"], "mtime": n["mtime"], "sha256": n["sha256"],
                   "node": fid, "present": False,
                   "origin": ("recorded" if gl else "unknown"),
                   "used_by": [x["from"] for x in edges_to.get(fid, []) if x["kind"] == "used"]}
            if gl:
                row["generated_by"] = [x["from"] for x in gl]
                row["basis"] = gl[0].get("basis")
            if sandbox is not None:
                row["note"] = ("not in the sandbox" if p not in sb_files
                               else "the sandbox holds a later version")
            rows.append(row)
    for fid, n in files_by_id.items():
        gl = gens(fid)
        n["origin"] = ("recorded" if any(not x.get("inferred") for x in gl)
                       else "inferred" if gl else "unknown")

    # ── redaction (paths, the account's names, --redact strings) ──
    if redact:
        r_pairs, r_words = redaction_rules(sandbox=sandbox, trace_dir=trace_dir, extra=redact_extra,
                                           aliases=aliases)
        r_pairs = sorted([(a, b) for a, b in r_pairs if a and len(a) > 1], key=lambda p: -len(p[0]))
        red = _redactor(r_pairs, r_words)
    else:
        r_pairs, r_words = [], []
        red = (lambda v: v)

    # ── copies ──
    copied = 0
    copied_bytes = 0
    skipped_total = 0
    if copy_to is not None and sandbox is not None and copy_mode != "none" and copy_limit > 0:
        out = Path(copy_to)
        out.mkdir(parents=True, exist_ok=True)
        for row in rows:
            if not row["present"] or row["bytes"] is None or row["bytes"] > copy_limit:
                continue
            if copy_mode == "graph":
                if not row.get("node"):
                    continue
            if copied_bytes + row["bytes"] > copy_total:
                skipped_total += 1
                continue
            src = sandbox / row["path"]
            dst = out / "files" / row["path"]
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                if redact:
                    data = src.read_bytes()
                    try:
                        text = data.decode("utf-8")
                    except UnicodeDecodeError:
                        text = None
                    if text is not None:
                        new = _redact_text(text, r_pairs, r_words)
                        dst.write_text(new, encoding="utf-8")
                        if new != text:
                            row["copy_redacted"] = True
                    elif any(a.encode() in data for a, _b in r_pairs) or any(
                            rx.search(data.decode("latin-1")) for rx, _b in r_words):
                        row["not_copied"] = "contains a redacted string"
                        continue
                    else:
                        dst.write_bytes(data)
                    shutil.copystat(src, dst)
                else:
                    shutil.copy2(src, dst)
            except OSError as exc:
                warnings.append(f"could not copy {row['path']}: {exc}")
                continue
            row["copied"] = "files/" + row["path"]
            copied += 1
            copied_bytes += row["bytes"]
            if row.get("node") and row["node"] in g.nodes:
                g.nodes[row["node"]].setdefault("copied", row["copied"])
        if skipped_total:
            warnings.append(f"{skipped_total} small file(s) not copied: the record reached "
                            f"its copy budget of {copy_total} bytes (--copy-total)")
    elif sandbox is None:
        warnings.append("no --sandbox: files are listed from the call entries only; "
                        "none copied, none of unknown origin detected")

    # ── checks for a killed run ──
    open_agents = [a["id"] for a in agents.values()
                   if a.get("ts_start") and not a.get("ts_end") and not a.get("external")]
    no_result = [c["id"] for c in cmds if c.get("ts_end") is None]
    pending = [c["id"] for c in calls if c.get("pending")]
    if open_agents and not live:
        warnings.append(f"{len(open_agents)} agent(s) never ended "
                        f"({', '.join(open_agents[:5])}{'…' if len(open_agents) > 5 else ''}): "
                        "the run was still going, crashed or was killed")
    if no_result:
        warnings.append(f"{len(no_result)} command(s) have no result in their transcript "
                        "(still running when the transcript ends)")
    if pending:
        warnings.append(f"{len(pending)} tool call(s) have no result in the log "
                        "(still running when it was read, or the run ended first)")
    # A background job's status names the call that ran inside it. A trace
    # rebuilt from a harness's logs has only the calls the agents made: the
    # ones inside jobs are in what toolbase captured, and nowhere else.
    have = {c["id"] for c in calls}
    inner: List[str] = []
    for n in [*calls, *cmds]:
        for part in (n.get("result"), n.get("output")):
            head = part.get("head") if isinstance(part, dict) else None
            for cid in _JOB_CALL.findall(head) if isinstance(head, str) else ():
                if cid not in have and cid not in inner:
                    inner.append(cid)
    if inner:
        warnings.append(f"{len(inner)} call(s) made inside background jobs are not in this trace "
                        f"({', '.join(inner[:5])}{'…' if len(inner) > 5 else ''}): a job's status names "
                        "them, and only the trace toolbase captured has them (give it as the trace "
                        "directory)")

    # ── which command ran each call a script made ──
    link_script_calls(g.nodes, g.edge)

    # ── assemble ──
    nodes = list(g.nodes.values())
    stamps = [t for n in nodes for t in (_epoch(n.get("ts_start")), _epoch(n.get("ts_end")),
                                          _epoch(n.get("ts"))) if t is not None]

    from . import __version__ as tt_version
    meta = {
        "title": title,
        "session": session,
        "exported_at": _iso(time.time()),
        "exporter": f"tooltrace {tt_version}",
        "start": _iso(min(stamps)) if stamps else None,
        "end": _iso(max(stamps)) if stamps else None,
        "sandbox": "<sandbox>" if (sandbox is not None and redact) else (str(sandbox) if sandbox else None),
        "commands": [red(s) for s in commands],
        "counts": {
            "agents": sum(1 for n in nodes if n["kind"] == "agent"),
            "calls": sum(1 for n in nodes if n["kind"] == "call"),
            "failed_calls": sum(1 for n in nodes if n["kind"] == "call" and not n.get("ok", True)
                                and not n.get("pending")),
            "pending_calls": len(pending),
            "commands": sum(1 for n in nodes if n["kind"] == "command"),
            "messages": sum(1 for n in nodes if n["kind"] == "message"),
            "file_nodes": len(files_by_id),
            "files": len(rows),
            # files written during the run that nothing accounts for; files
            # whose mtime predates the trace (templates copied with their
            # times kept) are counted apart
            "unknown_origin": sum(1 for r in rows if r["origin"] == "unknown" and r["present"]
                                  and not r.get("before_trace")),
            "before_trace": sum(1 for r in rows if r["origin"] == "unknown" and r["present"]
                                and r.get("before_trace")),
            "copied": copied, "copied_bytes": copied_bytes,
        },
        "options": {"copy_mode": copy_mode, "copy_limit": copy_limit, "copy_total": copy_total,
                    "hash_limit": hash_limit, "redact": redact,
                    "redacted": (["sandbox path", "trace path", "home directory", "account names"]
                                 + (["--redact strings"] if list(redact_extra) else [])) if redact else []},
        "live": bool(live),
        "complete": not (open_agents or entries.get("torn")),
        "warnings": [red(w) for w in warnings],
        "inference": {"slack_before_s": SLACK_BEFORE, "slack_after_s": SLACK_AFTER,
                      "clock_offset_s": offset},
    }
    nodes = red(nodes)
    rows = [{k: v for k, v in r.items() if v not in (None, [], False) or k in ("present", "sha256", "bytes")}
            for r in red(rows)]
    return {"trace": {"schema": RECORD_SCHEMA, "meta": meta, "nodes": nodes, "edges": g.edges},
            "files": rows, "sessions": sessions}


def _dump(path: Path, doc: Any) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, separators=(",", ":"), default=str)


# ── W3C PROV-JSON ──────────────────────────────────────────────────────


def _pv(v: Any) -> Any:
    """A PROV-JSON attribute value: strings, numbers and booleans as they
    are; anything structured as a JSON string."""
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    return json.dumps(v, ensure_ascii=False, default=str, sort_keys=True)


def _attrs(n: Dict[str, Any], skip: Iterable[str]) -> Dict[str, Any]:
    skip = set(skip) | {"id", "kind"}
    return {f"tb:{k}": _pv(v) for k, v in n.items() if k not in skip and v is not None}


def to_prov(nodes: List[Dict[str, Any]], edges: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The graph as a W3C PROV-JSON document (https://www.w3.org/submissions/prov-json/).

    agent -> ``agent`` (``prov:SoftwareAgent``, or ``prov:Person`` for
    ``@user``); call and command -> ``activity`` with ``prov:startTime`` and
    ``prov:endTime``; file and message -> ``entity``. Edges: called ->
    ``wasAssociatedWith``, used -> ``used``, generated -> ``wasGeneratedBy``,
    spawned -> ``actedOnBehalfOf`` (child on behalf of parent), child_of ->
    ``wasInformedBy``, sent -> ``wasAttributedTo``, received ->
    ``wasInfluencedBy`` (recipient by message). Everything else is a ``tb:``
    attribute.
    """
    def q(i: str) -> str:
        return "tb:" + i

    doc: Dict[str, Any] = {"prefix": {"tb": PROV_NS}, "agent": {}, "activity": {}, "entity": {}}
    for n in nodes:
        k = n["kind"]
        if k == "agent":
            a = {"prov:type": {"$": "prov:Person" if n.get("external") else "prov:SoftwareAgent",
                               "type": "prov:QUALIFIED_NAME"}}
            if n.get("label"):
                a["prov:label"] = str(n["label"])
            a.update(_attrs(n, ("label",)))
            doc["agent"][q(n["id"])] = a
        elif k in ("call", "command"):
            a = {"prov:type": {"$": "tb:ToolCall" if k == "call" else "tb:ShellCommand",
                               "type": "prov:QUALIFIED_NAME"},
                 "prov:label": str(n.get("tool") if k == "call" else (n.get("command") or "")[:120])}
            if n.get("ts_start"):
                a["prov:startTime"] = n["ts_start"]
            if n.get("ts_end"):
                a["prov:endTime"] = n["ts_end"]
            a.update(_attrs(n, ("ts_start", "ts_end")))
            doc["activity"][q(n["id"])] = a
        elif k == "file":
            a = {"prov:type": {"$": "tb:File", "type": "prov:QUALIFIED_NAME"}}
            if n.get("paths"):
                a["prov:location"] = n["paths"][0]
                a["prov:label"] = n["paths"][0].rsplit("/", 1)[-1]
            a.update(_attrs(n, ()))
            doc["entity"][q(n["id"])] = a
        elif k == "message":
            a = {"prov:type": {"$": "tb:Spawn" if n.get("event") == "spawn" else "tb:Message",
                               "type": "prov:QUALIFIED_NAME"}}
            body = n.get("body") if n.get("event") != "spawn" else n.get("initial_message")
            if body:
                a["prov:value"] = str(body)
            a.update(_attrs(n, ()))
            doc["entity"][q(n["id"])] = a

    rel: Dict[str, Dict[str, Any]] = {}
    for i, e in enumerate(edges):
        k, s, d = e["kind"], q(e["from"]), q(e["to"])
        extra = {f"tb:{x}": _pv(v) for x, v in e.items() if x not in ("kind", "from", "to", "ts")}
        if k == "called":
            r, body = "wasAssociatedWith", {"prov:activity": d, "prov:agent": s}
        elif k == "used":
            r, body = "used", {"prov:activity": s, "prov:entity": d}
        elif k == "generated":
            r, body = "wasGeneratedBy", {"prov:entity": d, "prov:activity": s}
        elif k == "spawned":
            r, body = "actedOnBehalfOf", {"prov:delegate": d, "prov:responsible": s}
        elif k == "child_of":
            r, body = "wasInformedBy", {"prov:informed": s, "prov:informant": d}
        elif k == "ran":
            r, body = "wasInformedBy", {"prov:informed": d, "prov:informant": s}
        elif k == "sent":
            r, body = "wasAttributedTo", {"prov:entity": d, "prov:agent": s}
        elif k == "received":
            r, body = "wasInfluencedBy", {"prov:influencee": d, "prov:influencer": s}
        else:
            continue
        if e.get("ts") and r in ("used", "wasGeneratedBy"):
            body["prov:time"] = e["ts"]
        body.update(extra)
        rel.setdefault(r, {})[f"_:e{i}"] = body
    doc.update(rel)
    return {k: v for k, v in doc.items() if v}
