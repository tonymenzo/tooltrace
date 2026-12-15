"""The viewer as files a host serves, and the session API it calls: one
stylesheet and one script, scoped, recolourable by tokens, clean under a
strict Content-Security-Policy. The browser checks themselves are in
``docs/EMBEDDING.md``; these keep the properties they rest on."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tooltrace import session, viewer
from tooltrace.export import export

FIX = Path(__file__).parent / "fixtures" / "hnl-mini"
CSS = viewer.assets()["css"].read_text(encoding="utf-8")
JS = viewer.assets()["js"].read_text(encoding="utf-8")
TOKENS = ["--bg", "--bg-2", "--bg-3", "--fg", "--dim", "--faint", "--green", "--green-soft", "--green-mid",
          "--amber", "--red", "--cyan", "--header", "--border", "--border-quiet", "--radius", "--mono", "--fs"]


def _rules(css: str):
    """(selector, body) of every style rule, at-rules unwrapped."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    out, depth, sel, buf, stack = [], 0, "", "", []
    i = 0
    while i < len(css):
        ch = css[i]
        if ch == "{":
            head = buf.strip()
            buf = ""
            if head.startswith("@") and not head.startswith("@font-face"):
                stack.append(head)
            else:
                j = css.index("}", i)
                out.append((head, css[i + 1:j], list(stack)))
                i = j
        elif ch == "}":
            if stack:
                stack.pop()
            buf = ""
        else:
            buf += ch
        i += 1
    return out


def test_assets_are_the_two_files():
    a = viewer.assets()
    assert a["files"] == ["viewer.css", "viewer.js"] and a["global"] == "TooltraceViewer" and a["root_class"] == "tooltrace"
    assert a["css"].is_file() and a["js"].is_file() and a["dir"] == a["css"].parent
    assert sorted(p.name for p in a["dir"].iterdir() if p.suffix in (".css", ".js", ".html")) == ["viewer.css", "viewer.js"]


def test_tokens_carry_hylos_names_with_tooltraces_own_defaults():
    """The names are hylo's, so a host recolours both with one stylesheet; the
    default values are tooltrace's own. Dark is the base, declared with no
    attribute, so nothing is light before a choice is read; light is the
    override, on request or with the system when asked to follow."""
    blocks = [(s, b, at) for s, b, at in _rules(CSS) if "--bg:" in b]
    assert [s for s, _b, _a in blocks] == [
        ".tooltrace:not(.tt-host-tokens), .tooltrace-page",
        '.tooltrace:not(.tt-host-tokens)[data-theme="light"], .tooltrace-page[data-theme="light"]',
        '.tooltrace:not(.tt-host-tokens)[data-theme="auto"], .tooltrace-page[data-theme="auto"]']
    assert blocks[2][2] == ["@media (prefers-color-scheme: light)"]
    dark = dict(re.findall(r"(--[\w-]+):\s*([^;]+);", blocks[0][1]))
    for t in TOKENS:
        assert t in dark, t
    assert dark["--bg"] == "#17191c" and dark["--green"] == "#de8028" and dark["--fg"] == "#e5e6e8"
    # the font and the corner radius are hylo's
    assert dark["--radius"] == "9px" and dark["--fs"] == "13px" and dark["--mono"].startswith('"JetBrains Mono", "SF Mono"')
    assert "color-scheme: dark" in blocks[0][1] and "color-scheme: light" in blocks[1][1]
    light = dict(re.findall(r"(--[\w-]+):\s*([^;]+);", blocks[1][1]))
    assert light == dict(re.findall(r"(--[\w-]+):\s*([^;]+);", blocks[2][1]))
    assert light["--bg"] == "#ffffff" and light["--green"] == "#c86400"
    # with the host's tokens the viewer declares none of them
    assert all(":not(.tt-host-tokens)" in s for s, _b, _a in blocks)


def test_messages_are_one_colour_with_a_token_of_their_own():
    """Arcs, arrowheads, counts, message cards and the timeline's marks take
    `--msg`, which is the accent unless a host sets it; the hierarchy stays neutral."""
    rules = {}
    for sel, body, _at in _rules(CSS):
        rules[sel] = rules.get(sel, "") + body
    assert "--tt-msg: var(--msg, var(--green));" in rules[".tooltrace"]
    for sel in (".tooltrace .tt-e-msg", ".tooltrace .tt-arrow", ".tooltrace .tt-e-badge text", ".tooltrace .tt-a-badge",
                ".tooltrace .tt-swatch.tt-sw-msg", ".tooltrace .tt-msg", ".tooltrace .tt-msg-kind",
                ".tooltrace .tt-tl .tt-m-msg", ".tooltrace .tt-tl .tt-m-dot", ".tooltrace .tt-pcard.tt-p-message::before"):
        assert "var(--tt-msg)" in rules[sel], sel
    assert "var(--tt-msg)" not in rules[".tooltrace .tt-e-tree"] and "var(--faint)" in rules[".tooltrace .tt-e-tree"]
    assert "--cyan" not in "".join(b for s, b in rules.items() if "msg" in s)
    # the graph sits on a plain surface
    assert "gradient" not in rules[".tooltrace .tt-canvas"] and "background: var(--bg-2)" in rules[".tooltrace .tt-canvas"]


def test_the_graph_is_drawn_with_tokens():
    """Lines, arcs, arrowheads and cards take their colour from the tokens, so a recoloured host recolours the graph."""
    rules = {s: b for s, b, _a in _rules(CSS)}
    assert "stroke: var(--faint)" in rules[".tooltrace .tt-e-tree"]
    assert "stroke: var(--tt-msg)" in rules[".tooltrace .tt-e-msg"] and "fill: var(--tt-msg)" in rules[".tooltrace .tt-arrow"]
    assert "border: 1px solid var(--tt-card)" in rules[".tooltrace .tt-acard"] and "border-radius: var(--tt-r)" in rules[".tooltrace .tt-acard"]
    assert not re.search(r"(stroke|fill)=\"(#|rgb)", JS)


def test_no_colour_font_or_radius_outside_the_tokens():
    for sel, body, _at in _rules(CSS):
        if "--bg:" in body:
            continue    # the token blocks themselves
        where = f"{sel} {{{body.strip()[:80]}"
        # #000 is the opaque stop of a mask, not a colour that is seen
        assert not re.search(r"#[0-9a-fA-F]{3,8}\b", body.replace("#000 ", "")), where
        assert not re.search(r"\b(rgb|rgba|hsl|hsla)\(", body), where
        assert not re.search(r":\s*(white|black|red|green|blue|orange|gray|grey|silver)\b", body), where
        for fam in re.findall(r"font-family:\s*([^;]+)", body):
            assert fam.strip() == "var(--mono)", where
        for font in re.findall(r"(?<![-\w])font:\s*([^;]+)", body):
            assert font.strip() == "inherit" or "var(--mono)" in font, where
        for rad in re.findall(r"border-radius:\s*([^;]+)", body):
            # 50% is a dot, 14px the pill of a switch whose height is 14px
            assert all(p in ("0", "50%", "14px") or p.startswith("var(--tt-r") for p in rad.split()), where


def test_every_rule_is_under_the_root_class():
    for sel, _body, at in _rules(CSS):
        if any(a.startswith("@keyframes") for a in at):
            continue
        for part in re.sub(r"\([^()]*\)", "", sel).split(","):   # commas inside :is() are not rule separators
            part = part.strip()
            assert part.startswith(".tooltrace") or part.startswith(".tooltrace-page"), part
    assert set(re.findall(r"@keyframes\s+([\w-]+)", CSS)) == {"tt-pulse"}
    assert "@import" not in CSS and "url(" not in CSS


def test_script_is_clean_under_a_strict_csp_and_defines_one_global():
    assert not re.search(r"\beval\s*\(|new\s+Function\b|\.innerHTML\b|\.outerHTML\b|insertAdjacentHTML|document\.write", JS)
    assert not re.search(r"setAttribute\(\s*[\"'](style|on\w+)[\"']", JS) and "cssText" not in JS
    assert not re.search(r"https?://(?!www\.w3\.org/2000/svg)", JS)
    assert re.findall(r"\bglobal\.(\w+)\s*=", JS) == ["TooltraceViewer"]
    assert "getElementById(\"tooltrace-data\")" in JS and JS.count("getElementById") == 1   # only the standalone page's data
    # every listener on the window or the document is tied to the mount's abort signal
    for m in re.finditer(r"(?<![\w.])(?:global|document|window)\.addEventListener\(", JS):
        line = JS[JS.rfind("\n", 0, m.start()):JS.find("\n", m.end())]
        assert "once: true" in line, line
    node = shutil.which("node")
    if node:
        res = subprocess.run([node, "--check", str(viewer.assets()["js"])], capture_output=True, text=True)
        assert res.returncode == 0, res.stderr


def test_a_host_opens_a_tool_use_by_the_harness_id_and_puts_the_bar_under_its_own():
    # handle.open("toolu_…"): resolved against the nodes' tool_use_id
    assert "n.tool_use_id === id" in JS
    # bar: "sub" is one class on the root and rules under it, nothing else
    assert 'options.bar === "sub" ? " tt-subbar"' in JS
    assert re.search(r"\.tooltrace\.tt-subbar \.tt-top \{[^}]*background: transparent", CSS)
    # in a container too narrow for the views beside the run's buttons, the bar wraps
    narrow = CSS.split("@container tooltrace (max-width: 460px) {", 1)[1].split("\n}", 1)[0]
    assert re.search(r"\.tt-top \{[^}]*flex-wrap: wrap", narrow)


def test_find_box_is_in_the_bar_and_goes_where_an_id_goes():
    """One box before the counts: ids as `go` reads them, agents by name,
    calls by tool. Its list is positioned through the CSSOM and its ids carry
    the mount's prefix, so two viewers on a page do not collide."""
    assert 'h("div", { class: "tt-bar-right" }, $.findIn, $.stats,' in JS
    assert 'placeholder: "Find an agent, call or id"' in JS and "O.find === false ? null" in JS
    body = JS.split("function findMatches(text) {", 1)[1].split("\n  }\n", 1)[0]
    assert "resolveAnchor(raw)" in body                       # a pasted id is the first match
    assert "String(a.label || \"\").toLowerCase().includes(q)" in body and "a.id.toLowerCase().includes(q)" in body
    assert "n.id.toLowerCase().startsWith(q)" in body         # any node by a prefix of its id
    assert "toolKey(n)" in body                               # shell commands are the tool "shell"
    assert '"@system"' in body                                # which cannot be opened, so is not offered
    assert re.search(r"const FIND_CAP = 30\b", JS) and "more. Type more to narrow." in JS
    assert "if (go(m.id) === false) return;" in JS
    assert 'id: uid + "-find"' in JS and "id: `${uid}-f${i}`" in JS
    # keys: g from anywhere; "/" stays the view's own search where it has one
    keys = JS.split('on(O.page ? document : root, "keydown"', 1)[1].split("\n  });", 1)[0]
    assert 'e.key === "/" || e.key === "g"' in keys and 'e.key === "g" ? null' in keys and "own || $.findIn" in keys
    assert 'e.target.closest("input,select,textarea")' in keys
    for k in ("ArrowDown", "ArrowUp", "Enter", "Escape"):
        assert f'e.key === "{k}"' in JS.split('on($.findIn, "keydown"', 1)[1].split("\n    });", 1)[0], k
    rules = {s: b for s, b, _a in _rules(CSS)}
    assert "position: absolute" in rules[".tooltrace .tt-findlist"] and "background: var(--bg)" in rules[".tooltrace .tt-findlist"]
    assert "var(--tt-focus)" in rules['.tooltrace .tt-find-row[aria-selected="true"]']
    # narrow: the views keep their width and the box gives way; narrower still, the bar wraps
    mid = CSS.split("@container tooltrace (max-width: 760px) {", 1)[1].split("\n}", 1)[0]
    assert re.search(r"\.tt-bar-left \{ flex-shrink: 0; \}", mid) and re.search(r"\.tt-find-in \{[^}]*min-width: 7ch", mid)


def test_tools_layer_is_a_third_switch_with_chips_under_each_agent():
    """Off at first. A chip per tool with its count, failures in the failure
    colour, the most used first and eight at most; the card's height comes
    from the chips, and the edges from the card's height."""
    assert 'tools: false' in JS.split("const state = {", 1)[1].split("\n", 1)[0]
    assert 'toggle("Tools", () => S.tools,' in JS and "const TOOL_CAP = 8," in JS
    assert "y[1] - x[1]" in JS.split("const toolsOf = new Map();", 1)[1].split("const toolRowsCache", 1)[0]
    assert "const k = toolKey(n);" in JS.split("const toolsOf = new Map();", 1)[1].split("const toolRowsCache", 1)[0]
    assert "list.slice(0, TOOL_CAP)" in JS and "`+${t} more`" in JS
    # the layout: each card as tall as its chips, hierarchy lines from the card's real bottom
    graph = JS.split("function renderGraph() {", 1)[1].split("\n  }\n", 1)[0]
    assert "AH + (S.tools ? toolsHeight(a.id) : 0)" in graph and "y += ht + VGAP" in graph
    assert "p.y + p.h" in graph and "p.y + AH]" not in graph and "p.y + AH}" not in graph
    assert 'height: p.h + "px"' in JS
    # a chip is a button beside the card, not inside it, and filters with the agent panel's own state
    assert 'class: "tt-atools"' in graph and "nodeTools(a)" in JS.split("function renderTree() {", 1)[1].split("\n  }\n", 1)[0]
    assert "openAgent(aid, { reset: true, tool:" in JS and "if (opts.tool != null) A.tool = opts.tool;" in JS
    rules = {s: b for s, b, _a in _rules(CSS)}
    assert "color: var(--red)" in rules[".tooltrace .tt-tfail"] and "var(--red)" in rules[".tooltrace .tt-tchip.tt-fail"]
    assert "position: absolute" in rules[".tooltrace .tt-atools"] and "flex-wrap: wrap" in rules[".tooltrace .tt-ntools"]
    # the list of a narrow container keeps this switch and hides the two that are about edges
    mid = CSS.split("@container tooltrace (max-width: 760px) {", 1)[1].split("\n}", 1)[0]
    assert ".tt-graph-pane .tt-toggle:not(.tt-keep)" in mid and 'toolsTog.classList.add("tt-keep")' in JS


def test_standalone_page_is_made_of_the_same_two_files(tmp_path):
    out = tmp_path / "rec"
    export(FIX / "trace", out)
    html = (out / "index.html").read_text(encoding="utf-8")
    assert CSS in html and JS.replace("</script", "<\\/script") in html
    assert html.count("<script") == 3 and html.count("<style") == 1   # the theme line, the data, the viewer
    assert html.index("<body") < html.index('getItem("tooltrace-theme")') < html.index('<div id="tooltrace-root"')   # before anything is drawn
    assert not re.search(r"\son\w+=\"", html.split("<script")[0])


@pytest.fixture
def hylo_session(tmp_path):
    sb = tmp_path / "work"
    sb.mkdir()
    (sb / "card.dat").write_text("x\n")
    os.utime(sb / "card.dat", (900.0, 900.0))
    s = tmp_path / "store" / "sessions" / "s1"
    (s / "agents").mkdir(parents=True)
    (s / "journal.jsonl").write_text(json.dumps({"kind": "spawn", "ts": 1000.0, "payload": {
        "addr": {"id": "ag-root0000001"}, "parent": None,
        "spec": {"label": "root", "engine": "claude_agent", "model": "m", "role_prompt": "r",
                 "initial_message": None, "sandbox_dir": str(sb)}}}) + "\n")
    long = "y" * 5000
    (s / "agents" / "ag-root0000001.jsonl").write_text("".join(json.dumps(r) + "\n" for r in [
        {"kind": "stream_end", "ts": 1001.0, "tool_calls": [{"id": "toolu_1", "name": "mcp__toolbase__heptapod__Run", "args": {"card": "card.dat"}}]},
        {"kind": "tool", "tool_call_id": "toolu_1", "text": long, "failed": False, "ts": 1002.0},
        {"kind": "stream_end", "ts": 1003.0, "tool_calls": [{"id": "toolu_2", "name": "Bash", "args": {"command": "ls"}}]},
        {"kind": "tool", "tool_call_id": "toolu_2", "text": "card.dat", "failed": False, "ts": 1003.5},
        {"kind": "stream_end", "ts": 1004.0, "tool_calls": [{"id": "toolu_3", "name": "mcp__toolbase__heptapod__Run", "args": {"card": "card.dat"}}]},
    ]))
    return s, sb


def test_session_viewer_data_writes_nothing(hylo_session, tmp_path):
    s, sb = hylo_session
    before = sorted(str(p) for p in tmp_path.rglob("*"))
    d = session.viewer_data(s, live=True, title="t")
    assert sorted(str(p) for p in tmp_path.rglob("*")) == before
    json.dumps(d)   # what a host sends to the page
    assert set(d) == {"meta", "nodes", "edges", "files"} and d["meta"]["title"] == "t" and d["meta"]["live"] is True
    kinds = [n["kind"] for n in d["nodes"]]
    assert kinds.count("call") == 2 and kinds.count("command") == 1 and kinds.count("agent") == 1
    done, running = sorted((n for n in d["nodes"] if n["kind"] == "call"), key=lambda n: n["ts_start"])
    # how much of a long result the record holds is said, not hidden
    assert done["result"]["chars"] == 5000 and len(done["result"]["head"]) == 2048
    assert running["pending"] is True and d["meta"]["counts"]["pending_calls"] == 1
    # the harness's own id is on the call and on the command, for a host that shows the same log
    assert (done["tool_use_id"], running["tool_use_id"]) == ("toolu_1", "toolu_3")
    assert next(n for n in d["nodes"] if n["kind"] == "command")["tool_use_id"] == "toolu_2"
    agent = next(n for n in d["nodes"] if n["kind"] == "agent")
    assert agent["ts_end"] is None
    assert d["files"]["dirs"] == [""] and [r[1] for r in d["files"]["rows"]] == ["card.dat"]
    assert any(e["kind"] == "used" for e in d["edges"])
    assert str(sb) in json.dumps(d)                  # a local view keeps its paths
    red = session.viewer_data(s, redact=True)
    assert str(sb) not in json.dumps(red) and red["meta"]["live"] is False
    # the cheapest view of a running session leaves the sandbox unread
    bare = session.viewer_data(s, live=True, files=False)
    assert bare["files"]["rows"] == [] and not [n for n in bare["nodes"] if n["kind"] == "file"]


def test_session_record_prefers_a_captured_trace(hylo_session, tmp_path):
    s, sb = hylo_session
    t = tmp_path / "trace"
    t.mkdir()
    call = {"schema": "toolbase-call/1", "id": "c-00000000aa", "agent": "ag-root0000001",
            "ts_start": "1970-01-01T00:16:41.000Z", "ts_end": "1970-01-01T00:16:42.000Z", "toolkit": "heptapod",
            "version": "9.9", "tool": "Run", "args": {"card": "card.dat"}, "ok": True, "error": None,
            "result": {"sha256": "0" * 64, "head": "captured"}, "files": [], "parent": None}
    (t / "calls.jsonl").write_text(json.dumps(call) + "\n")
    r = session.record(s, trace_dir=t)
    calls = [n for n in r["trace"]["nodes"] if n["kind"] == "call"]
    assert [(c["id"], c["version"], c["result"]["head"]) for c in calls] == [("c-00000000aa", "9.9", "captured")]
    assert [n["label"] for n in r["trace"]["nodes"] if n["kind"] == "agent"] == ["root"]
    assert r["trace"]["schema"] == "tooltrace-record/1" and r["files"][0]["path"] == "card.dat"
