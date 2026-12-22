"""Calls a script made (toolbase records their origin): the exporter keeps the origin and says which command
ran each one."""
from __future__ import annotations

from tooltrace.export import _origin, link_script_calls, runs_script


def test_which_commands_run_a_script():
    yes = ["python scripts/scan.py", "nohup python a/scan.py > log 2>&1 &", "cd x && python3 scripts/scan.py",
           "tail -3 log; python a/scan.py", "python -u scan.py --fast", "./scripts/scan.py", "uv run scan.py",
           "mkdir -p f; cat > s/scan.py <<'PY'\nimport x\nPY\npython s/scan.py > log"]
    no = ["sed -n '1,90p' scripts/scan.py", "cat > a/scan.py <<EOF", "rg foo scan.py", "python other_scan.py",
          "python - <<PY\nopen('s/scan.py').read()\nPY", "", None]
    assert all(runs_script(c, "scan.py") for c in yes)
    assert not any(runs_script(c, "scan.py") for c in no)
    assert runs_script("python - <<'PY'\nprint(1)\nPY", "<stdin>") and not runs_script("python scan.py", "<stdin>")
    assert runs_script(["bash", "-lc", "python scripts/scan.py"], "scan.py")           # a command given as a list


def test_only_what_is_kept_of_an_origin():
    assert _origin({"kind": "script", "script": "/w/scan.py", "cwd": "/w", "pid": 7, "argv": ["scan.py", "--key", "S"]}) == {
        "kind": "script", "script": "/w/scan.py", "cwd": "/w", "pid": 7}
    assert _origin(None) is None and _origin({"script": "/w/scan.py"}) is None


def _call(cid, t, script="/w/scripts/scan.py", pid=11, agent="ag-1", end=None):
    return {"id": cid, "kind": "call", "agent": agent, "tool": "T", "ts_start": t, "ts_end": end or t,
            "origin": {"kind": "script", "script": script, "pid": pid}}


def _cmd(cid, command, t0, t1=None, agent="ag-1", **more):
    return {"id": cid, "kind": "command", "agent": agent, "command": command, "ts_start": t0, "ts_end": t1 or t0, **more}


def _link(*nodes):
    index = {n["id"]: n for n in nodes}
    edges = []
    link_script_calls(index, lambda kind, src, dst, **_kw: edges.append((kind, src, dst)))
    return index, edges


T = "2026-12-21T02:%02d:%02dZ"


def test_a_runs_calls_go_to_the_command_that_ran_the_script():
    """A harness that reports a command when it ends (Codex): the calls come first, then the command."""
    index, edges = _link(
        _cmd("cmd-read", "sed -n '1,40p' scripts/scan.py", T % (0, 5)),
        _call("c-1", T % (1, 0)), _call("c-2", T % (1, 20)), _call("c-3", T % (1, 40)),
        _cmd("cmd-run", "python scripts/scan.py > log", T % (1, 41)),
        _cmd("cmd-after", "python scripts/scan.py", T % (9, 0)),
        {"id": "c-direct", "kind": "call", "agent": "ag-1", "tool": "T", "ts_start": T % (1, 10)},
    )
    assert [index[c]["ran_by"] for c in ("c-1", "c-2", "c-3")] == ["cmd-run"] * 3
    assert index["cmd-run"]["ran_calls"] == 3 and index["cmd-run"]["ran_script"] == "scan.py"
    assert "ran_by" not in index["c-direct"] and "ran_calls" not in index["cmd-read"] and "ran_calls" not in index["cmd-after"]
    assert sorted(edges) == [("ran", "cmd-run", "c-1"), ("ran", "cmd-run", "c-2"), ("ran", "cmd-run", "c-3")]


def test_each_run_has_its_own_command_and_a_command_spanning_its_calls_is_found():
    index, _ = _link(
        _call("c-a", T % (1, 0), pid=1), _cmd("cmd-1", "python scripts/scan.py", T % (1, 1)),        # a first run, failed
        _call("c-b", T % (2, 0), pid=2), _call("c-c", T % (2, 30), pid=2),
        _cmd("cmd-2", "python scripts/scan.py", T % (2, 31)),                                         # the rerun
        _cmd("cmd-3", "python scripts/other.py", T % (3, 0), T % (3, 59)),                            # reported as it starts
        _call("c-d", T % (3, 10), script="/w/scripts/other.py", pid=3),
    )
    assert index["c-a"]["ran_by"] == "cmd-1" and index["c-b"]["ran_by"] == index["c-c"]["ran_by"] == "cmd-2"
    assert index["c-d"]["ran_by"] == "cmd-3"


def test_a_script_left_running_and_a_run_no_command_accounts_for():
    index, edges = _link(
        _cmd("cmd-bg", "nohup python scripts/scan.py > log &", T % (1, 0)),                           # returned at once
        _cmd("cmd-poll", "tail -3 log", T % (1, 30)),
        _call("c-1", T % (1, 20)), _call("c-2", T % (2, 0)),
        _call("c-x", T % (5, 0), script="/w/scripts/unknown.py", pid=9),
        _call("c-y", T % (1, 25), agent="ag-2"),                                                      # another agent's script
    )
    assert index["c-1"]["ran_by"] == index["c-2"]["ran_by"] == "cmd-bg"
    assert "ran_by" not in index["c-x"] and "ran_by" not in index["c-y"]
    assert len(edges) == 2
