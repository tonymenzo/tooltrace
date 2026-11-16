# tooltrace

Provenance traces of agent runs: who did what, with which tool at which
version, on which files, and what came out. tooltrace turns a run's trace
into a self-contained bundle with an offline viewer, the proof of work behind
a result an agent produced.

![The viewer: the agent graph and one agent's tool calls](docs/viewer.png)

It reads trace directories in the [trace format](docs/FORMAT.md), written by
[toolbase](https://github.com/alexr314/toolbase)'s capture or imported after
the fact from a Conjure session, and adds the agents' shell commands from
Claude Code, Codex or Conjure transcripts. Stdlib only, Python 3.10+.

## Commands

```sh
# a retroactive trace of a Conjure session (any past run)
tooltrace import conjure runs/x/conjure-native/sessions/x -o trace/

# the bundle: trace.json, prov.json (W3C PROV-JSON), files.json, files/, index.html
tooltrace export trace/ -o bundle/ --title x \
    --sandbox runs/x/workspace \
    --commands conjure:runs/x/conjure-native/sessions/x \
    --commands claude:~/.claude/projects/<escaped workspace path> \
    --commands codex:runs/x/conjure-native/codex_homes

# open the viewer (a node can be named: c-…, cmd-…, ag-…, m-…, f-<sha>)
tooltrace open bundle/ c-7f3a9e01bc

# check a trace directory against the format
tooltrace validate trace/
```

A toolbase trace (`<project>/.toolbase/traces/<session>/`) exports the same
way; `tb trace export` calls tooltrace when it is installed.

## The viewer

One static `index.html`, no server and no network. It opens on the agent
graph; selecting an agent shows its work in order: tool calls as boxes in the
style of a Phenomaton note's citations (tool and `toolkit@version` on an
orange frame, arguments, result, files with hashes, failures in red), shell
commands in grey, briefs and messages between them. Secondary views trace a
file or call back to its inputs, lay the run out on a timeline, and list every
file with its origin. `index.html#c-<id>` opens a call directly, so a note can
link its citations to the run.

## What a bundle shares

By default the sandbox path, the home directory and the account's names are
replaced (`<sandbox>`, `~`, `user`) in the bundle and in copied text files;
`--redact <string>` replaces more, `--no-redact` keeps everything. Files over
`--copy-limit` (1 MB) are listed with their hash, not copied.

## Development

```sh
PYTHONPATH=src python -m pytest -q
```

MIT licensed.
