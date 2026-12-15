# Embedding the viewer

The viewer is one stylesheet and one script, `viewer.css` and `viewer.js` in
`tooltrace/viewer/`. The record's standalone `index.html` is those two files
inlined with the record's data. A host application serves them as static
files and mounts the viewer in an element of its own page.

## Python: the data and the files

```python
from tooltrace import session, viewer

a = viewer.assets()
# {"dir": Path, "css": Path, "js": Path, "files": ["viewer.css", "viewer.js"],
#  "global": "TooltraceViewer", "root_class": "tooltrace"}

data = session.viewer_data(
    session_dir,            # a hylo session directory, or a run or project holding one
    sandbox=None,           # where the agents worked; found from the journal when left out
    trace_dir=None,         # the trace toolbase captured for the session, if any
    live=False,             # the session is still running
    title=None, commands=(), versions=None,
    hash_limit=64 * 1024 * 1024, redact=False, files=True)
# {"meta": {...}, "nodes": [...], "edges": [...], "files": {"dirs": [...], "rows": [...]}}
```

`viewer_data` writes nothing. `session.record(...)` takes the same arguments
and returns `{"trace": <trace.json document>, "files": <files.json rows>}`.

A session that is still running: pass `live=True` and build the data again
whenever the page asks. Agents with no termination are left open (the viewer
shows them running), a tool use with no result yet is a call marked
`pending`, and `meta.live` is true. File hashes are cached in the process by
path, size and mtime, so a second build reads only the files that changed:
on a 12-agent session with 3,500 files (212 MB) the first build took 5.8 s
and the next 0.45 s. `files=False` leaves the sandbox unread and took 0.05 s;
it gives the agents, calls, commands and messages with no file list.

## JavaScript: mounting

```html
<link rel="stylesheet" href="/static/tooltrace/viewer.css">
<script src="/static/tooltrace/viewer.js"></script>
```

```js
const handle = TooltraceViewer.mount(element, {data}, options);   // or {url: "/api/trace.json"}
```

`element` is any element with a size; the viewer fills it and adds one child
(`div.tooltrace`). With `{url}` the data is fetched (same origin, with
credentials) and `handle.ready` is a promise that resolves to the handle.

| option | default | |
|---|---|---|
| `tokens` | `"own"` | `"host"`: declare no colours, fonts or radius; take hylo's tokens from the page by inheritance |
| `theme` | `"dark"` | `"dark"`, `"light"`, or `"auto"` to follow the system (with `tokens: "own"`) |
| `hash` | `false` | read `location.hash` on mount and on `hashchange`, and write it on navigation |
| `open` | none | a node to open on mount |
| `onNavigate(id, {tab, kind})` | none | called when the reader moves: `id` is the node (`c-…`, `cmd-…`, `ag-…`, `m-…`, `f-<12 hex>`) or null, `tab` one of `agents`, `prov`, `timeline`, `files`. Not called for `handle.open` |
| `onOpenFile({path, sha256, bytes, node, copied, present})` | none | called when the reader asks to open a file. Return `false` to fall through to the default, which opens the record's copy (`filesBase` + `files/<path>`) in a new tab when the record has one |
| `filesBase` | `""` | where a record's `files/` directory is served |
| `linkFor(id)` | `"#" + id` | the link "Copy link" puts on the clipboard |
| `title` | the record's | the run's name |
| `brand` | `true` | `false` hides the wordmark and the run's name in the bar |
| `bar` | `"top"` | `"sub"`: the bar (the four views, the counts, the run) is a lower row with no background of its own, for a host that has a top bar already |
| `themeToggle` | `false` | show the viewer's own light/dark button |
| `find` | `true` | `false` leaves the find box out of the bar, for a host with a search of its own (`handle.open(id)` does the navigation) |

| handle | |
|---|---|
| `open(id)` | open a node or a tab by name; false when the trace has none. An `f-` id may be any sha256 prefix of 4 or more digits. The harness's own id for a tool use (`toolu_…`, `call_…`, `<agent>:item_3`; a node's `tool_use_id`, for a hylo session) opens that call or command, so a host that shows the same log can link to it |
| `setTheme("dark" \| "light" \| "auto")` | with `tokens: "own"`; a host with its own tokens switches them itself |
| `setData(data)` | show other data (a running session), keeping the tab, the agent, what is open and the scroll position |
| `destroy()` | remove the viewer's element and every listener and observer it added |
| `element`, `ready` | the root element; a promise for `{url}` |

## Finding and the keys

The bar has a find box (`find: false` leaves it out). It lists agents whose
name or id contains the text, any node whose id starts with it (`ag-…`,
`c-…`, `cmd-…`, `m-…`, `f-…`), and the calls and commands of tools whose
name contains it (`shell` for shell commands), 30 at a time. A whole id,
pasted, is the first match, read as `handle.open` reads it; Enter or a click
goes there, and `onNavigate` is called as for any other move.

Keys, when the focus is in the viewer (anywhere on the standalone page) and
not in a field: `1` to `4` for the views, `g` for the find box, `/` for the
search of the view in front (an agent's work, the files) or the find box
where the view has none. In the find box: the arrow keys, Enter, Escape.

The Agents view has three layers to switch: Hierarchy and Messages (edges),
and Tools, off at first, which puts under each agent a chip for each tool it
called with the count and the failures, the eight most used. A chip opens
the agent with its work filtered to that tool. The choice of Tools is kept
across `setData`.

## What the host can rely on

- One global, `TooltraceViewer`. No element ids but those generated per
  mount, all with one random prefix: the graph's arrowhead marker
  (`tt<random>-arr`) and the find box's list and its rows (`tt<random>-find`,
  `tt<random>-f<n>`). Every CSS rule is under
  `.tooltrace` (and `.tooltrace-page` for the standalone page), with a reset
  for the elements inside, so bare element rules of the host (`button`, `h2`,
  `pre`) do not reach in and nothing reaches out.
- No inline script, no `eval`, no `style` or `on…` attribute, no remote
  resource: it runs under `default-src 'self'; style-src 'self'
  'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'` (and does
  not need `'unsafe-inline'` for styles: positions are set through the CSSOM).
- Layout follows the container's width, not the window's (container
  queries at 1100, 760, 560 and 460 px; under 760 the agent graph gives way
  to the same agents as a list, and under 460 the bar takes two lines).
- Listeners on `window` and `document` are tied to the mount and removed by
  `destroy()`.

## Recolouring

The design is tooltrace's own (a dark page, an orange accent, a light
variant); the typeface, type scale and the shapes of boxes, graph cards and
edges are hylo's. Every colour, font and radius is a CSS custom property
with hylo's name, so one set of variables recolours both: `--bg`, `--bg-2`,
`--bg-3`, `--fg`, `--dim`, `--faint`, `--green` (the accent, whatever its
colour: orange by default), `--green-soft`, `--green-mid`, `--amber`,
`--amber-soft`, `--red`, `--red-soft`, `--cyan` (links),
`--header`, `--border`, `--border-quiet` (card borders), `--radius`,
`--mono`, `--fs`. Three more are the viewer's and optional: `--tool` (the
tool call's frame), `--msg` (everything that stands for a message: the
graph's arcs, arrowheads and count pills, a card's message counter, the
message cards in an agent's work, the timeline's message marks), both
falling back to the accent, and `--ok` (falls back to `--green-mid`). The
hierarchy lines are `--faint` and a selected card's outline is `--fg`, so
neither is mistaken for a message.

- With `tokens: "own"` (the default, and the standalone page) the viewer
  declares tooltrace's dark values with no attribute, so nothing is light
  before a choice is read, and the light ones under `[data-theme="light"]`
  (or a light system with `theme: "auto"`). The standalone page is dark from
  its first paint and puts a remembered choice of light on the body before
  anything is drawn. Override any token on the root:

```css
.tooltrace.tooltrace { --green: #1a7f37; --tool: #c86400; --msg: #6aa6d6; }
```

- With `tokens: "host"` the viewer declares none of them. A page that
  defines them on `:root` (hylo, or a skin of hylo) recolours the viewer and
  itself with one stylesheet, and its own light/dark switch carries through:
  under hylo's tokens the accent, the tool frames and the messages are green,
  under a white-on-black skin they are white, unless the host sets `--tool`
  or `--msg`.

## How it was checked

Driven with Playwright in Chrome and in WebKit: the standalone record from
`file://`, and a mount in a host page served with the policy above whose own
stylesheet has bare `button`, `h2`, `h3`, `input`, `pre`, `ul`, `li`, `dl`
rules. No policy violation and no console message in either; the host's rules
do not change the viewer's computed styles and the viewer's do not change the
host's; `window` and `document` listener counts return to their values before
the mount after `destroy()` (Chrome only: WebKit has no way to count them).
