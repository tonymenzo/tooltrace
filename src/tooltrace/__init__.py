"""tooltrace: provenance traces of agent runs.

Reads trace directories (``agents.jsonl``, ``calls.jsonl``,
``messages.jsonl``; the format is in ``docs/FORMAT.md`` and ``tooltrace.spec``),
imports them from other logs (Conjure sessions), and exports a self-contained
record with an offline viewer. Stdlib only.
"""

__version__ = "0.1.0"
