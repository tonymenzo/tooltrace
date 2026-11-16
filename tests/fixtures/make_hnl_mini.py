"""Build the ``hnl-mini`` test fixture from a finished Conjure run (test data
only; the run is read, never written).

    python tests/fixtures/make_hnl_mini.py <run> tests/fixtures/hnl-mini [--per-agent 3]

It imports the run's session with ``tooltrace import conjure`` (the real
importer), then keeps the first few toolkit calls and commands per agent,
copies the small files those calls name into ``sandbox/`` (with their original
mtimes in ``sandbox_mtimes.json``, since git does not keep mtimes), writes
trimmed Conjure, Claude Code and Codex transcripts beside them, and replaces
home-directory paths and the account's names throughout.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from tooltrace.importers.conjure import import_session  # noqa: E402

FAKE_HOME = "/home/user"
FAKE_RUN = "/home/user/runs/hnl"
CALL_RE = re.compile(r"^(?:mcp__toolbase__)?([a-z][a-z0-9_]*)__([A-Z]\w*)$")


def jsonl(path):
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
    return out


def write_jsonl(path, recs):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for r in recs:
            f.write(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n")


class Scrub:
    def __init__(self, run: Path, on: bool):
        self.on = on
        self.pairs = [(str(run), FAKE_RUN), (str(Path.home()), FAKE_HOME)]
        # The account's full name and login (note authors, `ls -l` owners).
        try:
            import pwd
            pw = pwd.getpwuid(os.getuid())
            names = [n for n in (pw.pw_gecos.split(",")[0], pw.pw_name) if n and len(n) > 2]
        except (ImportError, KeyError):
            names = []
        self.names = [re.compile(r"\b" + re.escape(n) + r"\b") for n in names]

    def __call__(self, v):
        if not self.on:
            return v
        if isinstance(v, str):
            for a, b in self.pairs:
                v = v.replace(a, b)
            for rx in self.names:
                v = rx.sub("user", v)
            return v
        if isinstance(v, dict):
            return {k: self(x) for k, x in v.items()}
        if isinstance(v, list):
            return [self(x) for x in v]
        return v


def convert(run: Path, out: Path, per_agent: int = 3):
    sess_dir = next((run / "conjure-native" / "sessions").iterdir())
    sandbox = run / "workspace"
    scrub = Scrub(run, True)
    tmp = Path(tempfile.mkdtemp())
    import_session(sess_dir, tmp, sandbox=sandbox)
    agents, messages = jsonl(tmp / "agents.jsonl"), jsonl(tmp / "messages.jsonl")
    all_calls = jsonl(tmp / "calls.jsonl")
    shutil.rmtree(tmp)
    agent_logs = sorted((sess_dir / "agents").glob("ag-*.jsonl"))
    kept_ids, keep_calls = {}, set()
    for f in agent_logs:
        uses = {}
        for r in jsonl(f):
            if r.get("kind") == "stream_end":
                for tc in r.get("tool_calls") or []:
                    uses.setdefault(tc["id"], (r["ts"], tc))
        n_calls = n_cmds = 0
        keep = set()
        for tid, (_t0, tc) in sorted(uses.items(), key=lambda kv: kv[1][0]):
            if CALL_RE.match(tc["name"]):
                if n_calls < per_agent:
                    n_calls += 1
                    keep.add(tid)
                    keep_calls.add("c-" + hashlib.sha256(tid.encode()).hexdigest()[:10])
            elif tc["name"] in ("Bash", "shell", "Write", "Edit") and n_cmds < per_agent:
                n_cmds += 1
                keep.add(tid)
        kept_ids[f.stem] = keep
    calls = [c for c in all_calls if c["id"] in keep_calls]
    tdir = out / "trace"

    # ── trimmed fixture ──
    def cut(s, n=400):
        return s if not isinstance(s, str) or len(s) <= n else s[:n] + "…"

    for m in messages:
        for k in ("role_prompt", "initial_message", "body"):
            if k in m:
                m[k] = cut(m[k])
    sb = out / "sandbox"
    if sb.exists():
        shutil.rmtree(sb)
    mtimes = {}
    for c in calls:
        kept = []
        for e in c["files"]:
            if os.path.isabs(e["path"]):
                continue
            src = sandbox / e["path"]
            st = src.stat()
            if st.st_size > 16 * 1024:
                continue
            dst = sb / e["path"]
            dst.parent.mkdir(parents=True, exist_ok=True)
            try:
                data = src.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            dst.write_text(scrub(data), encoding="utf-8")
            mtimes[e["path"]] = st.st_mtime
            if e["sha256"] is not None:
                e["sha256"] = hashlib.sha256(dst.read_bytes()).hexdigest()
                e["bytes"] = dst.stat().st_size
            kept.append(e)
        c["files"] = kept
        c["result"]["head"] = cut(c["result"]["head"], 600)
        for k, v in list(c["args"].items()):
            c["args"][k] = cut(v, 600)
    (out / "sandbox_mtimes.json").write_text(json.dumps(mtimes, indent=1, sort_keys=True))
    write_jsonl(tdir / "agents.jsonl", scrub(agents))
    write_jsonl(tdir / "calls.jsonl", scrub(calls))
    write_jsonl(tdir / "messages.jsonl", scrub(messages))

    # Conjure agent logs, only the kept tool uses
    for f in agent_logs:
        keep = kept_ids[f.stem]
        recs = []
        for r in jsonl(f):
            if r.get("kind") == "stream_end":
                tcs = [dict(tc, args={k: cut(v, 600) for k, v in (tc.get("args") or {}).items()})
                       for tc in r.get("tool_calls") or [] if tc["id"] in keep]
                if tcs:
                    recs.append({"kind": "stream_end", "tool_calls": tcs, "ts": r["ts"]})
            elif r.get("kind") == "tool" and r["tool_call_id"] in keep:
                recs.append(dict(r, text=cut(r.get("text"), 300)))
        write_jsonl(out / "conjure" / "agents" / f.name, scrub(recs))

    # One Claude Code transcript (the build agent), only kept tool uses.
    proj = Path.home() / ".claude" / "projects" / ("-" + str(sandbox).strip("/").replace("/", "-"))
    build = next((a["id"] for a in agents if a.get("label") == "build"), None)
    for f in sorted(proj.glob("*.jsonl")):
        text = f.read_text(encoding="utf-8", errors="replace")
        if f"Address id:  `{build}`" not in text:
            continue
        keep = kept_ids.get(build, set())
        recs = [{"type": "api-request-shape", "sessionId": "sess-build",
                 "shape": {"system": [{"type": "text", "text": f"# Conjure agent\n- Address id:  `{build}`\n"}]}}]
        for line in text.splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            msg = r.get("message") if isinstance(r.get("message"), dict) else None
            if not msg or not isinstance(msg.get("content"), list) or r.get("type") not in ("assistant", "user"):
                continue
            parts = []
            for p in msg["content"]:
                if p.get("type") == "tool_use" and p.get("id") in keep:
                    parts.append({"type": "tool_use", "id": p["id"], "name": p["name"],
                                  "input": {k: cut(v, 600) for k, v in p["input"].items()}})
                elif p.get("type") == "tool_result" and p.get("tool_use_id") in keep:
                    parts.append({"type": "tool_result", "tool_use_id": p["tool_use_id"],
                                  "content": cut(p.get("content") if isinstance(p.get("content"), str) else "", 300),
                                  "is_error": bool(p.get("is_error"))})
            if parts:
                recs.append({"type": r["type"], "sessionId": "sess-build", "timestamp": r.get("timestamp"),
                             "cwd": r.get("cwd"), "isSidechain": False,
                             "message": {"role": msg.get("role"), "content": parts}})
        write_jsonl(out / "claude" / "sess-build.jsonl", scrub(recs))
        break

    # The Codex agent's rollout: a few command executions and one toolkit call.
    for f in sorted((run / "conjure-native" / "codex_homes").glob("ag-*/sessions/**/rollout-*.jsonl")):
        aid = f.relative_to(run / "conjure-native" / "codex_homes").parts[0]
        recs, n_exec, n_mcp = [], 0, 0
        for r in jsonl(f):
            p = r.get("payload") or {}
            if r.get("type") == "session_meta":
                recs.append({"timestamp": r["timestamp"], "type": "session_meta",
                             "payload": {"id": p.get("id"), "cwd": p.get("cwd"), "originator": p.get("originator")}})
            elif p.get("type") == "item_completed":
                it = p["item"]
                if it.get("type") == "CommandExecution" and n_exec < per_agent:
                    n_exec += 1
                    recs.append({"timestamp": r["timestamp"], "type": "event_msg", "payload": {
                        "type": "item_completed", "started_at_ms": p.get("started_at_ms"),
                        "completed_at_ms": p.get("completed_at_ms"),
                        "item": {k: (cut(v, 300) if k == "aggregated_output" else v) for k, v in it.items()
                                 if k in ("type", "id", "command", "cwd", "status", "aggregated_output", "exit_code")}}})
                elif it.get("type") == "McpToolCall" and it.get("server") != "conjure" and n_mcp < 1:
                    n_mcp += 1
                    recs.append({"timestamp": r["timestamp"], "type": "event_msg", "payload": {
                        "type": "item_completed", "started_at_ms": p.get("started_at_ms"),
                        "item": {"type": "McpToolCall", "id": it.get("id"), "server": it.get("server"),
                                 "tool": it.get("tool"),
                                 "arguments": {k: cut(v, 300) for k, v in (it.get("arguments") or {}).items()}}}})
        dst = out / "codex" / aid / "sessions" / f.relative_to(f.parents[3])
        write_jsonl(dst, scrub(recs))
    print(f"fixture in {out}: {len(calls)} calls, {len(messages)} messages, {len(mtimes)} sandbox files")



def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("run", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--per-agent", type=int, default=3)
    a = ap.parse_args()
    convert(a.run.resolve(), a.out, a.per_agent)


if __name__ == "__main__":
    main()
