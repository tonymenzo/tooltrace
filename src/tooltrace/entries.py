"""Building ``toolbase-call/1`` entries outside toolbase: argument
sanitising, result digests and the files a call names. Used by the importers
that turn other logs (hylo sessions) into trace directories. The rules
match toolbase's capture so imported and captured traces read the same.
Stdlib only.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Union

from .spec import CALL_SCHEMA, RESULT_HEAD_CHARS

PathLike = Union[str, os.PathLike]
DEFAULT_HASH_LIMIT = 100 * 1024 * 1024
ARG_STR_MAX = 16 * 1024
MAX_FILES_PER_CALL = 200
_MAX_PATH_LEN = 4096
_RESULT_SCAN_CHARS = 1024 * 1024
_MAX_RESULT_TOKENS = 1000

SECRET_KEYS = frozenset({"password", "passwd", "pwd", "token", "api_key", "apikey", "key",
                         "secret", "auth", "credential"})
REDACTED = "***REDACTED***"


def _iso(epoch: float) -> str:
    return (datetime.fromtimestamp(epoch, tz=timezone.utc)
            .isoformat(timespec="milliseconds").replace("+00:00", "Z"))


def is_secret_key(key: str) -> bool:
    k = str(key).lower()
    return any(s in k for s in SECRET_KEYS)


def sanitize_args(args: Dict[str, Any], max_str: Optional[int] = ARG_STR_MAX) -> Dict[str, Any]:
    """Secret-looking keys redacted, whole lists kept, long strings cut."""
    def val(v: Any) -> Any:
        if isinstance(v, str):
            if max_str is not None and len(v) > max_str:
                return v[:max_str] + f"...[truncated {len(v) - max_str} chars]"
            return v
        if isinstance(v, (int, float, bool, type(None))):
            return v
        if isinstance(v, (list, tuple)):
            return [val(x) for x in v]
        if isinstance(v, dict):
            return {k: (REDACTED if is_secret_key(k) else val(x)) for k, x in v.items()}
        return f"<{type(v).__name__}>"
    return {k: (REDACTED if is_secret_key(k) else val(v)) for k, v in (args or {}).items()}


def result_digest(text: Any) -> Dict[str, Any]:
    s = "" if text is None else (text if isinstance(text, str) else str(text))
    return {"sha256": hashlib.sha256(s.encode("utf-8", "replace")).hexdigest(),
            "head": s[:RESULT_HEAD_CHARS], "chars": len(s)}


def build_call_entry(*, id: str, agent: Optional[str], toolkit: Optional[str],
                      version: Optional[str], tool: str, args: Optional[Dict[str, Any]],
                      ok: bool, error: Optional[str], result: Any, ts_start: str, ts_end: str,
                      files: List[Dict[str, Any]], parent: Optional[str] = None) -> Dict[str, Any]:
    """One ``toolbase-call/1`` entry, keys in contract order."""
    return {"schema": CALL_SCHEMA, "id": id, "agent": agent, "ts_start": ts_start,
            "ts_end": ts_end, "toolkit": toolkit, "version": version, "tool": tool,
            "args": sanitize_args(args or {}), "ok": bool(ok), "error": error,
            "result": result_digest(result), "files": files, "parent": parent}


_TOKEN_RE = re.compile(r"[^\s\"'`<>()\[\]{},;|]+")
_TRAILING = ".:;,!?"
_hash_cache: Dict[tuple, str] = {}
_hash_cache_guard = threading.Lock()


def _arg_strings(value: Any, out: List[str], depth: int = 0) -> None:
    if depth > 8:
        return
    if isinstance(value, str):
        out.append(value)
    elif isinstance(value, dict):
        for v in value.values():
            _arg_strings(v, out, depth + 1)
    elif isinstance(value, (list, tuple)):
        for v in value:
            _arg_strings(v, out, depth + 1)


def _result_tokens(text: str) -> List[str]:
    out: List[str] = []
    for m in _TOKEN_RE.finditer(text[:_RESULT_SCAN_CHARS]):
        tok = m.group(0).rstrip(_TRAILING)
        if "=" in tok and "/" in tok.split("=", 1)[1]:
            tok = tok.split("=", 1)[1]  # key=path
        if len(tok) < 3:
            continue
        # A path has a separator or a dotted extension.
        if "/" in tok or re.search(r"\w\.\w{1,10}$", tok):
            out.append(tok)
            if len(out) >= _MAX_RESULT_TOKENS:
                break
    return out


def sha256_file(path: str, st: os.stat_result) -> str:
    key = (path, st.st_size, st.st_mtime_ns)
    with _hash_cache_guard:
        hit = _hash_cache.get(key)
    if hit:
        return hit
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    digest = h.hexdigest()
    with _hash_cache_guard:
        if len(_hash_cache) > 200000:
            _hash_cache.clear()
        _hash_cache[key] = digest
    return digest


def collect_files(
    args: Optional[Dict[str, Any]],
    result: Any,
    *,
    base: Optional[PathLike] = None,
    declared: Optional[Iterable[PathLike]] = None,
    hash_limit: int = DEFAULT_HASH_LIMIT,
    aliases: Iterable[str] = (),
) -> List[Dict[str, Any]]:
    """Regular files named in ``args``, ``result`` and ``declared`` that exist
    now. Relative names resolve against ``base``; a file under ``base`` is
    recorded relative to it, any other by its absolute path. ``aliases`` are
    other paths ``base`` was known by when the call ran (a container's mount
    point): a name under one is read under ``base``."""
    alias_list = [a.rstrip("/") for a in aliases if a and a.rstrip("/")]
    base_p = Path(base).expanduser() if base else Path.cwd()
    try:
        base_real = os.path.realpath(base_p)
    except OSError:
        base_real = str(base_p)
    candidates: List[str] = []
    if declared:
        candidates.extend(os.fspath(p) for p in declared)
    _arg_strings(args or {}, candidates)
    if isinstance(result, str) and result:
        candidates.extend(_result_tokens(result))

    out: List[Dict[str, Any]] = []
    seen = set()
    for raw in candidates:
        if len(out) >= MAX_FILES_PER_CALL:
            break
        if not raw or len(raw) > _MAX_PATH_LEN or "\n" in raw or "\0" in raw:
            continue
        if raw.startswith("file://"):
            raw = raw[len("file://"):]
        p = os.path.expanduser(raw.strip())
        for a in alias_list:
            if p == a or p.startswith(a + "/"):
                p = str(base_p) + p[len(a):]
                break
        full = p if os.path.isabs(p) else os.path.join(base_p, p)
        try:
            st = os.stat(full)
        except (OSError, ValueError):
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        real = os.path.realpath(full)
        if real in seen:
            continue
        seen.add(real)
        if real == base_real or real.startswith(base_real.rstrip(os.sep) + os.sep):
            shown = os.path.relpath(real, base_real)
        else:
            shown = os.path.abspath(full)
        entry: Dict[str, Any] = {"path": shown, "bytes": st.st_size,
                                 "mtime": _iso(st.st_mtime), "sha256": None}
        if st.st_size <= hash_limit:
            try:
                entry["sha256"] = sha256_file(real, st)
            except OSError:
                pass
        out.append(entry)
    return out


