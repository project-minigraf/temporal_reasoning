# Privacy Policy

**Last updated: 2026-12-16**

## Data collection

Temporal Reasoning stores memory locally in the graph, its search index and a
separate turn history. It sends no telemetry to Minigraf. Your agent can read
memory through MCP tools and receives matching facts as context.

Memory writes also store their source and, when available, the branch name,
session ID and Git `user.name` in the graph and its search index. Deferred hook
writes carry these values in the local spool until applied. Anyone with graph
access can query them. Retracting an individual description leaves this shared
entity metadata in place.

## LLM-based extraction (optional)

If you enable LLM-based extraction by setting `MINIGRAF_EXTRACTION_STRATEGY=llm`, the exchange and canonical memory context go to the configured model provider using your API key. The `agent` strategy uses the connected client's sampling service. This feature is disabled by default (`MINIGRAF_EXTRACTION_STRATEGY=heuristic`).

## Local turn history

`<graph_path>.trace.sqlite3` stores session and turn IDs, tokenized search terms,
retrieved and injected facts, scores, references, timings, and memory changes
with their source and model when known. Search terms can reveal much of a prompt.
Response text and tool arguments are matched locally and are not saved as raw
transcripts in the trace. Facts and search terms can include sensitive content.

The history persists until you remove it. Retraction changes the graph and
search index while earlier traces retain the fact. Setting `MINIGRAF_MEMORY_STATUS=off`
hides status messages and leaves recording active. To clear history, stop the
server and hooks and remove the trace file and its SQLite side files. This also
clears usage totals and turn history. Graph provenance persists. Keep
`*.trace.sqlite3` and `*.trace.sqlite3-*` out of version control.

## Contact

For privacy-related questions, open an issue at [github.com/project-minigraf/temporal_reasoning](https://github.com/project-minigraf/temporal_reasoning/issues).
