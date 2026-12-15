"""hylo sessions as they are found in the wild: Codex's repeating item ids,
toolbase's call ids, harness tools, sessions run in a container, sessions
still running. Each case here was a defect seen on a real run."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from tooltrace.cli import main
from tooltrace.export import build, export, read_trace
from tooltrace.importers import codex as codex_reader
from tooltrace.importers import hylo_logs
from tooltrace.importers.common import clock_offset
from tooltrace.importers.hylo import HyloImportError, find_sandbox, find_session, import_session, read_session
from tooltrace.spec import ok, validate_dir

ROOT, KID = "ag-root0000001", "ag-kid00000001"


def _w(path: Path, recs):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in recs))


def _spawn(aid, ts, parent=None, engine="codex", sandbox=None, label=None):
    return {"kind": "spawn", "ts": ts, "payload": {
        "addr": {"id": aid}, "parent": {"id": parent} if parent else None,
        "spec": {"label": label or aid[3:7], "engine": engine, "model": "m", "role_prompt": "r",
                 "initial_message": None, "sandbox_dir": str(sandbox) if sandbox else None}}}


def _use(ts, tid, name, args=None):
    return {"kind": "stream_end", "ts": ts, "tool_calls": [{"id": tid, "name": name, "args": args or {}}]}


def _res(ts, tid, text="ok", failed=False):
    return {"kind": "tool", "tool_call_id": tid, "text": text, "failed": failed, "ts": ts}


def _session(tmp_path, journal, logs, name="s1", store=None):
    s = (store or tmp_path / "store") / "sessions" / name
    _w(s / "journal.jsonl", journal)
    (s / "agents").mkdir(parents=True, exist_ok=True)
    for aid, recs in logs.items():
        _w(s / "agents" / f"{aid}.jsonl", recs)
    return s


def _record(tmp_path, s, sb=None, **kw):
    r = import_session(s, tmp_path / "t", sandbox=sb, force=True)
    sb = sb or (Path(r["sandbox"]) if r["sandbox"] else None)
    out = tmp_path / "rec"
    export(tmp_path / "t", out, sandbox=sb, commands=[f"hylo:{s}"], force=True, redact=False, **kw)
    doc = json.loads((out / "trace.json").read_text())
    return r, doc, {n["id"]: n for n in doc["nodes"]}


def test_codex_item_ids_repeat_across_turns_and_agents(tmp_path):
    """``item_1`` is a shell command in one turn, a toolkit call in the next,
    and both again in another agent: nothing is dropped or merged."""
    s = _session(tmp_path, [_spawn(ROOT, 1000.0), _spawn(KID, 1001.0, ROOT)], {
        ROOT: [_use(1002, "item_1", "shell", {"command": "ls"}), _res(1003, "item_1"),
               _use(1004, "item_1", "heptapod__PDGSearch", {"query": "Z"}), _res(1005, "item_1", '{"n": 1}'),
               _use(1006, "item_1", "heptapod__PDGSearch", {"query": "W"}), _res(1007, "item_1", '{"n": 2}')],
        KID: [_use(1002, "item_1", "heptapod__PDGSearch", {"query": "H"}), _res(1003, "item_1", '{"n": 3}'),
              _use(1004, "item_1", "shell", {"command": "pwd"}), _res(1005, "item_1")],
    })
    r, doc, nodes = _record(tmp_path, s)
    assert r["calls"] == 3 and ok(validate_dir(tmp_path / "t")[1])
    calls = [n for n in nodes.values() if n["kind"] == "call"]
    assert sorted((c["agent"], c["args"]["query"], c["result"]["head"]) for c in calls) == [
        (KID, "H", '{"n": 3}'), (ROOT, "W", '{"n": 2}'), (ROOT, "Z", '{"n": 1}')]
    cmds = [n for n in nodes.values() if n["kind"] == "command"]
    assert sorted((c["agent"], c["command"]) for c in cmds) == [(KID, "pwd"), (ROOT, "ls")]
    assert len({n["id"] for n in calls + cmds}) == 5


def test_import_takes_toolbase_call_ids(tmp_path):
    """toolbase ends a result with the id of its own call entry: an import
    uses it, so a note's ``#c-…`` links open in an imported record too."""
    s = _session(tmp_path, [_spawn(ROOT, 1000.0, engine="claude_agent")], {ROOT: [
        _use(1001, "toolu_A", "mcp__toolbase__heptapod__PDGSearch", {"query": "Z"}),
        _res(1002, "toolu_A", '{"n": 1}\n[toolbase call c-0123456789]'),
        _use(1003, "toolu_B", "mcp__toolbase__heptapod__PDGSearch", {"query": "W"}),
        _res(1004, "toolu_B", "Error: no\n[toolbase call c-00000000ab]"),
        _use(1005, "toolu_C", "mcp__toolbase__heptapod__PDGSearch", {"query": "H"}),
        _res(1006, "toolu_C", "plain")]})
    r = read_session(s)
    by = {c["args"]["query"]: c for c in r["calls"]}
    assert by["Z"]["id"] == "c-0123456789"
    assert by["Z"]["result"] == {"sha256": hashlib.sha256(b'{"n": 1}').hexdigest(), "head": '{"n": 1}', "chars": 8}
    assert by["W"]["id"] == "c-00000000ab" and by["W"]["ok"] is False and by["W"]["error"] == "Error: no"
    assert by["H"]["id"] == "c-" + hashlib.sha256(b"toolu_C").hexdigest()[:10]


def test_harness_tools_are_shown_and_refused_calls_are_not_calls(tmp_path):
    sb = tmp_path / "work"
    sb.mkdir()
    (sb / "notes.md").write_text("n\n")
    os.utime(sb / "notes.md", (900.0, 900.0))
    s = _session(tmp_path, [_spawn(ROOT, 1000.0, engine="claude_agent", sandbox=sb)], {ROOT: [
        _use(1001, "toolu_1", "Read", {"file_path": str(sb / "notes.md")}), _res(1002, "toolu_1", "n"),
        _use(1003, "toolu_2", "Skill", {"skill": "phenomaton__assay"}), _res(1004, "toolu_2"),
        _use(1005, "toolu_3", "Send", {"to": "x"}), _res(1006, "toolu_3"),
        _use(1007, "toolu_4", "Send", {"to": "y"}), _res(1008, "toolu_4", "<tool_use_error>no</tool_use_error>", True),
        _use(1009, "toolu_5", "mcp__toolbase__heptapod__HEPDataRecord", {}),
        _res(1010, "toolu_5", "Input validation error: 'inspire_id' is a required property"),
        _use(1011, "toolu_6", "edit", {"changes": [{"path": str(sb / "notes.md"), "kind": "update"}]}),
        _res(1012, "toolu_6")]})
    r, doc, nodes = _record(tmp_path, s, sb)
    assert r["calls"] == 0 and doc["meta"]["counts"]["calls"] == 0
    cmds = sorted((n for n in nodes.values() if n["kind"] == "command"), key=lambda n: n["ts_start"])
    assert [(c["tool"], bool(c.get("builtin")), c["ok"]) for c in cmds] == [
        ("Read", True, True), ("Skill", True, True), ("Send", True, False),
        ("HEPDataRecord", True, False), ("edit", False, True)]
    assert cmds[3]["rejected"] is True and cmds[4]["writes"] == [str(sb / "notes.md")]
    assert cmds[0]["command"] == f"Read {sb / 'notes.md'}" and cmds[1]["command"] == "Skill phenomaton__assay"
    # a Read is an input, and never the writer of a file
    used = [e for e in doc["edges"] if e["kind"] == "used" and e["from"] == cmds[0]["id"]]
    assert len(used) == 1 and nodes[used[0]["to"]]["paths"] == ["notes.md"]
    assert not [e for e in doc["edges"] if e["kind"] == "generated" and e["from"] in (cmds[0]["id"], cmds[1]["id"])]


def test_logged_codex_commands_merge_with_the_transcripts(tmp_path):
    """hylo salts a Codex item id one way in ``commands.jsonl`` and a
    transcript reader another, and quotes the command differently: the two
    are one command, under the id hylo logged."""
    s = _session(tmp_path, [_spawn(KID, 1000.0)], {KID: [
        _use(1001, "item_1", "shell", {"command": "rg 'x$' a"}), _res(1002, "item_1", "hit"),
        _use(1003, "item_1", "shell", {"command": "rg 'x$' a"}), _res(1004, "item_1", "hit again"),
        _use(1005, "item_2", "edit", {"changes": [{"path": "/w/a.json", "kind": "add"}]}), _res(1006, "item_2")]})
    t = tmp_path / "live"
    _w(t / "agents.jsonl", [{"event": "agent_started", "id": KID, "label": "k", "parent": None, "model": None,
                             "engine": "codex", "harness": "hylo", "ts": "1970-01-01T00:16:40.000Z"}])
    _w(t / "calls.jsonl", [])
    _w(t / "commands.jsonl", [
        {"id": "cmd-aaaaaaaaaa", "agent": KID, "tool": "shell", "tool_use_id": "item_1", "ok": True,
         "ts_start": "1970-01-01T00:16:41.000Z", "ts_end": "1970-01-01T00:16:42.000Z", "command": "rg 'x'$'' a"},
        {"id": "cmd-bbbbbbbbbb", "agent": KID, "tool": "shell", "tool_use_id": "item_1", "ok": True,
         "ts_start": "1970-01-01T00:16:43.000Z", "ts_end": "1970-01-01T00:16:44.000Z", "command": "rg 'x'$'' a"},
        {"id": "cmd-cccccccccc", "agent": KID, "tool": "edit", "tool_use_id": "item_2", "ok": True,
         "ts_start": "1970-01-01T00:16:45.000Z", "ts_end": "1970-01-01T00:16:46.000Z",
         "command": "edit /w/a.json", "writes": ["/w/a.json"]}])
    b = build(read_trace(t), commands=[f"hylo:{s}"], redact=False)
    cmds = {n["id"]: n for n in b["trace"]["nodes"] if n["kind"] == "command"}
    assert set(cmds) == {"cmd-aaaaaaaaaa", "cmd-bbbbbbbbbb", "cmd-cccccccccc"}
    assert cmds["cmd-aaaaaaaaaa"]["output"]["head"] == "hit"
    assert cmds["cmd-bbbbbbbbbb"]["output"]["head"] == "hit again"
    assert cmds["cmd-cccccccccc"]["sources"] == ["hylo", "trace"]


def test_codex_rollout_file_changes(tmp_path):
    """Current Codex maps each changed path to its change."""
    f = tmp_path / "codex_homes" / KID / "sessions" / "2026" / "rollout-2026-x.jsonl"
    _w(f, [{"timestamp": "2026-11-22T18:20:36.102Z", "type": "event_msg", "payload": {
        "type": "item_completed", "item": {"type": "FileChange", "id": "exec-1",
                                           "changes": {"/w/a.json": {"type": "add", "content": "[]"}}}}}])
    (sess,) = codex_reader.read(tmp_path / "codex_homes")
    assert sess.agent == KID and [c["writes"] for c in sess.commands] == [["/w/a.json"]]


def test_clock_offset():
    assert clock_offset([]) == (0.0, 0)
    assert clock_offset([0.01, 0.02, -0.03]) == (0.0, 3)             # the host's own clock
    assert clock_offset([11.09, 11.1, 11.12, 250.0]) == (11.1, 3)    # a container, one file rewritten later
    assert clock_offset([11.1]) == (0.0, 1)                          # one write decides nothing
    assert clock_offset([3.0, 40.0, 90.0, 200.0])[0] == 0.0          # no agreement


def test_session_run_in_a_container(tmp_path):
    """The journal has the container's path (``/work/workspace/<name>``) and
    the container's clock; the files are under the project, stamped by the
    host 11 s ahead. The sandbox is found, the paths land in it, and each
    file goes to the call or command that wrote it."""
    project = tmp_path / "project"
    sb = project / "workspace" / "s1"
    (sb / "mg5" / "run").mkdir(parents=True)
    skew = 11.1
    for rel, t in (("mg5/z.mg5", 1002.0), ("mg5/run/events.lhe", 1009.0), ("LOG.md", 1021.0), ("check.py", 1031.0)):
        (sb / rel).write_text(rel)
        os.utime(sb / rel, (t + skew, t + skew))
    s = _session(tmp_path, [_spawn(ROOT, 1000.0, engine="claude_agent", sandbox="/work/workspace/s1")], {ROOT: [
        _use(1001.9, "toolu_1", "Write", {"file_path": "/work/workspace/s1/mg5/z.mg5"}), _res(1002.0, "toolu_1"),
        _use(1003.0, "toolu_2", "mcp__toolbase__heptapod__MadGraphFromRunCard",
             {"data_dir": "mg5/run", "command_card": "/work/workspace/s1/mg5/z.mg5"}),
        _res(1010.0, "toolu_2", '{"lhe_file": "mg5/run/events.lhe"}'),
        _use(1020.9, "toolu_3", "Write", {"file_path": "/work/workspace/s1/LOG.md"}), _res(1021.0, "toolu_3"),
        _use(1030.8, "toolu_4", "Bash", {"command": "cd /work/workspace/s1; cat > check.py <<'EOF'\nx\nEOF"}),
        _res(1031.0, "toolu_4")]}, store=project / ".hylo" / "store")
    (s / "manifest.json").write_text(json.dumps({"toolbase": {"toolkits": {"heptapod": "3.14.23", "other": "1"}}}))
    assert find_session(project) == s
    assert find_sandbox(s, Path("/work/workspace/s1")) == sb
    r, doc, nodes = _record(tmp_path, project, None)
    assert r["sandbox"] == str(sb) and r["versions"] == {"heptapod": "3.14.23"} and r["clock_offset_s"] == 11.1
    assert doc["meta"]["inference"]["clock_offset_s"] == 11.1
    assert any("11.1 s ahead" in w for w in doc["meta"]["warnings"])
    call = next(n for n in nodes.values() if n["kind"] == "call")
    assert call["version"] == "3.14.23"
    edges = {(e["kind"], nodes[e["from"]].get("tool"), nodes[e["to"]]["paths"][0], e.get("basis"))
             for e in doc["edges"] if e["kind"] in ("used", "generated")}
    assert edges == {("generated", "Write", "mg5/z.mg5", "named"),
                     ("used", "MadGraphFromRunCard", "mg5/z.mg5", "recorded"),
                     ("generated", "MadGraphFromRunCard", "mg5/run/events.lhe", "recorded"),
                     ("generated", "Write", "LOG.md", "named"),
                     ("generated", "Bash", "check.py", "target+mtime")}
    # the default redaction covers the container's path too
    out = tmp_path / "red"
    export(tmp_path / "t", out, sandbox=sb, commands=[f"hylo:{s}"])
    assert "/work/workspace" not in (out / "trace.json").read_text()


def test_a_project_with_several_sessions_names_them(tmp_path):
    for name in ("a", "b"):
        _session(tmp_path, [_spawn(ROOT, 1.0)], {}, name=name, store=tmp_path / ".hylo" / "store")
    with pytest.raises(HyloImportError, match=r"holds 2 sessions \(a, b\)"):
        find_session(tmp_path)


def test_a_session_still_running(tmp_path):
    """Read live, an agent with no termination stays open and a tool use with
    no result yet is a pending call, not a finished one."""
    s = _session(tmp_path, [_spawn(ROOT, 1000.0, engine="claude_agent"), _spawn(KID, 1001.0, ROOT),
                            {"kind": "terminate", "ts": 1005.0, "payload": {"addr": {"id": KID}, "requested_by": ROOT}}],
                 {ROOT: [_use(1002, "toolu_1", "mcp__toolbase__heptapod__MadGraphFromRunCard", {"data_dir": "x"}),
                         _use(1003, "toolu_2", "Bash", {"command": "sleep 100"})]})
    live = read_session(s, live=True)
    assert [a["id"] for a in live["agents"] if a["event"] == "agent_ended"] == [KID]
    (c,) = live["calls"]
    assert c["pending"] is True and c["ok"] is False and "no result" in c["error"]
    done = read_session(s)
    assert sorted(a["id"] for a in done["agents"] if a["event"] == "agent_ended") == sorted([ROOT, KID])
    from tooltrace.importers.commands import collect
    cmds, _notes, _s = collect([f"hylo:{s}"], {}, live["calls"])
    b = build({"agents": live["agents"], "calls": live["calls"], "messages": live["messages"]},
              command_entries=cmds, live=True, redact=False)
    meta = b["trace"]["meta"]
    assert meta["live"] is True and meta["complete"] is False
    assert meta["counts"]["pending_calls"] == 1 and meta["counts"]["failed_calls"] == 0
    assert not any("never ended" in w for w in meta["warnings"])
    node = next(n for n in b["trace"]["nodes"] if n["kind"] == "call")
    assert node["pending"] is True
    # the trace directory an import writes for it is still valid
    import_session(s, tmp_path / "t", live=True)
    assert ok(validate_dir(tmp_path / "t")[1])
    assert main(["import", "hylo", str(s), "-o", str(tmp_path / "t2"), "--live"]) == 0


def test_an_empty_or_idle_session(tmp_path):
    empty = _session(tmp_path, [], {}, name="empty")
    with pytest.raises(HyloImportError, match="is empty"):
        import_session(empty, tmp_path / "t")
    assert read_session(empty)["agents"] == []
    idle = _session(tmp_path, [_spawn(ROOT, 1000.0)], {ROOT: []}, name="idle")
    r = read_session(idle)
    assert len(r["agents"]) == 2 and r["calls"] == []
    assert hylo_logs.read(idle)[0].commands == []


def test_a_call_inside_a_job_that_the_trace_lacks_is_noted(tmp_path):
    """A job's status names the call that ran inside it. Built from hylo's
    logs alone the trace does not have that call, and says so; built with
    the trace toolbase captured it has it, and says nothing."""
    status = json.dumps({"job_id": "job_1", "state": "done", "trace_call": "c-aaaaaaaaaa"}, indent=1)
    s = _session(tmp_path, [_spawn(ROOT, 1000.0, engine="claude_agent")], {ROOT: [
        _use(1001, "toolu_A", "mcp__toolbase__heptapod__Submit", {"card": "x"}),
        _res(1002, "toolu_A", '{"job_id": "job_1"}\n[toolbase call c-0123456789]'),
        _use(1003, "toolu_B", "mcp__toolbase__heptapod__JobStatus", {"job_id": "job_1"}),
        _res(1004, "toolu_B", status + "\n[toolbase call c-00000000ab]")]})
    _, doc, nodes = _record(tmp_path, s)
    notes = [w for w in doc["meta"]["warnings"] if "inside background jobs" in w]
    assert len(notes) == 1 and "1 call(s)" in notes[0] and "c-aaaaaaaaaa" in notes[0]
    assert "c-aaaaaaaaaa" not in nodes
    # the same, with the inner call in what was captured
    t = tmp_path / "t"
    with (t / "calls.jsonl").open("a") as fh:
        fh.write(json.dumps({"id": "c-aaaaaaaaaa", "agent": ROOT, "toolkit": "heptapod", "tool": "Run",
                             "ts_start": "2001-09-09T01:50:02Z", "ts_end": "2001-09-09T01:50:03Z",
                             "ok": True, "parent": "c-0123456789"}) + "\n")
    out = tmp_path / "rec2"
    export(t, out, commands=[f"hylo:{s}"], force=True, redact=False)
    doc = json.loads((out / "trace.json").read_text())
    assert not [w for w in doc["meta"]["warnings"] if "inside background jobs" in w]
