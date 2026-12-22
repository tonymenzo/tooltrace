# The trace format

This is the specification of the files tooltrace reads and writes. Its
executable form is `tooltrace.spec` (`tooltrace validate <trace-dir>`).

There are two layers:

- a **trace directory**: append-only JSONL entries written while a run goes
  (by toolbase's capture, by a harness, or after the fact by
  `tooltrace import`);
- a **record**, the run's record: what `tooltrace export` makes from a trace directory, for
  sharing and viewing.

## Versions

Every entry kind with a `schema` field names it as `<name>/<major>`
(`toolbase-call/1`, `tooltrace-record/1`, `tooltrace-files/1`).

- Adding an optional key, or a new event kind, keeps the major. Readers ignore
  keys and events they do not know.
- Removing or renaming a key, changing its type or meaning, or making an
  optional key required, bumps the major. A reader rejects a major it does not
  know (`tooltrace validate` reports it).
- `agents.jsonl` and `messages.jsonl` lines carry no `schema` field; they are
  versioned with `toolbase-call` (a breaking change to them bumps it too).

The call entry keeps its name `toolbase-call` because toolbase writes it;
tooltrace owns this spec, and toolbase's tests check its entries against it.

## Trace directory

Append-only JSONL, one entry per line, UTF-8. A writer appends each line with
one write, so a killed run keeps every entry up to the kill; at worst the
last line is torn, and readers skip it (`validate` reports it as a note).
Timestamps are ISO 8601 UTC with a `Z` suffix, millisecond precision.

### `agents.jsonl`

```json
{"event": "agent_started", "id": "ag-…", "label": "…", "parent": "ag-…" | null,
 "model": "…" | null, "engine": "…" | null, "harness": "…" | null, "ts": "…Z"}
{"event": "agent_ended", "id": "ag-…", "ts": "…Z"}
```

All keys required (values may be null as shown). An agent with no
`agent_ended` is reported as never ended (the run was still going, crashed or
was killed).

### `calls.jsonl` (schema `toolbase-call/1`)

```json
{"schema": "toolbase-call/1", "id": "c-7f3a9e01bc", "agent": "ag-…",
 "ts_start": "2026-11-15T22:18:03.120Z", "ts_end": "2026-11-15T22:19:41.002Z",
 "toolkit": "heptapod", "version": "3.14.1", "tool": "MadGraphFromRunCard",
 "args": {"…": "…"}, "ok": true, "error": null,
 "result": {"sha256": "…", "head": "first 2048 characters"},
 "files": [{"path": "samples/x/unweighted_events.lhe.gz", "bytes": 183000000,
            "mtime": "…Z", "sha256": "…" | null}],
 "parent": null}
```

All keys required.

- `id`: unique within the directory; treat as opaque (toolbase: `c-` and 10
  hex digits; importers derive it from the harness's tool-use id).
- `tool`: the toolkit's own tool name; `version` the version served, or null.
- `args`: secret-looking keys (password, token, key, secret, auth,
  credential) replaced by `***REDACTED***`; strings over 16 kB cut.
- `ok`: false on any failure, with the message in `error`.
- `result`: sha256 of the full text the tool returned, and its first 2048
  characters. Optional `chars`: the length of the full text, so a reader can
  say how much the head leaves out (`tooltrace import` writes it).
- `files`: regular files named in the arguments or the result (or declared by
  the toolkit) that existed when the call ended: `path` relative to the
  toolkit's base directory (the sandbox) when under it, else absolute; `bytes`;
  `mtime`; `sha256`, null when larger than the writer's hash limit.
- `parent`: null, or the id of the call on whose behalf this one ran (a job's
  inner call names its `SubmitJob`).
- Optional `pending: true`: the log had the request and no result (the call
  was still running when it was read, or the run ended first). Such an entry
  has `ok: false`, an `error` saying so, and `ts_end` equal to `ts_start`;
  readers show it as unfinished, not failed.

### `messages.jsonl` (optional; written by harnesses)

```json
{"event": "spawn", "ts": "…Z", "from": "ag-…" | null, "to": "ag-…",
 "label": "…", "role_prompt": "…", "initial_message": "…" | null,
 "model": "…", "engine": "…", "toolkits": {…} | "…" | null}
{"event": "send", "ts": "…Z", "from": "ag-…" | "@user" | "@system", "to": "ag-…",
 "body": "…" | {…}, "msg_id": "msg-…", "thread_id": "msg-…"}
{"event": "terminate", "ts": "…Z", "from": "ag-…" | "oneshot" | null, "to": "ag-…",
 "cascade": true}
```

`event`, `ts`, `from` and `to` are required; `spawn` also requires `label`,
`role_prompt` and `initial_message`, `send` requires `body`. Senders that are
not agents start with `@`. A `spawn` may carry `sandbox_dir`, the agent's
working directory as it saw it: when that is not where the sandbox is at
export (a run in a container, mounted at `/work/workspace`), export reads
paths under it as paths in the sandbox and redacts it as the sandbox.

### `commands.jsonl` (optional; written by harnesses)

```json
{"id": "cmd-<10 hex of sha256(tool_use_id)>", "agent": "ag-…", "tool": "Bash",
 "tool_use_id": "toolu_…", "ts_start": "…Z", "ts_end": "…Z",
 "command": "python3 scripts/reach.py", "ok": true}
```

One line per shell command an agent ran, written when its result arrives.
The id is the one a transcript reader gives the same tool use, so export
merges the two, keeping the transcript's richer entry (cwd, exit code,
output). With this file present, export needs no `--commands` to show the
run's commands.

## Record (`tooltrace export`)

### Layout

| File | Contents |
|---|---|
| `index.html` | the viewer, CSS, JS and data inlined; opens from disk, loads nothing from the network |
| `trace.json` | `{"schema": "tooltrace-record/1", "meta", "nodes", "edges"}` |
| `prov.json` | the same graph as a W3C PROV-JSON document |
| `files.json` | `{"schema": "tooltrace-files/1", "files": [...]}`, one row per file version |
| `files/<path>` | copies of small files, at their sandbox-relative paths |

**Nodes** (`kind`, `id`):

- `agent`, `ag-…` (and `@user`, `@system` for hylo's external senders): label,
  parent, model, engine, harness, `ts_start`/`ts_end`, `spawn` (the id of the
  spawn message holding the brief), `terminated`.
- `call`, `c-…`: the `calls.jsonl` entry (agent, toolkit, version, tool, args,
  ok, error, result head and hash, parent).
- `call` nodes may carry `pending` (above); `result` may carry `chars`.
- A `call` a script made, not the agent itself, carries `origin`: `{"kind": "script", "script", "cwd",
  "pid"}` as toolbase recorded it (never a command line). When a command of the same agent ran that
  script, the call has `ran_by` (the command's id) and the command has `ran_calls` (how many) and
  `ran_script`. The calls of one run of a script (one process) go to one command: the first that
  runs the script and ended no earlier than the run's last call, else the last that runs it and had
  ended before the run began.
- `command`, `cmd-<10 hex>`: a shell command or file-writing tool use from a
  transcript, or another tool of the harness (`builtin: true`: Read, Grep,
  Skill, ToolSearch; `rejected: true` for a toolkit tool the harness refused
  before the toolkit ran, which is therefore no call). A `builtin` command
  can use files and never generates them. The id is the sha256 of the harness's tool-use id, so it is stable
  across exports. Command text, agent, source reader(s), cwd, times, ok, exit
  code, output head and hash, `script` (the first named script file with its
  hash at export), `writes` for Write/Edit/apply_patch.
- `file`, `f-<12 hex of sha256>`: one content version; `paths`, `bytes`,
  `sha256`, `mtime`, `origin` (recorded, inferred, unknown), `present` (this
  version is in the sandbox now), `copied`. A file with no hash (over
  `--hash-limit`, or no sandbox) is `f-p<11 hex>` of path, size and mtime.
- `message`: `m-<msg id>` for a send (from, to, body, thread),
  `m-spawn-<agent>` for a spawn (role prompt, initial message, model, engine,
  toolkits).

**Edges** (`kind`, `from`, `to`, optional `ts`, `basis`, `inferred`):

| kind | from → to | meaning |
|---|---|---|
| `spawned` | parent agent → child agent | |
| `sent` | agent → message | |
| `received` | message → agent | |
| `called` | agent → call or command | |
| `used` | call or command → file | existed before it started |
| `generated` | call or command → file | written in its window |
| `child_of` | call → call | a toolkit's inner call (`parent`) |
| `ran` | command → call | a call made by the script the command ran (the call's `ran_by`) |

A call's recorded files are `used` when their mtime is before the call started
and `generated` when it falls in `[start − 0.5 s, end + 1 s]` (`basis:
recorded`). Commands' edges are always `inferred: true`:

- `used`, `basis: named`: a sandbox file the command names (resolved against its
  cwd and any `cd`), unchanged since before it started.
- `generated`, `basis: named` for Write/Edit/apply_patch paths.
- `generated` by mtime, for every sandbox file nothing generated directly:
  among the commands whose window holds the file's mtime, and the calls whose
  window holds it and whose arguments name one of its directories, the one
  that names it as a write target (`target+mtime`: `>`, `tee`, `-o`,
  `open(…, "w")`, `savefig(…)`) wins, then one that names the file
  (`named+mtime`), then the deepest named directory (`dir+mtime`), then the
  shortest window. A file written in a command's window that the command does
  not name is not attributed; `files.json` lists the commands as `candidates`.

Only versions some call or command names become graph nodes; every other file
is a row in `files.json`, with its inferred generator if any.

**files.json rows**: `path` (sandbox-relative), `bytes`, `mtime`, `sha256`,
`present`, `node` (graph node id, if any), `origin` (`recorded`, `inferred`,
`unknown`), `generated_by`, `basis`, `used_by`, `copied` (record path),
`candidates`, `before_trace` (unknown origin and older than the trace), `note`
(a recorded version no longer in the sandbox).

**Copies**: with `--copy graph` (default), the present files that are graph
nodes and at most `--copy-limit` bytes; `--copy all` copies every sandbox file
under the limit. Copying stops at `--copy-total`. Larger files are listed with
their hash, so the record verifies them without containing them.

**Clocks**: file times are the filesystem's and entry times the harness's. In
a run in a container the two can differ by a constant. Export measures it
from the files commands wrote by name (`mtime` minus the time the write
returned; the tightest group within 1.5 s, when it holds at least two writes
and at least half of them, and is a second or more), compares every file
time with that shift, records it as `meta.inference.clock_offset_s` and says
so in `meta.warnings`. Recorded `mtime` values are left as the filesystem
gave them.

**Meta**: beside the counts (`pending_calls` among them), `live` is true when
the record was built from a run still going, and `complete` is false when an
agent has no end or a line was torn.

**Redaction** (default): in every node, row and copied text file, the
sandbox's absolute path becomes `<sandbox>`, the trace directory's `<trace>`,
the home directory `~`, and the account's names (the login name, the home
directory's last component, and the account's full name, matched as whole
words) become `user`. `--redact <string>` replaces more (with `<redacted>`);
`--no-redact` keeps everything. A copied text file that changed under
redaction is marked `copy_redacted` (its `sha256` is of the original); a
binary file that contains a redacted string is not copied (`not_copied`).


### PROV mapping (`prov.json`)

Everything is in the `tb:` namespace (`urn:tooltrace:`); ids are
`tb:<node id>`, relations are blank nodes `_:e<n>`.

| trace | PROV-JSON |
|---|---|
| agent | `agent`, `prov:type` `prov:SoftwareAgent` (`prov:Person` for `@user`), `prov:label` |
| call | `activity`, `prov:type` `tb:ToolCall`, `prov:startTime`, `prov:endTime` |
| command | `activity`, `prov:type` `tb:ShellCommand` |
| file | `entity`, `prov:type` `tb:File`, `prov:location` (first path) |
| message | `entity`, `prov:type` `tb:Message` or `tb:Spawn`, `prov:value` (body or brief) |
| called | `wasAssociatedWith` (activity, agent) |
| used | `used` (activity, entity) |
| generated | `wasGeneratedBy` (entity, activity) |
| spawned | `actedOnBehalfOf` (delegate child, responsible parent) |
| child_of | `wasInformedBy` (informed child, informant parent) |
| ran | `wasInformedBy` (informed call, informant command) |
| sent | `wasAttributedTo` (message, sender) |
| received | `wasInfluencedBy` (influencee recipient, influencer message) |

Other fields become `tb:<field>` attributes; structured values (arguments,
toolkits) are JSON strings, since PROV-JSON attribute values are literals.
Inferred edges carry `tb:inferred` and `tb:basis`.


## Shell commands at export


| `--commands` | Reads | Agent |
|---|---|---|
| `hylo:<session dir>` (`conjure:` before hylo 0.3.0) | `agents/<agent-id>.jsonl`: `stream_end` `tool_calls` and `tool` results | the file name (exact) |
| `claude:<path>` | Claude Code `~/.claude/projects/<escaped cwd>/*.jsonl` (and `subagents/`): `tool_use` / `tool_result` | hylo's identity line (`Address id: …`) in the transcript, else its toolkit calls matched to `calls.jsonl` (tool, arguments, time), else the trace's only agent |
| `codex:<path>` | `rollout-*.jsonl` under a Codex home: `CommandExecution` items, or older `function_call`/`exec_command_end` | the home's directory name (`codex_homes/<agent-id>/`), else the identity line, else as above |

A session nothing attributes gets a placeholder agent `ag-<reader>-<session>`
and a note. The same tool use seen by two readers (hylo and Claude Code
share `toolu_…` ids) is merged; for a Codex agent, the rollout's commands
replace hylo's per-turn view. Codex item ids (`item_5`) repeat across turns
and agents, so a reader qualifies them (`<agent>:item_5`, `#2` from the
second appearance), and a command in the trace's `commands.jsonl` is matched
to the transcript's by agent, text without its shell quoting, files written
and time, keeping the id the harness logged.

`hylo:` also yields the harness's other tools as `builtin` commands; the
messaging tools (Spawn, Send, Recv, WaitFor, Terminate) are in the journal
and are repeated only when they failed.


## Importing a hylo session

`tooltrace import hylo <path>` takes a session directory (it holds
`journal.jsonl`), or a directory with one session under `sessions/`,
`hylo-native/sessions/` or a project's `.hylo/store/sessions/`.

- The sandbox is the journal's `sandbox_dir`; when that path is not on this
  machine (a container's), the directory under the project that ends the same
  way (`/work/workspace/<name>` gives `<project>/workspace/<name>`).
- A call's id is the one toolbase put at the end of the result
  (`[toolbase call c-…]`, removed from the result) when it is there, so an
  import and a capture of one run agree; otherwise it is derived from the
  tool-use id, qualified by the agent for Codex.
- Toolkit versions come from `--version`, the session's `manifest.json`
  (`toolbase.toolkits`), the sandbox's `.hylo/run.json`, or a
  `preflight.json`, in that order.
- `ts_start` is when the model asked for the call; when calls queue, the
  call began later. `ts_end` is when the result arrived.
- Without `--live`, agents with no termination are ended at the journal's
  last event, as hylo ends them when the session shuts down.


## The viewer


`index.html` is `viewer.css` and `viewer.js` inlined with the data
(`docs/EMBEDDING.md` has the same two files mounted in a host page). It opens
on the **agent graph**: the agents as cards in spawn order (a state dot and
the label, model and engine, calls, shell commands, failures, duration,
messages received and sent), with elbows for the hierarchy and, on the
right, one arc per pair of agents that exchanged messages, with the count and
an arrowhead for each direction used. Hierarchy and Messages toggle the two;
the graph pans by dragging (or the arrow keys) and zooms with the wheel (or
`+`, `-`, Fit). A narrow container shows the same agents as an indented list.
The run's facts (harness, models, toolkit versions, span, counts, every
failed call and command) and the exporter's notes are in the bar's Run and
notes popovers. Selecting an agent opens its **work in order** beside the
graph:

- tool calls as boxes: the tool on the frame's top left, `toolkit@version`
  on the top right, then state (ok, failed, running, refused), the time from
  the agent's start, the clock time, the duration and the id (which copies a
  link). Closed, a box shows its arguments and result on one line each and
  the files it wrote. Open, it has the error, every argument (a long one
  folded, with the count of characters hidden; one cut at capture says how
  many were not recorded), the result (JSON pretty-printed, with how much of
  it the record holds and its sha256), the files in and out, links to the
  calls and commands that made its inputs and used its outputs, and a
  toolkit's inner calls (`parent`) nested;
- a file's row has its path (a long one gives up its directories before its
  name), the first 8 digits of its hash and its size, marked when the link is
  inferred; it opens to the full sha256, time and origin, with Open, Trace
  provenance and Show in Files;
- shell commands and file writes as the same box with a quiet frame, the
  command, its script with hash, output, and the files it wrote; the
  harness's own tools as a slighter box;
- the spawn brief at the top, and messages sent and received between the
  boxes.

The sequence is built in chunks as it scrolls and boxes off screen are not
laid out; it filters by text, kind (tool calls, shell, harness, messages),
tool and failure. Other views: **Provenance** (from a file, call or command,
its inputs to a chosen number of steps and what used it; dashed links are
inferred), **Timeline** (a lane per agent), **Files** (every file, with
origin, generator and copy; only the rows on screen are in the page). Dark
by default, light on the toggle, which is remembered. `--title` names the run.

Anchors open the viewer at a node: `index.html#c-<id>` and `#cmd-<id>` open the
agent with that box expanded, scrolled into view and outlined; `#ag-<id>`
opens the agent; `#m-<id>` the message; `#f-<sha256 prefix>` (4 or more hex
digits) the file's provenance, or its row when no call or command names it.
An id the trace does not have says so in a notice.


## Limits


- Files written by a toolkit's background job (heptapod `SubmitJob`) are not
  matched until the toolkit writes the job's work as child call entries
  (`child_call`); their outputs show as unknown origin.
- Command windows are when the harness saw the command start and return; a
  background command's later writes fall outside it.
- An imported call's start is when it was asked for, not when it began, and
  its files are those that have not changed since it ended.
- A constant difference between the filesystem's clock and the log's is
  corrected (above); one that drifts over a long run is not.
- A result's head is 2048 characters; the rest is not in the record.
- A script's hash is taken at export; `changed_since` marks a script modified
  after the command ran.
