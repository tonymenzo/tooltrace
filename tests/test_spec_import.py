"""The format spec and validator, the Conjure importer, and redaction of
account names."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path

import pytest

from tooltrace import export as export_mod
from tooltrace.cli import main
from tooltrace.export import export
from tooltrace.importers.conjure import ConjureImportError, import_session
from tooltrace.spec import ok, validate_call, validate_dir

FIX = Path(__file__).parent / "fixtures" / "hnl-mini"


def _w(path: Path, recs):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in recs))


@pytest.fixture
def session(tmp_path):
    """A small Conjure session: two agents, a toolkit call that reads one file
    and writes another, a shell command, a message, a termination."""
    sb = tmp_path / "work"
    (sb / "cards").mkdir(parents=True)
    card = sb / "cards" / "run.cmnd"
    card.write_text("Beams:eCM = 8000.\n")
    os.utime(card, (1000.0, 1000.0))
    outf = sb / "out" / "events.json"
    outf.parent.mkdir()
    outf.write_text('{"n": 5}\n')
    os.utime(outf, (1005.0, 1005.0))
    s = tmp_path / "store" / "sessions" / "s1"
    _w(s / "journal.jsonl", [
        {"kind": "spawn", "ts": 999.0, "payload": {"addr": {"id": "ag-root0000001"}, "parent": None,
         "spec": {"label": "root", "engine": "claude_agent", "model": "opus", "role_prompt": "You are root.",
                  "initial_message": None, "sandbox_dir": str(sb)}}},
        {"kind": "agent_meta", "ts": 999.5, "payload": {"addr": "ag-root0000001", "meta": {"model": "claude-opus-5-5"}}},
        {"kind": "spawn", "ts": 1001.0, "payload": {"addr": {"id": "ag-kid00000001"}, "parent": {"id": "ag-root0000001"},
         "spec": {"label": "worker", "engine": "codex", "model": "gpt", "role_prompt": "Work.",
                  "initial_message": "Run the card.", "toolkits": {"heptapod": {"bundles": ["pythia"]}}}}},
        {"kind": "send", "ts": 1010.0, "payload": {"envelope": {"msg_id": "msg-aaa", "thread_id": "msg-aaa",
         "from": {"id": "ag-kid00000001"}, "to": {"id": "ag-root0000001"}, "body": "done"}}},
        {"kind": "terminate", "ts": 1011.0, "payload": {"addr": {"id": "ag-kid00000001"}, "requested_by": "ag-root0000001", "cascade": True}},
    ])
    _w(s / "agents" / "ag-kid00000001.jsonl", [
        {"kind": "stream_end", "ts": 1002.0, "tool_calls": [
            {"id": "item_1", "name": "heptapod__PythiaFromRunCard", "args": {"cmnd_path": "cards/run.cmnd", "api_key": "s3cr3t"}}]},
        {"kind": "tool", "tool_call_id": "item_1", "text": '{"status": "ok", "events": "out/events.json"}', "failed": False, "ts": 1006.0},
        {"kind": "stream_end", "ts": 1007.0, "tool_calls": [
            {"id": "item_2", "name": "mcp__toolbase__heptapod__JobStatus", "args": {"job_id": "x"}}]},
        {"kind": "tool", "tool_call_id": "item_2", "text": "Error: no such job", "failed": False, "ts": 1007.5},
        {"kind": "stream_end", "ts": 1008.0, "tool_calls": [{"id": "item_3", "name": "shell", "args": {"command": "ls"}}]},
    ])
    return tmp_path / "store", sb


def test_import_conjure(session, tmp_path):
    store, sb = session
    out = tmp_path / "trace"
    r = import_session(store, out, versions={"heptapod": "3.14.1"})
    assert r["sandbox"] == str(sb) and r["agents"] == 2 and r["calls"] == 2
    counts, problems = validate_dir(out)
    assert ok(problems), problems
    calls = [json.loads(l) for l in (out / "calls.jsonl").read_text().splitlines()]
    c = calls[0]
    # a Codex item id is only unique within its agent, so the id is qualified by it
    assert c["id"] == "c-" + hashlib.sha256(b"ag-kid00000001:item_1").hexdigest()[:10]
    assert c["agent"] == "ag-kid00000001" and c["tool"] == "PythiaFromRunCard" and c["version"] == "3.14.1"
    assert c["args"]["api_key"] == "***REDACTED***"
    assert {f["path"] for f in c["files"]} == {"cards/run.cmnd", "out/events.json"}
    assert calls[1]["ok"] is False and calls[1]["error"].startswith("Error:")
    agents = [json.loads(l) for l in (out / "agents.jsonl").read_text().splitlines()]
    started = {a["id"]: a for a in agents if a["event"] == "agent_started"}
    assert started["ag-root0000001"]["model"] == "claude-opus-5-5"
    assert started["ag-kid00000001"]["parent"] == "ag-root0000001"
    assert sum(1 for a in agents if a["event"] == "agent_ended") == 2  # root ended at session end
    msgs = [json.loads(l) for l in (out / "messages.jsonl").read_text().splitlines()]
    assert [m["event"] for m in msgs] == ["spawn", "spawn", "send", "terminate"]
    assert msgs[1]["initial_message"] == "Run the card."
    # same ids on re-import; refuses a non-empty directory without --force
    with pytest.raises(ConjureImportError):
        import_session(store, out)
    import_session(store, out, force=True)
    assert [json.loads(l)["id"] for l in (out / "calls.jsonl").read_text().splitlines()] == [x["id"] for x in calls]
    # and it exports: the PythiaFromRunCard call read the card and wrote the events
    b = tmp_path / "b"
    export(out, b, sandbox=sb)
    doc = json.loads((b / "trace.json").read_text())
    kinds = {(e["kind"], e["from"]) for e in doc["edges"] if e["from"] == c["id"]}
    assert ("used", c["id"]) in kinds and ("generated", c["id"]) in kinds


def test_import_cli(session, tmp_path, capsys):
    store, _sb = session
    assert main(["import", "conjure", str(store / "sessions" / "s1"), "-o", str(tmp_path / "t"),
                 "--version", "heptapod=1.0"]) == 0
    assert "2 agents, 2 calls" in capsys.readouterr().out
    assert main(["validate", str(tmp_path / "t")]) == 0
    assert "valid:" in capsys.readouterr().out
    assert main(["import", "conjure", str(tmp_path), "-o", str(tmp_path / "u")]) == 1


def test_fixture_validates():
    counts, problems = validate_dir(FIX / "trace")
    assert ok(problems), problems
    assert counts["calls"] == 15


def test_validator_catches_problems(tmp_path):
    good = json.loads((FIX / "trace" / "calls.jsonl").read_text().splitlines()[0])
    assert validate_call(good) == []
    bad = dict(good)
    del bad["result"]
    bad["ok"] = "yes"
    bad["schema"] = "toolbase-call/2"
    errs = validate_call(bad)
    assert "missing result" in errs and "ok must be a boolean" in errs
    assert any("unsupported schema major" in e for e in errs)
    t = tmp_path / "t"
    t.mkdir()
    (t / "calls.jsonl").write_text(json.dumps(good) + "\n" + json.dumps(bad) + "\n" + '{"schema":')
    counts, problems = validate_dir(t)
    assert not ok(problems)
    assert any(p.startswith("note: calls.jsonl:3: torn last line") for p in problems)
    t2 = tmp_path / "t2"
    t2.mkdir()
    (t2 / "calls.jsonl").write_text(json.dumps(good) + "\n" + '{"schema":')
    assert ok(validate_dir(t2)[1])  # a torn last line alone is a note, not an error
    assert main(["validate", str(tmp_path / "nothing")]) == 1


def test_redacts_account_names_and_extra_strings(tmp_path, monkeypatch):
    run = tmp_path / "run"
    shutil.copytree(FIX, run)
    mt = json.loads((run / "sandbox_mtimes.json").read_text())
    for rel, m in mt.items():
        os.utime(run / "sandbox" / rel, (m, m))
    monkeypatch.setattr(export_mod, "account_names", lambda: ["alicex", "Alice Example"])
    # the names appear in shell output, a call result, a path and a copied file
    calls = (run / "trace" / "calls.jsonl").read_text().splitlines()
    first = json.loads(calls[0])
    first["result"]["head"] = "-rw-r--r--  1 alicex  staff  99 out.txt\nby Alice Example; projectX-42"
    first["args"]["where"] = "/Users/alicex/data"
    calls[0] = json.dumps(first)
    (run / "trace" / "calls.jsonl").write_text("\n".join(calls) + "\n")
    log = run / "sandbox" / "_logs" / "feynrules_validate" / "wolframscript_stdout.log"
    m = log.stat().st_mtime
    log.write_text(log.read_text() + "\nowner alicex, projectX-42\n")
    os.utime(log, (m, m))
    out = tmp_path / "b"
    r = export(run / "trace", out, sandbox=run / "sandbox", redact_extra=["projectX-42"], copy_mode="all")
    blob = b"".join(p.read_bytes() for p in out.rglob("*") if p.is_file())
    for s in (b"alicex", b"Alice Example", b"projectX-42"):
        assert s not in blob, s
    assert b"user  staff" in blob and b"<redacted>" in blob
    rows = {f["path"]: f for f in json.loads((out / "files.json").read_text())["files"] if f["present"]}
    row = rows["_logs/feynrules_validate/wolframscript_stdout.log"]
    assert row["copy_redacted"] is True and row["sha256"] == hashlib.sha256(log.read_bytes()).hexdigest()
    assert "account names" in r["meta"]["options"]["redacted"]
    # word boundaries: a longer word containing the name is left alone
    from tooltrace.export import _redact_text, redaction_rules
    pairs, words = redaction_rules(sandbox=None, trace_dir=None, names=["tony"])
    assert _redact_text("tony antony tony_x /x/tony/y", [], words) == "user antony tony_x /x/user/y"
    # --no-redact keeps everything
    out2 = tmp_path / "raw"
    export(run / "trace", out2, sandbox=run / "sandbox", redact=False, copy_mode="all")
    assert b"alicex" in (out2 / "trace.json").read_bytes()


def test_import_hylo_and_its_run_file(session, tmp_path):
    """``import hylo`` reads the same sessions, and the toolkit versions come from
    ``.hylo/run.json`` before ``.conjure/run.json``."""
    store, sandbox = session
    (sandbox / ".conjure").mkdir(exist_ok=True)
    (sandbox / ".conjure" / "run.json").write_text(json.dumps({"toolkits": {"heptapod": "0.0.1"}}))
    (sandbox / ".hylo").mkdir(exist_ok=True)
    (sandbox / ".hylo" / "run.json").write_text(json.dumps({"toolkits": {"heptapod": "9.9.9"}}))
    assert main(["import", "hylo", str(store / "sessions" / "s1"), "-o", str(tmp_path / "t")]) == 0
    r = import_session(store / "sessions" / "s1", tmp_path / "t2", sandbox=sandbox)
    assert r["versions"].get("heptapod") == "9.9.9"
