# tooltrace

Provenance traces of agent runs: which agent did what, with which tool at which version, on which files, and what came out.

tooltrace turns the trace written during a run into a record: a self-contained directory with an offline viewer.

![The viewer: the agent graph and one agent's tool calls](docs/viewer.png)

It reads trace directories in the [trace format](docs/FORMAT.md), either captured by [toolbase](https://github.com/alexr314/toolbase) or imported from a [hylo](https://github.com/tonymenzo/hylo) session, and adds the agents' shell commands from Claude Code, Codex, or hylo transcripts.

## Install

Python 3.10 or later; no dependencies.

```sh
pip install git+https://github.com/tonymenzo/tooltrace
```

## Usage

```sh
# Build a trace from a hylo session (--live for one still running)
tooltrace import hylo path/to/session -o trace/

# Write the record: trace.json, prov.json (W3C PROV-JSON), files.json, files/, index.html
tooltrace export trace/ -o record/ --title my-run \
    --sandbox path/to/workspace \
    --commands hylo:path/to/session

# Open the viewer, optionally at one node (c-…, cmd-…, ag-…, m-…, f-<sha>)
tooltrace open record/ c-7f3a9e01bc

# Check a trace directory against the format
tooltrace validate trace/
```

`--commands` can be repeated and also takes `claude:<transcript directory>` and `codex:<Codex home>`. A toolbase trace (`<project>/.toolbase/traces/<session>/`) exports the same way, and `tb trace export` calls tooltrace when it is installed. Run `tooltrace <command> --help` for all options.

## Viewer

The record's `index.html` is a single static page that needs no server or network. It has four views:

| View | Shows |
|---|---|
| Agents | The agent graph, and each agent's tool calls, shell commands, and messages in order |
| Provenance | A file or call traced back to its inputs |
| Timeline | The run laid out in time |
| Files | Every file with its hash, size, and origin |

`index.html#c-<id>` opens a call directly, so a document can link its citations to the run. Keys `1` to `4` switch views, `g` goes to the find box in the bar (an agent by name, calls by tool, anything by its id) and `/` to the search of the view. The Tools switch on the agent graph shows which tools each agent called.

## Redaction

By default the sandbox path, the home directory, and the account's names are replaced (`<sandbox>`, `~`, `user`) in the record and in copied text files, and values of secret-looking argument keys are masked. `--redact <string>` replaces more; `--no-redact` keeps everything. Files over `--copy-limit` (1 MB) are listed with their hash but not copied.

Read a record before sharing it: redaction does not inspect what the agents themselves wrote.

## Embedding

The viewer is one stylesheet and one script that a host application can serve and mount in its own page, with data built in memory from a session that may still be running. See [docs/EMBEDDING.md](docs/EMBEDDING.md).

## Development

```sh
pip install -e '.[dev]'
pytest
```

## License

[MIT](LICENSE).
