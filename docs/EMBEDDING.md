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
| `theme` | follow the system | `"dark"`, `"light"` or `"auto"` (with `tokens: "own"`) |
| `hash` | `false` | read `location.hash` on mount and on `hashchange`, and write it on navigation |
| `open` | none | a node to open on mount |
| `onNavigate(id, {tab, kind})` | none | called when the reader moves: `id` is the node (`c-…`, `cmd-…`, `ag-…`, `m-…`, `f-<12 hex>`) or null, `tab` one of `agents`, `prov`, `timeline`, `files`. Not called for `handle.open` |
| `onOpenFile({path, sha256, bytes, node, copied, present})` | none | called when the reader asks to open a file. Return `false` to fall through to the default, which opens the record's copy (`filesBase` + `files/<path>`) in a new tab when the record has one |
| `filesBase` | `""` | where a record's `files/` directory is served |
| `linkFor(id)` | `"#" + id` | the link "Copy link" puts on the clipboard |
| `title` | the record's | the run's name |
| `brand` | `true` | `false` hides the wordmark and the run's name in the bar |
| `themeToggle` | `false` | show the viewer's own light/dark button |

| handle | |
|---|---|
| `open(id)` | open a node or a tab by name; false when the trace has none. An `f-` id may be any sha256 prefix of 4 or more digits |
| `setTheme("dark" \| "light" \| "auto")` | |
| `setData(data)` | show other data (a running session), keeping the tab, the agent, what is open and the scroll position |
| `destroy()` | remove the viewer's element and every listener and observer it added |
| `element`, `ready` | the root element; a promise for `{url}` |

## What the host can rely on

- One global, `TooltraceViewer`. No element ids. Every CSS rule is under
  `.tooltrace` (and `.tooltrace-page` for the standalone page), with a reset
  for the elements inside, so bare element rules of the host (`button`, `h2`,
  `pre`) do not reach in and nothing reaches out.
- No inline script, no `eval`, no `style` or `on…` attribute, no remote
  resource: it runs under `default-src 'self'; style-src 'self'
  'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'` (and does
  not need `'unsafe-inline'` for styles: positions are set through the CSSOM).
- Layout follows the container's width, not the window's (container
  queries at 1020, 760 and 460 px).
- Listeners on `window` and `document` are tied to the mount and removed by
  `destroy()`.

## Recolouring

Every colour, font and radius is a CSS custom property with hylo's name:
`--bg`, `--bg-2`, `--bg-3`, `--fg`, `--dim`, `--faint`, `--green` (the
accent), `--green-soft`, `--green-mid`, `--amber`, `--amber-soft`, `--red`,
`--red-soft`, `--cyan`, `--header`, `--border`, `--border-quiet`, `--radius`,
`--mono`, `--fs`. `--tool` is the tool call's frame and falls back to
`--cyan`; the `-soft` tokens fall back to a mix of their colour.

- With `tokens: "host"` the viewer declares none of them. A page that
  defines them on `:root` (hylo, or a skin of hylo) recolours the viewer and
  itself with one stylesheet, and its own light/dark switch carries through.
- With `tokens: "own"` (the default, and the standalone page) the viewer
  declares hylo's dark values, and the light ones under
  `[data-theme="light"]` or a light system. Override any of them on the root:

```css
.tooltrace.tooltrace { --green: #ffffff; --border: #ffffff; --header: #000000; }
```

## How it was checked

Driven with Playwright in Chrome and in WebKit: the standalone record from
`file://`, and a mount in a host page served with the policy above whose own
stylesheet has bare `button`, `h2`, `h3`, `input`, `pre`, `ul`, `li`, `dl`
rules. No policy violation and no console message in either; the host's rules
do not change the viewer's computed styles and the viewer's do not change the
host's; `window` and `document` listener counts return to their values before
the mount after `destroy()` (Chrome only: WebKit has no way to count them).
