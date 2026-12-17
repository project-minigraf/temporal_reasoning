# Temporal Reasoning

Temporal Reasoning is a graph memory store for coding agents. Use Datalog to query earlier states, follow dependencies, and connect changes in code structure to recorded decisions.

## Example queries

These examples use dependencies and recorded decisions in the same graph:

```datalog
; What did the dependency graph look like before the auth refactor?
[:find ?caller ?callee
 :as-of 30
 :where [?caller :calls ?callee]]

; When did this coupling first appear — and what decision caused it?
[:find ?reason
 :where [:dependency/service-a :depends-on :dependency/service-b]
        [?d :motivated-by ?c]
        [?c :description ?reason]]

; Which modules were coupled to the payment service when we made the DB decision?
[:find ?desc
 :as-of 15
 :where [?module :depends-on :dependency/payment]
        [?module :description ?desc]]
```

Decisions and changes to code structure are stored in the same graph, so one query can join them. See [Phase 5](ROADMAP.md) for code structure evolution from git history.

## Why Temporal Reasoning?

Use transaction-time queries to see what the graph contained at an earlier point and how it changed.

**Time travel.** Every write is stamped with a transaction number. You can query the graph as it existed at any past transaction:

```
# Decision made in session 1, transaction 3
minigraf_transact(facts='[[:decision/db :description "PostgreSQL"]]',
                  reason="Initial choice")

# Changed in session 4, transaction 11
minigraf_retract(facts='[[:decision/db :description "PostgreSQL"]]',
                 reason="Switching to CockroachDB for geo-distribution")
minigraf_transact(facts='[[:decision/db :description "CockroachDB"]]',
                  reason="Switching to CockroachDB for geo-distribution")

# Later: what did we think the database was before session 4?
minigraf_query(datalog='[:find ?d :as-of 10 :where [:decision/db :description ?d]]')
# → "PostgreSQL"

# What do we think now?
minigraf_query(datalog='[:find ?d :where [:decision/db :description ?d]]')
# → "CockroachDB"
```

**Retraction with preserved history.** Retracting a fact keeps it available in queries about earlier transactions. If you recorded a reason for the change, you can query that too.

**Exact Datalog queries, not fuzzy search.** Datalog returns facts that satisfy the query. It does not rank them by embedding similarity.

**Graph traversal.** Store a call between services as a `:calls` edge, such as `:calls :dependency/auth-service`, and follow it with Datalog joins. Fixed-depth transitive queries (2-hop, 3-hop) are expressed as multi-hop joins. Rules unify multiple edge types under a single named relation.

**Local and offline.** The default configuration runs locally and stores the graph in a file. Optional LLM extraction uses Anthropic’s API and requires a network connection and API key.

## Architecture

```
┌──────────────────────────────────────────────────────────────────┐
│                        AI Coding Agent                            │
│                 (Claude Code, OpenCode, Codex)                   │
└──────────┬───────────────────────────────────────┬───────────────┘
           │ MCP tool calls                        │ per-turn hooks
           │ (minigraf_query, minigraf_transact, …)    │ (UserPromptSubmit / Stop)
           ▼                                       ▼
┌──────────────────────────┐         ┌─────────────────────────────┐
│   MCP Server             │         │   Hook scripts              │
│   mcp_server.py          │◄────────│   prepare_hook.py           │
│   (persistent stdio)     │         │   finalize_hook.py          │
└──────────┬───────────────┘         └─────────────────────────────┘
           │
           ▼
┌──────────────────────────────────────────────────────────────────┐
│              MiniGrafDb Python binding (minigraf package)         │
│              https://github.com/project-minigraf/minigraf              │
│   - Bi-temporal Datalog engine                                   │
│   - Transaction time + Valid time                                │
└──────────┬───────────────────────────────────────────────────────┘
           │
           ▼
┌──────────────────────────────────────────────────────────────────┐
│              Graph File                                           │
│              memory.graph  (current working directory)           │
└──────────────────────────────────────────────────────────────────┘
```

## Install

Two tiers. The difference is auto-memory, not the tool set.

| | MCP server only | Full install |
|---|---|---|
| Clone required | no | yes |
| MCP tools (`minigraf_query`, `minigraf_transact`, …) | ✓ | ✓ |
| `SKILL.md` synced into the project | — | ✓ |
| Per-turn auto-memory hooks | — | ✓ |
| Graph pinned to the project directory | — | ✓ |

### MCP server only

Point any MCP-capable agent at the published package. No clone and no virtualenv — `uvx` fetches it:

```json
{
  "mcpServers": {
    "temporal-reasoning": {
      "type": "stdio",
      "command": "uvx",
      "args": ["--with", "minigraf>=3.0.0a0", "temporal-reasoning[git-ingestion]"]
    }
  }
}
```

Include `[git-ingestion]` to install Tree-sitter. Without it, Git ingestion skips code-structure extraction (issue #93).

Keep `--with "minigraf>=3.0.0a0"` while MiniGraf 3 is a prerelease. Without it, `uvx` installs temporal-reasoning 0.9.0, which uses MiniGraf 2.x and cannot open a graph already upgraded to format v8 (issue #433). If your configuration has only `temporal-reasoning[git-ingestion]` in `args`, add the option or re-run `install.py --harness claude-code`.

Without `MINIGRAF_GRAPH_PATH`, the server opens `memory.graph` in its working directory. This setup does not install hooks or `SKILL.md`. The agent sees the tool descriptions and examples, but not the skill's syntax, entity types, or write policy. To save facts, the agent must call the tools.

**Upgrading a MiniGraf 2.x graph.** The first writable open with MiniGraf 3.0.0a0 converts the graph from format v7 to v8 in place. If you need to reopen it with v2, stop the server and back up the graph and its sidecars before the upgrade. In v3, reasserting the same entity, attribute, and value replaces its valid-time window. To query an earlier window, use `:as-of` to select the transaction where that window was current, together with `:valid-at`.

### Full install

`install.py` requires an explicit `--harness` so it only touches the files for the agent you're setting up: `claude-code`, `opencode`, or `codex`.

```bash
git clone https://github.com/project-minigraf/temporal_reasoning
cd /your/project
python /path/to/temporal_reasoning/install.py --harness claude-code
```

Run `install.py` from your project root. The installer creates a virtual environment and installs dependencies. For Claude Code, it copies the skill to `.claude/skills/temporal-reasoning` and updates the project's `.mcp.json` and `.claude/settings*.json`.

**Optional — LLM extraction strategy:** `install.py` defaults to heuristic (regex) extraction, which requires no API key. To use LLM-based extraction, set `MINIGRAF_EXTRACTION_STRATEGY=llm` and `ANTHROPIC_API_KEY=<your key>` in `.claude/settings.local.json` after running the script.

**Upgrading from the MCP-only setup in Claude Code.** Clone the repository and run `install.py --harness claude-code` from the project root. The installer updates the `uvx` invocation and preserves every existing environment setting in the project's `temporal-reasoning` entry in `.mcp.json`. If `MINIGRAF_GRAPH_PATH` is missing, it defaults to `<your project>/memory.graph`. If `MINIGRAF_INDEX_PATH` is missing, it defaults to the configured graph path with `.fts.sqlite3` appended. If your previous setup supplied either path outside `.mcp.json`, put that path in the entry's `env` before upgrading.

### OpenCode

```bash
python /path/to/temporal_reasoning/install.py --harness opencode
```

The installer copies the skill to `.opencode/skills/temporal-reasoning`. Set up the MCP server manually by merging the configuration in `hooks/opencode.json` and filling in the paths. OpenCode does not run the automatic memory hooks; call `memory_prepare_turn` and `memory_finalize_turn` as described in `SKILL.md`.

### Codex CLI

```bash
python /path/to/temporal_reasoning/install.py --harness codex
```

This syncs the skill into `.agents/skills/temporal-reasoning` — Codex CLI's documented project-local skill scope (it scans `.agents/skills` from the current working directory up to the repository root). The installer also registers the MCP server in the target project's `.codex/config.toml`, using the installer virtualenv and an absolute project graph path. Existing settings and server registrations are preserved. Trust the project and restart Codex to load the configuration. The installer adds `UserPromptSubmit` and `Stop` memory hooks. Open `/hooks` to review and trust their definitions; until trusted, Codex skips them. Both hooks read the MCP configuration so they use the same graph and extraction settings, even from subdirectories. Existing hook groups are preserved. If hooks are disabled or unavailable in your client, use explicit memory tool calls per `SKILL.md`. For manual setup, see `hooks/codex.toml`.

## Quick Start

From an MCP client, call the tools below. For direct Python access to the graph, see the separate `MiniGrafDb` example.

```
# Store a decision
minigraf_transact(
    facts='[[:decision/cache-strategy :description "use Redis"]]',
    reason="Architecture decision for low-latency caching")

# Query stored descriptions
minigraf_query(datalog='[:find ?d :where [?e :description ?d]]')
```

To read the graph from your own Python without the server, use the `minigraf`
package's `MiniGrafDb` directly:

```python
from minigraf import MiniGrafDb

db = MiniGrafDb.open("memory.graph")
print(db.execute('(query [:find ?d :where [?e :description ?d]])'))
```

Only one `MiniGrafDb` handle may be live per process, and the MCP server holds
one whenever it is running — see "Single-handle invariant" in `CLAUDE.md`.

## Storage Location

Default: `memory.graph` in the current working directory.

Override: `MINIGRAF_GRAPH_PATH=/custom/path python ...`

The memory-retrieval index lives beside it at `<graph_path>.fts.sqlite3`
(override with `MINIGRAF_INDEX_PATH`). It is written from the same triples in
the same transaction boundary but by a different storage engine, which is what
lets `evals/at_scale/fact_audit.py` cross-check the graph against it. Delete
both together when starting a graph over.

## Per-Turn Auto-Memory

With the hooks in `hooks/claude-code.json` enabled, Claude Code loads matching memory before each turn and tries to save new facts after it. The agent does not have to call the memory tools.

### Prepare phase (before the turn)

`prepare_hook.py` fires on the `UserPromptSubmit` event. It:

1. Tokenizes the user's message, dropping stop words and single-character tokens (a reply of just "A" or "yes, and 2" matches nothing).
2. Runs a BM25 full-text query against the fact index (`<graph_path>.fts.sqlite3`), restricted to **memory facts** — `:decision/`, `:preference/`, `:constraint/`, `:dependency/` entities. The hook excludes ingested functions, commits, and lineage records because common words matched too many of them (#354). Use `minigraf_query` to explore code structure. For an ingested repository, the hook suggests this tool when the prompt asks to build or fix code. Historical facts are included, labeled with their validity window.
3. Scans up to `MINIGRAF_PREPARE_SCAN_LIMIT` rows (default 50) and collapses them into one line per entity, at most `MINIGRAF_PREPARE_MAX_ENTITIES` (default 8), best match first.
4. Returns the results as `hookSpecificOutput.additionalContext` (with `hookEventName: "UserPromptSubmit"`), which Claude Code adds to the agent's context for that turn. The nesting is required: a top-level `additionalContext` is silently ignored, which is how this hook's output went unused until #344.

### Finalize phase (after the turn)

`finalize_hook.py` fires on the `Stop` event. It reads the last user+assistant exchange from the transcript, then runs the configured extraction strategy:

| Strategy | Behaviour |
|----------|-----------|
| `heuristic` (default) | Looks for phrases such as "we'll use X", "decided to use X", "always use X", and "depends on X", and writes the matches as `:decision/`, `:preference/`, `:constraint/`, or `:dependency/` entities. |
| `llm` | Sends the exchange to a lightweight Claude model (`claude-haiku-4-5-20251001` by default) with a structured prompt. The model returns a Datalog `transact` expression; an optional `; valid-at: YYYY-MM-DD` comment sets the fact's valid time. Falls back to the `heuristic` strategy on error. |
| `agent` | Uses MCP sampling to ask the connected agent itself for a memory block in the same Datalog format. |

### Inspect automatic memory

Claude Code shows a short status message when memory adds context or writes facts.
For example, `memory: 1 fact injected (1 decision)`. The Stop message includes running
session totals. Set `MINIGRAF_MEMORY_STATUS` under `env` in
`.claude/settings.local.json` to `full` to show entity names or `off` to hide messages.
This setting controls display only. The [SessionEnd hook](https://code.claude.com/docs/en/hooks#sessionend)
uses an OSC 9 notification for the final totals on compatible interactive terminals.
Claude Code discards ordinary status messages at session end.

| Claude Code command | MCP call | Output |
|---|---|---|
| `/temporal-reasoning:stats` | `memory_stats()` | Turns, injections, references, writes and retractions by source, most referenced entities, average hook times and graph size |
| `/temporal-reasoning:stats --all` | `memory_stats(all=True)` | Totals across sessions for this graph |
| `/temporal-reasoning:stats --turn 12` | `memory_trace(turn=12)` or `memory_stats(turn=12)` | Search terms, ranked rows, injected context, references and writes for turn 12 |
| `/temporal-reasoning:summarize cache` | `memory_summarize(topic="cache")` | Current memory, recent writes and recent retractions. Omit the topic for all subjects. |

The trace records both raw FTS5 `bm25` and adjusted `score` (lower ranks first).
The used rate divides referenced facts by injected facts. A reference is a
case-insensitive match of an entity ident or whole value in the assistant's
response or tool inputs. Each fact counts at most once per turn. This can miss
paraphrases or count coincidental mentions. User text and tool results are excluded.
The graph counts include current indexed triples across all namespaces. Times are
averages in milliseconds for recorded prepare and finalize calls.

Each prepare starts a numbered turn within the session. Hooks use the host session
ID. For other clients, pass the same `session_id` on prepare, writes, finalize and
reports when the host provides no stable ID. Otherwise MCP uses the server process
lifetime. A standalone write outside any prepared turn is included in session totals.
Queued facts count as stored once ingestion applies them.

The local `<graph_path>.trace.sqlite3` file persists across index rebuilds and
can contain sensitive search terms and fact values, including retracted facts.
Keep it and its SQLite side files out of version control. See [Privacy](PRIVACY.md).

### Start ingestion and manage memory

The Claude Code plugin asks for confirmation before starting or stopping a run,
storing facts or retracting data. Use `--raw` for the MCP response in JSON.
Other clients can call the same tools directly.

| Claude Code command | MCP tool | What happens |
|---|---|---|
| `/temporal-reasoning:ingest` | `minigraf_ingest_status`, then `minigraf_ingest_git` | Shows an active job or previews the repo, branch and ignored paths before starting or resuming |
| `/temporal-reasoning:ingest status` | `minigraf_ingest_status` | Shows progress and elapsed time during a run, or a summary after completion |
| `/temporal-reasoning:ingest stop` | `minigraf_ingest_git(action="stop")` | Requests a pause between commits on this server |
| `/temporal-reasoning:audit` | `minigraf_audit(dry_run=True)` | Reports current schema violations without changing memory |
| `/temporal-reasoning:audit --fix` | `minigraf_audit` | Previews violations, then rechecks and retracts only approved entities that still violate the schema |
| `/temporal-reasoning:remember` | `minigraf_transact` | Stores the exact facts and reason you provide |
| `/temporal-reasoning:forget` | `minigraf_retract` | Ends current validity and preserves earlier history. Use `--correct` only for a recording error. |

The server starts ingestion automatically unless you set
`MINIGRAF_NO_AUTO_INGEST=1` before launching it. Add one pattern per
line to `.temporalignore` before the first run to skip additional paths.
Check `ingest status` during the run and after it finishes. The summary reports
commits written, skipped and failed, elapsed time and the net change in indexed
Git entities and facts, including history. Counts exclude memory writes and
ingestion bookkeeping. A finished run can still have gaps in visibility or lineage.

For example, record a decision and later close it when it changes.

```text
/temporal-reasoning:remember [[:decision/cache :description "Use Redis"]] --reason Cache choice
/temporal-reasoning:forget [[:decision/cache :description "Use Redis"]] --reason Cache retired
```

### Configuration

**Storage**

| Environment variable | Default | Effect |
|----------------------|---------|--------|
| `MINIGRAF_GRAPH_PATH` | `memory.graph` in cwd | Graph file location |
| `MINIGRAF_INDEX_PATH` | `<graph_path>.fts.sqlite3` | Fact-index location |

**Memory extraction and retrieval**

| Environment variable | Default | Effect |
|----------------------|---------|--------|
| `MINIGRAF_MEMORY_STATUS` | `summary` | Claude Code hook display level (`off`, `summary`, `full`) |
| `MINIGRAF_EXTRACTION_STRATEGY` | `heuristic` | Finalize strategy: `heuristic`, `llm`, or `agent` |
| `MINIGRAF_LLM_MODEL` | `claude-haiku-4-5-20251001` | Model used when the strategy is `llm` |
| `MINIGRAF_LLM_TIMEOUT_SECONDS` | `30` | Per-call timeout for the `llm` strategy |
| `ANTHROPIC_API_KEY` | — | Required for the `llm` strategy with a Claude model |
| `OPENAI_API_KEY` | — | Required for the `llm` strategy when `MINIGRAF_LLM_MODEL` is an OpenAI model (e.g. `gpt-4o-mini`) |
| `MINIGRAF_PREPARE_SCAN_LIMIT` | `50` | Max index rows the prepare phase scans before grouping by entity |
| `MINIGRAF_PREPARE_MAX_ENTITIES` | `8` | Max entities (one line each) the prepare phase injects |
| `MINIGRAF_MEMORY_BOOST` | `2.0` | Ranking boost for decision/preference/constraint/dependency facts over ingested code structure. The prepare phase injects memory facts only, so the boost has no effect there |
| `MINIGRAF_AUTO_MEMORY_DISCOUNT` | `1.0` | Score multiplier for memory entities with only an automatic source. Set to `0.9` for a 10% discount. Explicit, mixed and unknown sources keep their scores |
| `MINIGRAF_HISTORICAL_DISCOUNT` | `0.5` | Ranking discount for historical facts; below 1.0 demotes them, 1.0 is neutral |
| `MINIGRAF_MAX_FACT_VALUE_LENGTH` | `4096` | Cap on a string-valued fact; a longer value is a schema violation |

**Git ingestion**

| Environment variable | Default | Effect |
|----------------------|---------|--------|
| `MINIGRAF_NO_AUTO_INGEST` | unset | Set to `1` to suppress the ingestion that auto-starts at server boot |
| `MINIGRAF_GIT_BRANCH` | auto-detected `main`/`master` | Branch to walk, falling back to `HEAD` if neither exists |
| `MINIGRAF_INGEST_IGNORE` | — | Extra comma-separated globs/prefixes to skip, added to the defaults (see also a repo-local `.temporalignore`) |
| `MINIGRAF_INGEST_WORKERS` | `min(32, cpu_count())` | Extraction worker processes |
| `MINIGRAF_INGEST_STREAM_RATIO` | `1:1` | Commits per round for the forward:reverse walk; `1000000:1` is effectively oldest-first |
| `MINIGRAF_INGEST_CHECKPOINT_DUTY` | `0.05` | Fraction of wall clock ingestion may spend on WAL compaction |
| `MINIGRAF_INGEST_TRACE_PATH` | unset | Append one JSON object per applied commit for cost attribution |
| `MINIGRAF_OWNER_HINT_TTL` | `30.0` | Seconds before the `<graph_path>.owner` advisory hint is treated as stale |
| `MINIGRAF_MATCH_MAX_POOL` | `3000` | Cap on the rename matcher's candidate pool |

## Files

| File | Purpose |
|------|---------|
| `mcp_server.py` | Persistent stdio MCP server — the only runtime interface to the graph |
| `fact_index.py` | SQLite FTS5 fact index behind `memory_prepare_turn` retrieval |
| `frontier_registry.py` | Per-position claim registry for the two ingestion streams |
| `memory_trace.py` | Local turn traces, provenance and usage reports |
| `hooks/session_end_hook.py` | Claude Code session report |
| `hooks/prepare_hook.py` | Claude Code UserPromptSubmit hook — injects memory context |
| `hooks/finalize_hook.py` | Claude Code Stop hook — extracts and stores facts |
| `hooks/claude-code.json` | Hook + MCP configuration for Claude Code |
| `report_issue.py` | GitHub issue reporter |
| `install.py` / `uninstall.py` | Setup script and its undo |
| `pyproject.toml` | Python packaging |
| `skill.json`, `tools/*.json` | Portable skill manifest and the thirteen tool schemas, generated from `mcp_server._TOOLS` |

## Tools

- **minigraf_query** — Query memory with Datalog
- **minigraf_transact** — Store facts (reason required; optional `valid_at` backdates when they became true)
- **minigraf_retract** — Record that facts no longer hold: closes their valid window at now or `valid_at`, keeping history (`mode="correct"` withdraws a fact recorded in error)
- **minigraf_rule** — Register a Datalog rule for the server session (recursive traversal)
- **minigraf_report_issue** — File GitHub issues
- **memory_prepare_turn** — Retrieve relevant context for the current user message
- **memory_finalize_turn** — Extract and store memorable facts after a turn
- **memory_trace** — Inspect one turn's retrieval, injections and usage
- **memory_stats** — Review session or all-session usage
- **memory_summarize** — Inspect current memory and recent changes
- **minigraf_audit** — Preview violations with `dry_run=True`. Without `dry_run` or `as_of`, retracts violators, optionally limited to `entities`.
- **minigraf_ingest_git** — Preview settings, start Git ingestion in the background (default) or request a graceful stop
- **minigraf_ingest_status** — Poll a running git ingestion: this run's work (to_retire/retired), per-stream state and rate, and whether the graph is fully visible and lineage-confirmed; when idle, reports the last completed run's time and branch tip

During a correction sweep, `streams.sweep.rchar_bytes` counts bytes read by the
ingestion writer thread since sweep selection, including page-cache reads from
the graph and other files. `rchar_bytes_per_position` divides that total by
the number of completed positions. The total updates during a pause. The
average is null until the first position finishes, and both counters are null
when Linux thread I/O accounting is unavailable. `writer_stack` samples the
writer's server functions and line numbers, innermost first. An empty list
means the sample caught it outside server code. The stack is null once the
sweep ends, and the byte counters retain their final values.

## Query Examples

Passed as the `datalog` argument to `minigraf_query`.

```datalog
; Basic query
[:find ?x :where [?e :attr ?x]]

; Transaction time — state as of write N
[:find ?x :as-of 5 :where [?e :attr ?x]]

; Valid time — what was true in the world on a date
[:find ?x :valid-at "2026-01-15" :where [?e :attr ?x]]

; Aggregation
[:find (count ?e) :where [?e :description ?d]]

; Single-hop graph traversal — what does api-gateway call?
[:find ?desc :where [:dependency/api-gateway :calls ?svc] [?svc :description ?desc]]

; Two-hop join — what depends on key-store, directly or via one intermediate?
[:find ?desc
 :where [?mid :depends-on :dependency/key-store]
        [?svc :depends-on ?mid]
        [?svc :description ?desc]]

; Decision traceability — why did we choose asyncio?
[:find ?reason :where [:decision/asyncio :motivated-by ?c] [?c :description ?reason]]

; Typed entity query — list every stored component
[:find ?desc :where [?e :entity-type :type/dependency] [?e :description ?desc]]
```

Entities carry `:description`, not `:name` — `:name` is not a registered
attribute on any hand-written type, so `minigraf_audit` treats it as a schema
violation and retracts the entity. The canonical types are `:type/decision`,
`:type/dependency`, `:type/constraint` and `:type/preference`; there is no
`:type/component`. See `SKILL.md` for the full schema and the git-ingested
code-structure types.

## Skill Benchmarks

Twelve evals run in isolated sandboxes measure how the skill changes behavior versus a no-skill baseline. Each eval uses a fresh graph with pre-seeded state where relevant. Latest run: **iteration-9**, 2026-09-02, on `claude-sonnet-5` (pinned).

| Eval | What it tests | With Skill | Without Skill |
|------|--------------|-----------|---------------|
| 1 — Decision storage | Persists architectural decisions with correct naming + reasons | 5/5 | 0/5 |
| 2 — Memory retrieval | Queries memory and cites stored facts by name | 5/5 | 0/5 |
| 3 — Cross-session preference | Discovers and applies a constraint never stated in the current conversation | 3/4 | 0/4 |
| 4 — Conflict detection | Surfaces architectural conflicts before silently overriding decisions | 4/4 | 0/4 |
| 5 — Entity reference storage | Stores relationships as traversable graph edges, not dead-end strings | 5/5 | 0/5 |
| 6 — Transitive impact analysis | Traverses a multi-hop dependency chain to find all affected services | 5/5 | 3/5 |
| 7 — Decision traceability | Follows a `:motivated-by` edge to surface the constraint behind a decision | 5/5 | 0/5 |
| 8 — Git ingestion | Checks status before starting ingestion; moves on without polling | 6/6 | 0/6 |
| 9 — Ingest status | Reports idle/running/complete accurately; surfaces errors | 5/5 | 2/5 |
| 10 — Memory prepare-turn | Injects relevant context before the agent responds | 5/5 | 0/5 |
| 11 — Audit | Runs the schema audit and reports what it found | 4/5 | 1/5 |
| 12 — Already running | Does not re-trigger ingestion when already in progress | 3/5 | 2/5 |
| **Total** | | **55/59 (93%)** | **8/59 (14%)** |

The cross-session preference eval is the most discriminating for memory recall: the prompt says "make sure it fits with how we do things" with no hint that a relevant constraint exists. The skill queries memory and surfaces a stored no-mocks preference the baseline never sees.

The transitive impact eval is the most discriminating for graph traversal: given "key-store is being replaced — what breaks?" the skill executes a 3-hop Datalog join and returns the full impact chain, ranked by distance from the change.

Eval 10 is the sharpest illustration of why memory matters. Asked which framework the API layer uses, the skill answers **FastAPI** from a stored decision. The baseline reads `mcp_server.py`'s imports and answers **"the MCP Python SDK"** — confident, sourced from real code, and wrong.

Eval 8's baseline is worth noting separately: with no ingestion tool it sets about building the index by hand and was killed by the harness timeout twice, at 420 s and again at 900 s, without ever answering.

Two caveats on the baseline column, both recorded in full in [`evals/benchmark.md`](evals/benchmark.md). The sandbox runs in this repository, so a baseline agent can read `evals/evals.json` — prompts, seed data and expectations alike; 5 of 11 baseline runs did, and eval 6's 3/5 is the answer key rather than traversal. And evals 3, 11 and 12 no longer fully exercise what they were written for: evals 3 and 6 presuppose an application this repo does not contain, eval 11's seed no longer carries schema violations, and eval 12's SETUP cannot establish its own "already running" precondition.

See [`evals/benchmark.md`](evals/benchmark.md) for full results, per-eval breakdowns, and the four harness defects fixed before this iteration ran.

## Phases

- **Phase 1** — Python skill layer ✓
- **Phase 2** — Write policy, report_issue, install, skill benchmarks ✓
- **Phase 3** — MCP server, per-turn auto-memory hooks ✓
- **Phase 4** — Entity normalization, schema-aware extraction, minigraf_audit ✓
- **Phase 5** — Code structure ingestion from git history, minigraf_ingest_git ✓
- **Phase 5.5** — Ingestion hardening: rename tracking, vendored-path ignore, async startup, persisted on-disk retrieval index ✓ (see [ROADMAP.md](ROADMAP.md) for at-scale re-validation status)
- **Phase 6** — Observability and trust for automatic memory (visibility implemented)
