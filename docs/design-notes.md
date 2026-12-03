# Design Notes — full history

Verbatim record of the reasoning, measurements and corrected mistakes that used to live in
`CLAUDE.md` (moved 2026-10-09 when CLAUDE.md was compacted). CLAUDE.md keeps the standing
rules; this file keeps the *why*. Find a topic by grepping its issue number (e.g. `#326`).


Temporal Reasoning provides persistent bi-temporal graph memory for AI coding agents.

## Quick Start

```bash
# Install dependencies and sync skill (--harness is required: claude-code, opencode, or codex)
python install.py --harness claude-code
```

Everything else goes through the MCP tools — there is no wrapper module:

```
minigraf_transact(facts='[[:decision/cache :description "use Redis"]]',
                  reason="Caching strategy")
minigraf_query(datalog='[:find ?d :where [?e :description ?d]]')
```

`from minigraf import query, transact` has never worked. The installed
`minigraf` package exports `MiniGrafDb`, `MiniGrafError` and `minigraf_ffi`;
there is no `minigraf.py` in this repo and `git log --all --diff-filter=A`
shows there never was. To read a graph outside the server, open a
`MiniGrafDb` directly — subject to the single-handle invariant below.

## Key Files

- `mcp_server.py` - Persistent MCP server (the only runtime interface to the graph)
- `fact_index.py` - SQLite FTS5 fact index; retrieval, and the graph's only independent witness (#302)
- `frontier_registry.py` - Per-position claim registry for the two ingestion streams
- `SKILL.md` - Skill definition with all query syntax. Every example is an MCP
  tool call with named arguments, checked against `mcp_server._TOOLS` by
  `tests/test_skill_doc.py` (#322) — nothing executes those examples, so the
  dead `from minigraf import query, transact` form survived in them for months
- `skill.json` + `tools/*.json` - Portable manifest, generated from `mcp_server._TOOLS` and guarded by `tests/test_tool_schemas.py`
- `install.py` - Setup script (runs weekly updates)
- `docs/testing-conventions.md` - Real-backend-only test conventions for `tests/test_mcp_server.py`
- `hooks/claude-code.json` - Claude Code MCP + auto-memory hook config
- `evals/at_scale/` - at-scale ingestion + query-correctness benchmark tier (real repo history, observational, see its own `benchmark.md`). It also holds one-off read-only probes (e.g. `probe_dep_preload_exposure.py`, #245) and their recorded measurements under `results/`, which are analysis artifacts rather than part of the recurring benchmark run.

## Python Version Support

**Supported: 3.10 through 3.14, and `requires-python` is deliberately left
unbounded above.** `.github/workflows/pytest.yml` runs the full suite on every
one of those five interpreters and `pyproject.toml`'s classifiers list exactly
that set — so the three declarations agree by construction, and a new
interpreter is added by editing all three together.

An unbounded ceiling is the honest choice here rather than the lazy one. A cap
does not make an untested interpreter work; it only refuses to install on it.
Since nothing in this repo is version-fragile in a way anyone has been able to
demonstrate, refusing to install would cost real users a working install to buy
a guarantee CI already provides for every version that exists. **When a new
interpreter ships, add a matrix row and a classifier rather than a cap** — and
if it genuinely fails, cap it then, with the failure recorded.

**Measured before the matrix rows were added, not predicted.** Full suite,
this repo, #331: **3.14.7 — 1993 passed, 1 xfailed**; **3.13.14 — 1993 passed,
1 xfailed**. The `<3.13` cap the issue offered as a fallback was therefore never
needed. 3.10/3.11/3.12 were already green in CI. Dependency resolution was
checked separately on 3.13 before trusting the run: minigraf 2.0.0 ships a
`py3-none-manylinux` wheel and every `tree-sitter-*` grammar resolves, so no
dependency pins the ceiling either.

**One flake surfaced during that measurement and is NOT a version problem —
worth knowing before it is blamed on 3.13.**
`TestMcpToolWiring::test_call_tool_lock_retry_does_not_block_event_loop` failed
once in a full 3.13 run and passed in isolation, on the rerun, and on master
under the same interpreter, so it is pre-existing and unrelated to any change
here. Fixed in #334, and **the mechanism first recorded here was wrong.** The
test patched `mcp_server.time.sleep` — which IS the `time` module, so
process-wide — with an unconditional tripwire, and the blame went to worker
threads that sleep by design (`_open_index_writer_safe`, `fact_index.py`'s
SQLite retry). Measured, that cannot fail this test: an exception raised on a
worker thread surfaces only as a `PytestUnhandledThreadExceptionWarning`, and
no worker-thread sleep was observed in its window. The real trigger was the
test's own cleanup. `_hold_lock_subprocess` reaps the holder with
`Popen.wait(timeout=5)`, which CPython implements on POSIX as a `time.sleep`
polling loop **on the test thread**, and under load the child has released the
lock but not yet exited (51 of 60 iterations under 2x CPU load; the real test
failed 8 of 10). Comparing `threading.get_ident()`, the fix #334 proposed,
would not have helped — the event loop and that cleanup share the main thread.
`_forbid_blocking_sleep_on_event_loop` (tests) fires only when
`asyncio.get_running_loop()` succeeds on the calling thread, which is #99's
guarantee stated exactly.

**The same investigation found the test had been vacuous since minigraf
2.0.0.** `MiniGrafDb.open` now retries its own lock for ~375 ms, so the 0.1 s
hold cleared inside the first `try_acquire` and the test passed with a blocking
`time.sleep` put back into `db_lease_async`. The hold is now 1.0 s and the test
asserts at least one refused `try_acquire`, so every run re-proves that the
backoff actually ran.

**The six "Python 3.14 failures" that prompted this policy were not Python 3.14
failures, and the misdiagnosis is the part worth remembering (#331).**
`.claude/settings.local.json` exports `MINIGRAF_NO_AUTO_INGEST=1` into every
Claude Code session in this repo, and every `pytest` run started inside one
inherits it. `main()` gates its whole auto-ingest and backfill startup block on
that variable (`mcp_server.py`, `if not os.environ.get("MINIGRAF_NO_AUTO_INGEST")`),
so with it set `_ingest_progress["status"]` stays `idle` and `_ingest_task` /
`_backfill_task` stay `None` — which is precisely what
`TestMainAutoIngestLockCheck` and `TestMainStartupBackfill` assert against. CI
carries no such variable and was green throughout.

The failure was environmental, as the issue said, but the environment was the
SESSION, not the interpreter. Every reproduction ran from inside a Claude Code
session carrying the same `settings.local.json`, which is exactly what kept the
variable invisible and left 3.14 holding the blame. Two details are worth
keeping because both misled: only ONE of the six actually raised the
`TimeoutError` the issue reported — the other five failed on ordinary
assertions — so "all six share one mechanism" was true while the named mechanism
was wrong; and the cost landed on PR #328, where nine tasks and ~15 review
rounds each had to be told a six-failure baseline and trusted not to wave a
seventh through.

**`tests/conftest.py` now scrubs every `MINIGRAF_*` variable before each test,
and scrubbing beats pinning.** A test that wants a value sets it with
`monkeypatch.setenv`, which runs in the test body and therefore still wins over
the autouse fixture. The tests that need `MINIGRAF_NO_AUTO_INGEST` PRESENT
always set it explicitly; it was the tests needing it ABSENT that depended on an
unstated precondition, which is the asymmetry the fixture removes.

`MINIGRAF_EXTRACTION_STRATEGY` was ambient in the same session and is the more
expensive instance of the same class: `handle_memory_finalize_turn` defaults to
`heuristic`, so a test exercising it without setting the variable would have
taken the **LLM path and a real network call** under a session exporting
`llm`. The scrub closes that too.

**What the scrub CANNOT reach: module-level reads, which happen at import,
before any fixture runs.** `_OWNER_HINT_TTL`, `_MAX_MATCH_POOL_SIZE` and
`_MAX_FACT_VALUE_LENGTH` (`mcp_server.py`) all bake an ambient value into a
module constant at import time, and no autouse fixture can undo that. A session
exporting one of those still perturbs the suite silently. This is stated rather
than fixed — no test depends on those defaults today, so there is nothing to
guard yet, but a new test that does must set the constant, not the variable.

**The regression test runs pytest in a SUBPROCESS with the variable genuinely
set in `os.environ`**, against a copy of `tests/conftest.py`, because the
in-process form is vacuous: on CI, where no `MINIGRAF_*` variable is ambient, a
test asserting "no such variable is visible" passes whether or not the fixture
exists. Ablation-proven — deleting the fixture reddens it.

**`install.py` mirrors the floor and had drifted below it.**
`check_python_version` accepted 3.9 while `requires-python` said `>=3.10`, so on
3.9 the installer printed a tick for the version check and then handed the run
to a `pip install -e .` that refused the very interpreter it had just approved.
`pyproject.toml` stays canonical; raise the floor there first and mirror it
here. It carries no ceiling for the same reason the spec does not.

`.github/workflows/pylint.yml` no longer carries a version matrix. It installs
**ruff**, a standalone binary that parses with its own front end and never
imports the code under the host interpreter, and its one step ends in
`|| echo "Lint warnings (non-blocking)"`. The old 3.8/3.9/3.10 matrix therefore
ran the identical check three times, could not fail, and said nothing about
Python compatibility — while two of its three rows named interpreters
`requires-python` already excludes.

## Graph Storage

Default: `memory.graph` in the current working directory.

Override: `MINIGRAF_GRAPH_PATH=/custom/path python ...`

Memory retrieval index: `<graph_path>.fts.sqlite3` alongside the graph file.

Override: `MINIGRAF_INDEX_PATH=/custom/path`

Ingestion checkpoint budget: `MINIGRAF_INGEST_CHECKPOINT_DUTY` (default `0.05`).

`db.checkpoint()` is full WAL-to-graph compaction, so it costs O(graph size)
regardless of how much was written since the last one. Ingestion holds it to
this fraction of wall clock instead of running it once per commit. Writes are
durable via `<graph_path>.wal` without it; a larger WAL only slows the next
process that opens the graph. See #241.

Per-commit cost trace: `MINIGRAF_INGEST_TRACE_PATH` (unset by default).

When set, ingestion appends one JSON object per applied commit — timings, work
counters, and per-commit checkpoint deltas — for #260's cost attribution. Unset
means no trace and no file. Commits skipped for extraction failure emit no
record, and neither do commits whose write fails, so a trace is not a commit
census; `stderr_capture.py` counts those.
Read with `evals/at_scale/probe_per_commit_cost.py`.

The fact index is bi-temporal: it includes historical (retracted/superseded) facts
alongside current ones, labeled with their validity window.

**The index is also the graph's only independent witness (#302).** It is written
from the same triples in the same transaction boundary but by a different
storage engine, so `evals/at_scale/fact_audit.py` can ask what the graph has
stopped producing. That gap is real: garbling one fact page cost ~11% of a
measured graph with **zero bytes on stderr and zero `error_signals`**, so
`stderr_capture.py` — the tier's other detector — reported it clean. The
at-scale gate now fails on any divergence, with NO tolerance, because a clean
audit diverges by exactly zero — verified on the 822-commit at-scale graph, at
a cost of 0.8s. Two normalizations buy that exactness and both are
load-bearing: index entities are mapped forward into UUID space the way
minigraf derives them (`uuid5(NAMESPACE_OID, ":the/ident")`), and graph values
are rendered back into the datalog text the index stored (`_index_text`:
minigraf returns `1`, the index holds `'1'`).

**The audit also found that boolean-valued facts were never indexed, and #303
fixed it.** `_FACTS_TRIPLE_PATTERN` accepted a quoted string, keyword, number
or `#uuid`/`#inst` literal as a value but not a bare `true`/`false`, so
`[:function/f :static true]` reached the graph and never the index — 83 facts
on the at-scale graph, all `:static`, invisible to memory retrieval as well as
to the audit. The pattern now has a `true|false` alternative, and the audit's
`unindexed_boolean_facts` key is **deleted, not zeroed**: a key that always
reports 0 reads like a covered case while covering nothing, and while the
exclusion stood a `:static` fact the graph had genuinely LOST was
indistinguishable from one the index could never hold.

Two things the fix depends on. The index stores the **EDN spelling**, lowercase
`true`/`false` — the datalog text it was transacted from, the same rule every
other value type follows — and `fact_audit._index_text` renders minigraf's
Python `True` back into it. That test is on the Python **type**, never the
text, so a fact whose value is genuinely the string `"True"` keeps its
capitalization on both sides and stays auditable. No graph format bump: stored
facts stay readable, the index simply gains rows going forward. Existing graphs
are not repaired — index rows are written at transact time — so a graph that
needs `:static` searchable gets rebuilt, per the standing decision below.

**`nil` is not a storable value, and #306 is the decision that settled it.**
The one remaining bare EDN literal outside the pattern was `nil`, and #303 left
it there deliberately rather than closing it speculatively. It was NOT then
fixed the way `true`/`false` was. Indexing it would store a row whose value is
the text `'nil'` — "no value" occupying a slot in a lexical retrieval index and
answering a search for "nil" — and it would have to teach
`fact_audit._index_text` a `None` case in the same commit, because minigraf
returns `None` and `str(None)` is `'None'`, not `'nil'`. A pattern-only fix
trades one divergence for another.

So `handle_minigraf_transact` REFUSES a nil-valued triple, before the graph is
touched (`_has_nil_valued_triple`, mcp_server.py). `_FACTS_TRIPLE_PATTERN` and
`_index_text` are unchanged. The at-scale audit gate stays honest as a result: a
nil fact found in a graph is now a genuine write-path defect, not the index
being blamed for what it cannot hold. Rejection is all-or-nothing for the
block — a partial write the caller cannot detect from `ok:True` is worse than
a refusal.

Two things the guard depends on. It blanks quoted strings before scanning, and
that is load-bearing, not tidiness: a note written ABOUT this defect carries the
offending triple as prose, so a raw scan would refuse a legitimate write.
`_FACTS_TRIPLE_PATTERN` shares that blind spot but pays only a spurious index
row for it; here the cost is a rejected write. And the trailing `\]` is what
makes the unanchored `nil` safe, exactly as for `true`/`false` —
`[:d/x :note nilpotent]` does not match. Both are ablation-proven, not merely
asserted.

The guard is on the public handler only; the internal `_transact` (ingestion)
is unguarded, and deliberately so — ingestion emits no `nil`, and if it ever
did, a red gate is then the correct signal rather than a misattribution.
Existing graphs are not repaired either way.

**Public writes can carry their real valid time (#375).** `minigraf_transact`
and `minigraf_retract` take an optional `valid_at`, and read a `; valid-at:`
line in `facts` the same way (minigraf otherwise accepts that line as an EDN
comment and silently ignores it). `_resolve_write_valid_at` is STRICT where
`_parse_valid_at_hint` (#182, auto-memory) is lenient: an unparseable, future
or conflicting value is refused, never defaulted to now, because a public
caller asked for a date and would otherwise get a different one behind
`ok:True`. The `:ident` `_ensure_memory_idents` writes shares the facts'
valid time.

**`minigraf_retract` CLOSES by default, and only `mode="correct"` retracts
(#380).** minigraf's `retract` means "this assertion was wrong" — a
transaction-time withdrawal that cancels the triple across ALL valid time —
while agents call `minigraf_retract` when something STOPPED being true. Before
#380 the tool passed straight through, so superseding a decision erased it
from `:valid-at` history and left it reachable only by `:as-of`. Now the
default ends the live window at now (or `valid_at`), and `mode="correct"` keeps
minigraf's meaning for facts recorded in error and refuses a valid time. The
close refuses a fact that is not live — the old pass-through returned `ok:True`
for a retract that matched nothing. Upstream `retract` keeps its meaning.

**minigraf#435 was reframed, and it no longer asks for a `close` command.**
Its model (v3.0.0): each `[e a v]` has exactly ONE current valid-time window at
a given transaction time — the latest assertion wins, and earlier windows stay
reachable only through `:as-of`. Closing is then a plain `transact` with
`:valid-to`. On minigraf 2.x every window newer than the last retraction stays
live, which is what the restore step below relies on. **When the minigraf cap
moves to 3.x, both close paths (`_retract_closing_at`, `_ingest_close`) are
redone as one `transact` with `:valid-to` and the restore step is deleted** —
under v3 a triple true over two separate periods is no longer two live
windows, by design. Until then both paths write the closing window LAST, so
the data already reads correctly under v3's latest-assertion rule.

A retract with a valid time closes the window rather than removing the fact
(`_retract_closing_at`, `_ingest_close`'s idiom), and it rests on a measured
minigraf behaviour worth knowing everywhere: **`retract` removes EVERY asserted
window of an `[e a v]`, not only the live one.** An earlier lifecycle's bounded
window reads empty at its own `:valid-at` afterwards. So the close reads every
window back first and re-transacts the non-live ones verbatim, graph-only (the
index already holds them). `_ingest_close` does the same since #383, and
before it the loss was MEASURED: an entity closed a second time lost its first
life from `:valid-at` view in both forward-only and 1:1 ingestion — every fact
whose value repeats across lives (`:ident`, `:entity-type`, `:path`,
`:contains`, ...) kept only the latest window, and only `:introduced-by`
survived. All 10 multi-life entities of `TestRebirthInsideReverseRegion`'s
fixture lost it, and its parity tests stayed green because 1:1 and
forward-only were wrong identically; `test_every_life_survives_a_later_close`
now checks each graph against the fixture's own life plan instead. This repo's
1053-commit graph had 0, because no entity there had been closed twice. No gate
saw it. The ingestion restore skips open windows (the life being closed) and a
window identical to the one being written (a #313 re-walk). Existing graphs
are not repaired — the lost windows survive only under `:as-of` — so an
affected graph is rebuilt. The plain retract path (`mode="correct"`) still
cancels every window, which is its meaning.
minigraf also stores an empty or inverted window without complaint, so the
handler refuses `valid_at <= valid-from` itself. Ingestion USED TO write
inverted windows, and NOT from date skew, as this paragraph first said: when
two branches touched one file concurrently, the topo-order walk diffed against
its running `state.file_entities` rather than the commit's own parent, so a
sibling-branch commit "removed" what the other branch added, and the entity
was reborn at the merge. #384 removed the cause by walking the first-parent
chain (see "The timeline is the first-parent chain" below); every such
spurious cycle had been one more life for #383 to wipe.

**The same scan also answers a graph-only question: #287's two-value
`:introduced-by`.** `fact_audit`'s full `[:find ?e ?a ?v]` scan is already in
memory, so `evals/at_scale/introduced_by_audit.py` reads #235's corruption off
it for one pass over a dict — no second query, no second scan, no second lease.
It is reported under its own key, `introduced_by_duplicates`, and deliberately
NOT folded into `divergence`, because it is not a two-witness finding: both
values are faithfully in the index too, so the two witnesses agree perfectly
about a graph that is wrong. **A run can read `divergence | 0` and still be
condemned**, which is exactly why the report carries a separate row. The check
is also narrowed to `:introduced-by` specifically — `:contains`, `:modified-in`
and `:depends-on` are legitimately multi-valued, so a detector keyed on "this
entity has two values for some attribute" would report every module in every
healthy graph. It reports entities, not surplus facts, and the sample names
each one by its own `:ident` fact, already in the same scan.

**The at-scale gate fails on any nonzero count, with NO tolerance, and that
was measured before it was wired.** The 831-commit at-scale graph carries 3150
`:introduced-by` facts across 3150 entities, **every one of them holding
exactly one** — so a clean graph is zero, not "small", and the count needed no
threshold. The positive control matters as much as the zero: a check that
scanned no `:introduced-by` facts at all would also report 0, so the
distribution was read before the gate was believed. Cost is unchanged at 0.84s
for the whole audit, because this rides the scan rather than paying for one.
An absent `introduced_by_duplicates` key (a metrics file from a harness that
had the fact audit but not this check) stays clean — it cannot be
retro-audited, so it is not retro-failed.

**The OPPOSITE defect needed its own detector, and #316 is it.** An entity
holding ZERO `:introduced-by` is what an interrupted run leaves behind (#313),
and every gate the harness had read it clean — `introduced_by_duplicates` skips
anything with fewer than two values; `divergence` compares two witnesses that
are missing exactly the same fact, because neither was ever written;
`stderr_capture` had nothing to read; and `probe_provisional_residue`'s
`M <= N` reads clean MORE comfortably when the defect is present, because a
torn entity raises N without ever raising M. So
`entities_without_introduced_by` (introduced_by_audit.py) rides the same scan
and reports under its own key, gated as clause 7 with no tolerance. Measured
before wiring: **0 orphans of 3277 live code entities** on the 845-commit
at-scale graph, whole audit 0.93s against 0.84s before.

Two things it depends on. `CODE_ENTITY_TYPES` is the five types
`_build_code_triples` writes an `:introduced-by` for —
module/function/class/variable/field — and **`:type/external-dependency` is
excluded deliberately**: unresolved-import stubs are opened with exactly
`:entity-type`/`:ident`/`:description` and the lineage machinery can never give
them one later (`_reverse_apply`'s `candidate_idents` comes from
`_build_code_triples`, which never yields a stub), so all **72 of 72** on the
at-scale graph legitimately hold none — including the type would have made the
gate permanently red on its first run. And liveness is `:ident` PLUS the
`:entity-type` FACT, never the ident prefix, because those same stubs carry a
`:module/...` ident while being `:type/external-dependency`.

The result carries its own denominator, `code_entities_scanned`, and that is
not decoration: a check that matched no code entities would also report 0, so
shipping the denominator makes every future run re-prove the positive control
instead of it being a fact about the day the gate was wired. The report row
renders `0 of 3277`, never a bare `0`; a run whose denominator is itself 0
renders as "proved nothing about it" and does NOT fail the gate — a graph
holding no code is not a defect. An absent key stays clean, same precedent.

The one false positive it cannot rule out: `module`/`function`/`class`/
`variable`/`field` are registered in `MINIGRAF_SCHEMA` with `:introduced-by`
optional, so `handle_minigraf_transact` accepts a caller-written
`[:module/foo :entity-type :type/module]` and produces a legitimately
lineage-free `:type/module`. It takes that explicit type triple: the handler
adds no `:entity-type` of its own, so a bare `[:module/foo :description "x"]`
is not a `:type/module` at all and cannot trip the check (measured, #353). The at-scale
gate runs on a fresh ingestion-only graph so it cannot fire there; on a mixed
graph the row is informational. The graph carries no discriminator between an
ingested and a memory-written code entity.

**What no fact-level check can see is a whole COMMIT going missing, and #317
is the census that does.** Graph and index are consistent about the absence,
so `divergence` reads 0 again; the two `:introduced-by` checks are
well-formedness checks on entities that EXIST, and a commit that produced no
entities produces nothing for either; `stderr_capture` has nothing to read;
and `_exit_code`'s `graph_facts == 0` clause only fires when the graph reads
back COMPLETELY empty — one commit in 847 is not zero facts. So
`evals/at_scale/commit_census.py` compares THREE numbers, not one delta, and
is wired beside the audit rather than inside it (it needs a repo handle
`fact_audit` deliberately does not take): `git rev-list --first-parent --count <branch>`
(since #384; plain `--count` before it),
`walk_claimed_from_progress(_ingest_progress)`, and `_count_commit_entities`. **`walk_vs_graph`
catches a commit walked and then lost; `repo_vs_walk` catches one NEVER
WALKED** — the case no in-process counter can see, because the counter and the
walk share the bug. Gated as clause 8.

The clean difference **is** zero, which was the open question: **847 = 847 =
847** on the 847-commit at-scale graph (`results/317-commit-census.json`), so
the gate is zero-tolerance. Predicted from the code, then confirmed — shipping
it as zero without measuring would have repeated the `:type/external-dependency`
trap. **#384 split the census in two**: `repo_commits` is the first-parent
count (positions), and side commits -- metadata-only entities written at their
merge -- get `side_repo_vs_graph`, gated on a completed run, with ident
collisions counted over EVERY commit. Before #384, the five hazards the issue
required measuring all resolved clean: merges
count on both sides (`build_linearization` and `rev-list` are the same set, and
both apply functions write the `:type/commit` triple FIRST, before any file is
looked at, so path-ignore changes nothing either); an extraction-skipped commit
raises the walk count without raising the graph's, and is already failed by the
`skipped_commits` clause. **`repo_commits` ships as the census's own
denominator** — three counts that are all zero also agree, so an empty repo
reports `proved_nothing` and is NOT failed. **An incomplete run is not failed
for walking fewer**: `repo_vs_walk` is gated only when `final_status` is
`complete`, while `walk_vs_graph` is gated always.

Two things it depends on. The ref is **the resolved branch, never `HEAD`** —
`_run_ingestion`'s own `repo_total` was hardcoded to `HEAD` while ingestion
takes a `branch` argument, live in the very run that measured this (the harness
resolves `master` while the checkout sits on a feature branch); fixed at source.
The at-scale nightly carried two more instances of the same shape until #330 —
`--branch HEAD` on the ingestion step (truthy, so it DEFEATS
`branch or _default_git_branch(...)` rather than adding to it) and
`git rev-parse --abbrev-ref HEAD` on the resume-census step. Both now resolve
through `_default_git_branch`; `run_ingestion_benchmark.main()` refuses a literal
`HEAD`, and `tests/test_at_scale_nightly_workflow.py` keeps the workflow clean.
The refusal is on the CLI argument only: `_default_git_branch` legitimately
RETURNS `"HEAD"` as its last-resort fallback, and that path stays reachable.
And **`_count_commit_entities` now uses `count-distinct`, not `count`**:
`(count ?e)` counts matching ROWS, so one duplicated commit entity would CANCEL
one genuinely lost commit and the census would read clean on a graph that lost
history. That duplicate is NOT reachable from ingestion (the commit triples are
transacted at `commit_ts_iso`, so a #313 re-walk rewrites the identical triple
at the identical valid-from and it collapses); it is reachable from the public
handler, which transacts a caller-written `:entity-type :type/commit` at
wall-clock valid-from (it adds no `:entity-type` of its own — measured in #353).
`_STATUS_QUERY` keeps `count` deliberately — it is a latency instrument whose
query is frozen for cross-run comparability, and its number is never read as a
count. An absent `commit_census` key stays clean, same precedent as the rest.

**Re-running ingestion repairs none of it, and that is mechanical, not policy.**
A finished run parks `:ingestion/correction-sweep-through` at frontier-high's
own `:hi-hash`, so the next run's `_correction_sweep_select_position` computes
`pos = through + 1 > ceiling_pos` and returns None on its FIRST call —
`_correction_sweep_apply`, which owns the repair, then runs zero times (measured
during #235: watermark at position 13 of 13, one select call, zero apply calls).
Later commits raise the ceiling but never lower the resume point, so a position
already passed is not revisited either. The sweep heals only what it reaches
while a run is still climbing. `_entity_introduced_by_query`'s docstring and its
stderr warning both used to claim the repair unconditionally, which is false for
every reader holding a finished graph — the one state in which anyone consults
it — and #287 corrected both. An affected graph gets **rebuilt into a fresh
graph path**, like every other condemned graph here.

**A commit's write is a SEQUENCE of transacts, not an atomic unit, and #313 is
what that costs on resume.** `_reverse_apply` writes the commit entity and the
structural facts first, the provisional `:introduced-by` several calls later,
and `_frontier_persist_claim` last of all. A process killed inside that window
leaves an entity TORN: live `:ident`, no `:introduced-by`, no lineage marker —
and because the claim never persisted, the resumed run re-walks that very
position and meets its own wreckage.

Reading live-but-unintroduced as *authoritative* was the defect. The
already-authoritative branch only ever considers `:modified-in`, so the entity
kept no lineage at all; `_correction_sweep_apply` could not repair it either,
because its case 3 reads zero `:introduced-by` values as ambiguous and fail-safe
skips. The run then reported `status: complete` with **zero bytes on stderr**.
Neither at-scale detector saw it: `fact_audit`'s two witnesses agree perfectly
(the index is missing exactly what the graph is missing, so `divergence` reads
0), `stderr_capture` has nothing to read, and `introduced_by_audit` looks for
entities with TWO values where this one has none. `_reverse_apply` now treats a
live entity holding no `:introduced-by` as newly discovered — it is re-applying
the commit whose interrupted write created it, so the guess it writes is the one
an uninterrupted run would have.

**Measure this class over many interrupts, never one.** Rate was 3 of 14
interrupted resumes on an 80-commit linear repo (SIGKILL at ~43 of 80), 0 of 5
uninterrupted — the first five interrupted trials of the original report passed
and briefly read as "resume is clean". The two regression tests are
deterministic instead: they produce the tear through the REAL write path, by
killing the lineage batch mid-`_reverse_apply`, so nothing depends on hitting a
timing window.

A harness that SIGKILLs ingestion must kill the **process group**, not the PID.
`_run_ingestion`'s spawn-context `ProcessPoolExecutor` leaves ~9 orphaned
`spawn_main` interpreters per kill (~66 MB RSS each), reparented to init and
blocked forever on a queue whose write end they hold open themselves. They do
not exit on their own; 34 trials of that exhausts 15 GB.

**A guess and its lineage marker go down in ONE transact (#390).**
`_entity_introduced_by_set_provisional_batch` used to write the
`:introduced-by` batch and then the markers, so a kill between them left an
unmarked guess — which every reader takes for authoritative. On the parity
fixture the consequence was worse than a guess that never moves: Stage B's
rename pass declined to reconcile it and minted a SECOND introduction, leaving
duplicate live structural facts. The retract of a moved guess stays a separate
call (minigraf has no mixed write) and is safe: only an already-marked guess
is ever moved, so that window leaves #313's torn shape, which the resume
repairs. `TestProvisionalGuessAndMarkerAreOneWrite` aims its kill at "the write
carrying the marker", so it runs unchanged against either shape.

Found by killing a real 1:1 ingest at EVERY graph write and comparing the
resumed graph to a forward-only one. That sweep also found three
non-atomic sequences #390 does not fix, all pre-existing:
the forward markers' retract-then-transact (#391, fixed -- below);
`_ingest_close` retracting `:ident` first
(#392, fixed -- below); and a Stage B kill
whose re-walk duplicates `:depends-on` rows (#393).

**No watermark AND no frontier-low means a FRESH preload, not an unbounded one
(#391).** A kill inside p0 before its first marker write, or between the
retract and the transact of a later forward position's marker rewrite,
leaves facts in the graph and neither marker. The forward walk then restarts
at C0, and `_load_ingestion_preload_state` used to read the absent watermark
as "fresh graph" and run the UNBOUNDED pre-#222 query -- every entity already
written read as known, so the replay took no introduction, lost
`[module :contains fn]` and wrote `:modified-in` at each entity's own
introducing commit. It now returns what an empty graph would (position -1:
no known entity, the ls-files seed kept, no deps/pins/stubs). The replay's
forward writes land at identical valid-from and collapse; reverse-stream
entities reconcile per ident through `_lineage_is_provisional`, as when both
streams start on an empty graph. A watermark that EXISTS but does not resolve
(a rewritten history) is a different None and keeps the unbounded read, so
the old chain's live entities can still be closed. The kill sweep went 18/125
-> 8/125 (1:1) and 23/141 -> 15/141 (1:3); every kill point it fixed was a
#391 point, none regressed, and what remains is #392's and #393's.
`TestAbsentWatermarkReplaysFromAFreshPreload` kills at p0's marker write and
at p1's transact half, with a positive control that the kill left facts and
no marker; both are red without the fix.

**A close retracts in ONE call (#392).** `_ingest_close` retracted one
triple per call, `:ident` first, so a kill after that first retract left
`:entity-type`, `:file`, `:contains`, `:introduced-by` and the rest live and
unbounded on an entity with no live `:ident` -- forever, because the preload
only rediscovers an entity whose `:entity-type`, `:ident`, `:path`/`:file`,
`:description` and `:introduced-by` are ALL live, so the resume never
re-closed it. Retracting `:ident` LAST, the issue's first proposal, would not
have fixed it for the same reason: any earlier retract already takes the
entity out of the preload's join. One call leaves the close's triples all
live (re-closed on resume) or none. The residual is history, not liveness: a
kill between the retract and the closing transact loses the closing window
and any restored earlier lives, and no ordering of separate calls avoids it,
since the retract cancels every window asserted before it. Batching is safe
under minigraf#287 only across distinct `(entity, attribute)` pairs, which
every close site produces today; a close sharing a pair falls back to one
retract per triple (ablation-proven). The kill sweep went 8/125 -> 0/102 (1:1)
and 15/141 -> 7/118 (1:3); the 7 left are all #393's `:depends-on`, none new.
`TestIngestCloseLeavesNoPartiallyLiveEntity` kills a close at every one of its
writes, and end to end inside a `legacy.py` close; both are red without the
fix. The public close (`_retract_closing_at`) still retracts per triple.

**Stage B resumed mid-region re-anchors the walk state (#393).** Stage B's
lifecycle pass mutates the same `_ForwardWalkState` the forward walk does,
at every position it sweeps, but a resumed run preloaded that state at
`:ingestion/watermark` -- below the reverse region -- while the sweep resumed
at `:ingestion/correction-sweep-through + 1`. Every position swept in between
was missing from the state. The issue saw only its mildest symptom (a
later commit touching a file whose imports changed there re-diffed against
the stale edge set and wrote the same `:depends-on` again at its own date,
#156's duplicate), and blamed a SIGKILL inside the sweep's non-atomic unit.
Neither was the mechanism: a plain graceful shutdown between two fully swept
commits reproduces it, and on `TestRebirthInsideReverseRegion`'s fixture
every stop point at 1:1 (5/5, and 5/8 at 1:3) left wrong `:introduced-by` on
reborn entities or LOST a `:depends-on` -- stale `file_entities` /
`entity_valid_from` made the resumed pass miss closes and rebirths. Stage B
now calls `_forward_walk_state_reanchor` once, when its first plan selects a
start above `region_lo`, which re-reads the state at the last swept commit
through the same `_preload_walk_state_at` the run-start preload uses (that this
equals the state an uninterrupted sweep carries is MEASURED by the parity
oracle below, not proven). An uninterrupted run never takes it. The kill sweep
went 0/102 (1:1) and 7/118 -> 0/118 (1:3); `TestStageBResumeReanchorsWalkState`
stops after every swept commit of both fixtures, and a no-op reanchor reddens
each test on its own defect. No format bump: existing graphs are not
repaired.

**R3's zero ident collisions is MEASURED, never proven — and #267 is what keeps
measuring it.** `_canonical_ident`'s rule (keep `_`, drop the hyphen-run
collapse) was chosen over R4's hash suffix in full knowledge that a contrived
path/name pair can still collide: `a/b.py` and `a-b.py` both reach
`:module/a-b-py`. Three guards, answering DIFFERENT questions — never treat one
as covering the others:

  * `TestIdentCollisionRegression263` (in the suite) — the 9 measured pairs still
    separate. A FIXED corpus: catches a regression in the rule, discovers nothing.
  * `evals/at_scale/probe_ident_collision_new_history.py` (#267) — censuses FULL
    history against the LIVE `_code_ident`. The only one that can discover a new
    collision. Runs in the at-scale nightly with `--fail-on-collision`; ~97s over
    835 commits, measured clean (3692 inputs, 3692 idents, 0 offenders).
  * `evals/at_scale/probe_ident_collision_census.py` — **FROZEN at the pre-#263
    rule** and NOT a guard on the shipped rule. It reproduces the audit that chose
    R3, whose predictions were pre-registered against the old baseline. Never
    re-point it at production, and never merge the two: each file's tests assert
    its own baseline in both directions precisely so they cannot drift together.

There is deliberately **no `--since` bound** on the new-history census. A collision
is a property of a PAIR, and the pair to fear is a new entity against an OLD one, so
a bounded collection sees only new-vs-new and reports clean while missing the case it
exists for. A red census step in the nightly is **not** a harness failure — it means
history produced two entities sharing one ident, and #263's rule choice is reopened.

**The timeline is the first-parent chain (#384, user decision 2026-10-01).**
"Live at t" means "in the branch tip's tree at t". `build_linearization` and
`_git_commits` both list `--first-parent`, and every position diffs against its
first parent -- a merge tree-to-tree (`_git_diff_tree_raw`), so its rows are the
side branch's whole net effect, conflict resolution included. That replaced
#185's `--cc` path and #191's missed-removal supplement, which only ever
approximated this diff. Spec:
`docs/superpowers/specs/2026-10-01-first-parent-timeline-design.md`.

The topo-order walk it replaced diffed a file against whatever the
INTERLEAVED sequence last saw for it, and that was wrong two ways. A sibling
commit "removed" what the other branch had added (closed, reborn at the merge,
inverted when the sibling was dated earlier). Worse, and not in the issue: a
branch forked before a mainline delete or move, editing the old path, was
linearized AFTER the delete and RESURRECTED the old path's entities, which
nothing ever closed -- the merge's absence of the path matched its first
parent, so `--cc` and #191 both read it as old news. That one is wrong AT HEAD,
not just in history. Measured with
`evals/at_scale/probe_sibling_branch_closes.py` (git + real extractor, no
graph; positive control = the issue's 2 inverted entities here, exactly):
spurious closes / inverted / stale-live-at-HEAD were 2/2/0 here, 82/3/0 nedb,
82/41/0 minigraf and 955/132/**1020** on pallets/flask; all 0 after
(`results/384-sibling-branch-exposure.json`). Per-commit diffs against the
commit's own parent, the issue's first option, would have fixed the closes
and NOT the resurrection -- the side edit genuinely modifies a file that
exists on its branch.

Merged code is attributed to the MERGE (`:introduced-by`/`:modified-in`),
consistent with its valid-from. Side commits are still `:type/commit`
entities: `_write_side_commits` writes each one (`git log <P2..> ^<P1>`) at its
merge position, with the seven commit triples, its `:parent` edges and
`[side :merged-in merge]`, at its own date, from BOTH apply paths and before the
claim persists -- so it rides the position's completion witness and a #313
re-walk collapses onto identical triples. In `_forward_apply` it sits OUTSIDE
the `:parent` loop's best-effort `try`: a lost side commit would be counted by
nothing, so a failure fails the position. `:merged-in` is registered under the
`commit` schema type, for the audit. Three readers had to learn the
difference, each ablation-proven in `TestFirstParentTimeline`:
`_count_commit_entities` counts MAINLINE commits only (`not-join` on
`:merged-in` -- a plain `not` with an unbound `?m` is rejected, INT-018) because
it seeds `prior_ingested` and #317's `walk_vs_graph`; `total` is
`rev-list --first-parent --count`; and `_orphaned_commit_count` compares against
the ref's FULL `rev-list`, or every side commit reads as an orphan.

Side effects worth knowing. Positions roughly halve (1060 -> 431 here, 5557 ->
2276 on flask), while each merge position carries its branch's aggregated
diff. A foxtrot merge (feature branch as first parent) makes the mainline
zig-zag -- git's own `--first-parent` convention, accepted. And a rewritten
chain can no longer hide an insertion inside resolving frontier bounds (see the
#326 `:pos-count` section). `GRAPH_FORMAT_VERSION` went 1 -> 2; old graphs are
rebuilt, never migrated. #383 (a second close wiped the first life) lost
most of its exposure here, since spurious lives were its main source, and was
then fixed separately with a restore step in `_ingest_close`.

**Graph format version — there is no migration, by design.** `GRAPH_FORMAT_VERSION`
(mcp_server.py) is stamped as `:ingestion/format-version` and ingestion refuses to
run against any other version, including an absent stamp (which means the graph
predates it). Bump it whenever a change makes stored facts unreadable by current
code — today that means the ident rule in `_canonical_ident` (#263), since
ingestion recomputes idents from `(type, path, name)` on every run rather than
reading them back, so an old-rule graph read by new-rule code silently FORKS every
entity instead of erroring.

Do not propose a migration for this. The standing decision is that any graph built
before #222 closes gets **rebuilt into a fresh graph path**, never migrated or
re-ingested in place: several #222-arc fixes (#235, #251/#253, #238/#245, phase 2d)
write facts that do not self-heal on a later ingest, so those graphs are condemned
independently of any one bug. Re-running ingestion over an existing file repairs
nothing. See `docs/superpowers/specs/2026-08-14-ident-rule-r3-and-format-version-design.md`.

**Ingestion refuses a graph whose EAVT and AEVT disagree, and it checks that
FIRST (#336, partial).** project-minigraf/minigraf#370: a kill mid-save can
leave EAVT missing most entities' entries while AEVT keeps them — the graph
opens clean, scans and counts are right, and every entity-bound lookup returns
`[]`. `_graph_index_cross_check` (mcp_server.py) is the first read in
`_load_ingestion_preload_state`'s lease: it lists live entities through AEVT
(`[?e :entity-type ?t]`) and re-reads each selected one through EAVT
(`[#uuid "…" :entity-type ?t]`) — minigraf's `selective_fact_fetch` routes an
entity-literal pattern to `get_facts_by_entity` and an attribute-only one to
`get_facts_by_attribute`, so the two queries compare the two indexes exactly
for PRESENCE. On minigraf 2.0.0 they did NOT agree on which of several
same-transaction values each index returned: two `:entity-type` values written
in ONE transact share `(entity, attribute, tx_count, asserted)`, and 2.0.0's
`selective_fact_fetch` deduped on that value-blind tuple keeping whichever each
index's unstable sort put first — so a HEALTHY entity could read
`{:type/decision}` through AEVT and `{:type/constraint}` through EAVT (3 of 6
graphs built through `handle_minigraf_transact`, measured). **minigraf 2.0.2
(#380) dropped that dedup, and the floor is now 2.0.2 (#239):** both indexes
return every value (40 of 40 graphs, measured), and
`tests/test_index_cross_check.py` pins it. The check still refuses ONLY when
exactly one side is empty; both non-empty but different — unreachable on real
graphs now, and tested by injecting 2.0.0's answer at `_db_execute` — is
counted and summarized in one stderr line, never refused, and deliberately has
no `stderr_capture` pattern. It is kept because a minigraf regression would
make it reachable again, and wrongly refusing costs the user a healthy graph. It probes every control entity and up to 512
random others, and raises `GraphIndexDamageError` on an empty-vs-non-empty
disagreement that survives one re-read.

**It must precede `_graph_format_version_verify`, not merely the first
write.** That check and `_graph_has_ingestion_state` are entity-bound reads
too. Measured on a copy of this repo's 179 MB graph with EAVT damaged: stamp,
watermark and both frontiers read `None`, `has_state` read False, the format
check PASSED as "genuinely new" — while AEVT still counted 863 commits. With
partial damage (stamp lost, watermark kept) the format check instead raises
`GraphFormatVersionError`, blaming an ident-rule problem the graph does not
have.

**The fixed control idents are probed whether or not AEVT lists them, and that
is not redundancy.** Damaging AEVT the same way left the population query
returning 0 rows while EAVT still answered for the stamp — so a check that
sampled only what AEVT listed would pass an AEVT-damaged graph as "nothing to
probe". `index_cross_check.population == 0` is reported, never read as
verified (#316's denominator idiom).

The tests build real damage, not a fake: `tests/test_index_cross_check.py`'s
`_keep_rightmost_leaf` points one index's root page in the v7 header at that
tree's rightmost leaf and re-CRCs the header. minigraf trusts it because
`index_checksum` covers pages 1..page_count, never the header page. The helper
asserts every layout fact it uses, so a minigraf format change fails it loudly.

Cost: 0.10 s for the population scan at 6,148 entities, 0.56 ms per EAVT probe
(~0.4 s total); the scan is linear in entities (~25 s extrapolated at 1.6M,
not measured), and its memory at 1.6M entities — the population is held as a
dict of sets — is unmeasured too. Residuals, stated rather than fixed: an
entity AEVT lost is never sampled unless it is a fixed control ident; only
`:entity-type` is compared, so partial loss inside one entity's EAVT range
passes — and because refusal needs one side EMPTY, so does an entity holding
`:entity-type` values from different transactions that loses some but not all
of them, in either index; light damage
can escape a 512 sample ((1 − f)^512, 0.6% at f = 1%); and readers outside
ingestion — `minigraf_query`, the memory hooks, `minigraf_ingest_status`'s own
`:ingestion/last-run-at` read — are unguarded. A residual this list used to
carry — two same-transaction types, one or both later retracted, reading empty
through one index and refused although healthy — was the same 2.0.0 dedup and
is gone on 2.0.2 (0 of 16 graphs; the same construction refused 6 of 8 on
2.0.0). The rest of #336 (per-file
batched marker probe → #239; watermark singletons → minigraf#323) is open.

**Single-handle invariant.** At most one live `MiniGrafDb` handle may exist per
process. Two handles on one file each cache their own `page_count` and corrupt
each other — the flaky `Page N out of bounds (total pages: M)` (#251, #253,
project-minigraf/minigraf#304). minigraf has enforced this since 1.2.2: a second
open raises `Database is already open in this process` instead of silently
succeeding. That makes the bug visible, not absent.

**The floor is `minigraf>=2.0.2,<3.0.0`** as of #239 (2.0.0 from #284 item 6
until then). It was raised on a same-batch A/B
(`evals/at_scale/probe_minigraf_upgrade_cost.py`,
`results/239-minigraf-2.0.2-ab.json`): full-history ingestion of this repo,
interleaved 2.0.0/2.0.2/2.0.0/2.0.2 under twin venvs differing only in
minigraf, wrote identical graphs (fact_audit divergence 0 in all four), both
2.0.2 runs beat both 2.0.0 runs on wall clock, and point-query time fell ~45%.
**2.0.2 graph FILES are ~70% larger for identical facts** (597 MB vs 352 MB
full history; 8.2 MB vs 5.0 MB at 151 commits) and stable across further
checkpoints — not a correctness issue, not gated, cause unverified. Handle-drop
cost was too noisy across the two 2.0.2 runs (59% spread) to call. The upper bound is
deliberate: with no cap, CI silently resolved 2.0.0 the day it shipped and ran
red for days before anyone connected the two (#286). A major bump must be a
decision, not a resolver outcome. `install.py` mirrors this spec and is
version-aware — pyproject.toml is canonical, and the two have drifted before.

**What ships in the wheel is a hand-maintained list, and it has been wrong.**
`[tool.setuptools] py-modules` (pyproject.toml) names the top-level modules
setuptools packages; the repo is a flat layout with no package directory, so
nothing is discovered automatically. `frontier_registry.py` landed 2026-07-24
and was imported from `mcp_server.py` without being added — the whole suite
stayed green (the repo root is on `sys.path` in every checkout and every CI
run) and a built wheel died at `import mcp_server` with `ModuleNotFoundError`.
It surfaced only when #82 ran `uvx temporal-reasoning` for real.
`tests/test_packaging.py` now walks the shipped modules' imports transitively
and fails if the list does not cover them.

**PyPI metadata is stamped at RELEASE time, so a dependency cap that is not
released does not exist.** 0.6.0 (2026-07-22) is on PyPI with uncapped
`mcp>=1.27.0` and `minigraf>=1.2.1`; the `mcp<2.0.0` cap landed 2026-08-03 in
`4f630c9`. So every `uvx temporal-reasoning` between those dates resolved mcp
2.x and crashed at `@server.list_tools()` — the exact failure the cap exists to
prevent — while `pyproject.toml` on master read as correct. `install.py` writes
a `.mcp.json` pointing at the PyPI package, so this broke the full install as
much as the MCP-only one. After changing a dependency bound, cut a release or
the bound protects only developers.

**`serverInfo.version` is a two-source ladder, and `0.0.0` counts as absent
(#312).** `Server(name)` with no `version` makes the SDK report *its own*
package version, so the published 0.7.0 told every client it was `1.29.1` — a
number that moved with a user's `mcp` resolution and never with a release
here. `_package_version()` (mcp_server.py) reads
`importlib.metadata.version("temporal-reasoning")` first, then
`.claude-plugin/plugin.json`, then gives up with `unknown`. Both sources are
load-bearing and neither covers the other: plugin.json is NOT in the wheel
(`py-modules` ships four `.py` files and nothing else), so an installed
package has only metadata; and a dev install writes a real
`temporal_reasoning-0.0.0.dist-info` carrying the placeholder that only
`release.yml` stamps, so handling `PackageNotFoundError` alone would report
`0.0.0` on every developer machine and in CI. That is why the placeholder is
treated as absent rather than trusted — and why a fix here is verified
against a built, stamped wheel, not just the checkout.

**project-minigraf/minigraf#287 is still OPEN and is worked around here, not
fixed.** Batching facts that share `(entity, attribute, valid_from)` into one
transact silently keeps only the last, because the EAVT pending index omits
value bytes. The PENDING-index half is version-invariant — measured
identically on 1.2.3, 2.0.0 and 2.0.2 — and it is what the workaround needs:
ingestion reads mid-run, between checkpoints. **On 2.0.2 the collapse ends at
the checkpoint** (#239, measured: five same-transaction `:contains` read 1
before checkpoint and 5 after, and after reopen; 2.0.0 reads 1 throughout), so
on 2.0.0 the facts were stored all along and hidden on every read by the
value-blind dedup #380 removed. A 2.0.0 graph holding such batched values will
show them again under 2.0.2. `:contains`, `:depends-on` and
`:parent` are therefore transacted ONE PER CALL at four sites; never "simplify"
those loops into a single batch. All four are now regression-guarded.

**Which triples go down that one-per-call path is decided by SUBSTRING match on
the whole rendered triple, and its safety rests on an unwritten invariant:
code-entity string-valued attributes never contain `:`.** Eight sites classify
with `":contains" in t` / `":introduced-by" not in t` and friends
(`_forward_apply`, `_reverse_apply`, `_re_date_structural_facts`,
`_ingest_close`, the correction sweep), matching anywhere in the string —
including inside a quoted VALUE. #232 filed that as silent corruption and was
closed 2026-09-01 as an **accepted residual**, on a measurement rather than an
argument: on the 831-commit at-scale graph, **0 of 7,235** code-entity
`:description`/`:file`/`:path` values contain even one colon, because those
attributes hold identifiers and paths and every classification literal starts
with `:`.

The 24 values that DO carry the literals are commit `:description`/`:subject`
(this repo's own subjects, e.g. "Retract `:introduced-by` at every entity close
site"), and they reach only the two `:contains` splits — where a misroute sends
the triple into the one-per-call loop instead of the batch, i.e. toward the
SAFE path. Nothing is dropped.

**So before adding any free-text attribute to a code entity — a docstring, a
comment, a commit-message-derived summary — reopen #232 and switch those sites
to an anchored attribute-slot match (`^\[\S+\s+:contains\s`) FIRST.** The
corrupting direction becomes reachable the moment such an attribute exists: a
structural triple wrongly filtered out of the re-dated set leaves an entity with
lineage but no type, name or file, silently. The same applies to ingesting a
repository with `:` in a tracked file path.

`mcp_server.py` enforces the single-handle invariant through `_DbLeaseManager`
(#255), which replaced the old `_db = None` "release the lock" idiom — that global is **deleted**, so
ignore any comment still describing it. The refcount is authoritative: the
handle opens at 0 -> 1 and drops at 1 -> 0, and every acquisition in between
reuses it. Before touching DB lifecycle, read the invariant comment above
`_db_native_lock`. Enforcing the invariant by reusing a handle held only by a
live weakref was tried and rejected — it resurrects dead graphs and segfaults
(#253).

**A lease is cheap in-process and exclusive out-of-process, and the difference
decides design questions.** At count > 0 `try_acquire` joins and returns the
same handle, so a concurrent `call_tool` never blocks. But `try_acquire` returns
None while another PROCESS holds minigraf's lock on the graph file, and BOTH
auto-memory hooks (`hooks/claude-code.json`) are `command` hooks in separate
processes — `finalize_hook.py` takes a lease to write each turn's facts. Their
acquire budget is bounded — **`_HOOK_LOCK_DEADLINE_SECONDS` (5 s)** since #366,
see below — and both hooks swallow failures (`except Exception: pass`). So
lengthening how long ingestion holds a lease does not block queries — it
**silently discards auto-memory writes** -- unless the hooks have somewhere
else to put them. Since #379 they do: ingestion DOES hold one lease for the
whole run, and the finalize hook spools while it does (see "Ingestion holds
the graph for its whole run" below). Do not lengthen any OTHER long-lived
holder's lease without the same escape hatch.

**Locking is in the kernel; there is no PID sidecar to read.** As of minigraf
2.0.0 the lock is `File::try_lock` on the `.graph` file itself (`flock` on Unix,
`LockFileEx` on Windows), released by the kernel on process exit however it
exits. The old `.graph.lock` PID sidecar is gone, so nothing on disk names the
holder, and `mcp_server`'s stale-lock self-heal is gone with it — measured, it
recovered nothing on either version (see `evals/at_scale/benchmark.md`).

Ingestion's #108 "decline instead of racing" pre-check therefore reads **our
own** advisory hint, `<graph_path>.owner`, written by `_graph_owner_hint_held`
and read by `_graph_owner_hint` — never minigraf's lock. Freshness is a
heartbeat-refreshed mtime (`_OWNER_HINT_TTL`, default 30s, override
`MINIGRAF_OWNER_HINT_TTL`), never PID liveness: no portable mechanism can both
name a holder and avoid contending, and `os.kill(pid, 0)` terminates the target
on Windows. Correctness still rests entirely on minigraf's kernel lock — a
wrong hint costs one race or one needless decline, never correctness. The hint
is published only around LONG-held ownership (ingestion), not every lease.

**Dropping the handle is not free: it runs a full O(graph size) checkpoint**
inside minigraf's `Drop for Inner`, outside `_CheckpointPolicy`'s duty gate and
invisible to the trace's `ckpt_d_seconds`. Pre-#280, ingestion dropped it
~1.02 times per commit, measured at 48% of write time and growing 3.47x
within a 220-commit run — that figure is now HISTORY, not the shipped
behaviour: see `evals/at_scale/benchmark.md`, "Per-Commit Cost Attribution".
**#280 amortises it with `_LeaseWindow`**, a lease held across a bounded run
of Stage A commits instead of one per commit (Stage B has done the
equivalent since #222 phase 5 item C; see below). Measured on a same-batch,
interleaved A/B against master
(`evals/at_scale/results/280-stage-a-window-ab.json`): at 600 commits, drops per commit fall from ~1.0 (master) to
0.12-0.125 (branch, 2 reps) and Stage A wall time falls to 0.748x of
master's (207.5s vs 277.3s, median of 2 reps); at full history (1024
commits) drops per commit are 0.114 and Stage A wall falls to 0.604x
(395.1s vs 653.9s). `fact_audit` divergence is 0 with `audit_error: None`
and `:type/commit` counts equal between arms at both slice sizes. The
plan's original ≤0.06-drops-per-commit target assumed the 25-commit count
bound (`_SWEEP_YIELD_COMMITS`) would govern; measured, this repo's Stage A
paces ~0.33s/commit, so the 2.0s clock bound (`_SWEEP_YIELD_SECONDS`) closes
every window after ~6-8 commits, well short of 25 — the clock bound is the
hook-lockout guarantee and is kept deliberately, so ~0.12 is the real
result, not a shortfall against ~0.04.

**Re-walking an already-ingested position is now skipped, and the witness is
the thing that decides whether that is safe (#326 — narrowed by #325 below;
see "Narrowed by #325" a few paragraphs down before treating this as the
current answer to replay cost).** The obvious predicate is
unsound: in `_reverse_apply` `[:commit/<hash> :entity-type :type/commit]` is the
FIRST element of `all_triples`, written before any file result is looked at,
while `_frontier_persist_claim` runs LAST. So the commit entity's presence is
the WEAKEST available witness of a completed write — and it is present on
exactly the torn positions #313 needs re-walked. A fast path keyed on it would
make that orphaned lineage permanent.

The witness is membership in a `:type/completed-region` fact set, archived by
`_frontier_load` from the high interval it is about to discard. A torn position's
claim never persisted, so it was never inside the interval that got archived: it
is in no region and is never skipped, by construction rather than by care. Only
a REPRESENTABLE interval is archived — the inverted case reaches the same branch
and describes no completed region at all.

**Narrowed by #325 below: retention, not this skip fast path, is what now
removes the replay cost of ordinary tip growth.** This section describes the
skip fast path #326 shipped — retiring an already-complete position without
parsing or writing it, keyed on membership in an archived `:type/completed-
region`. #325 replaces `_frontier_load`'s discard-on-tip-growth with
RETENTION (see the #325 section below): a persisted provisional interval
whose bounds and `:pos-count` still check out survives tip growth without
ever being discarded, so the "branch tip grew" case this fast path exists to
shortcut no longer produces an archived region for it to consume. After
#325, `_load_one_interval` archives a region only on the UNRESOLVABLE-bounds
path (a divergent ref whose hash no longer resolves), and
`_completed_regions_load` only ever loads a region whose bounds DO resolve —
mutually exclusive within one run, so nothing this run archives is ever
skipped by this same run's own load. The mechanism below stays correct for
that narrower case; it is not what makes an ordinary resume cheap anymore.

**The obvious statement of why that interval is a witness — "`_frontier_persist_
claim` is the LAST write of a position, so membership in a persisted interval
proves that position completed" — is FALSE as written, and an earlier draft of
this section said it.** `:lo-hash` is a closed RANGE bound, so membership was
only ever implied by a NEIGHBOUR's claim, not by the position's own. A write
that RAISES takes `_run_ingestion`'s per-commit `except`, which logs, retires
the position as failed, and CONTINUES THE DESCENT — the next lower position that
succeeds moves `:lo-hash` beneath the failed one and sweeps it into the interval.
#313's SIGKILL is safe only because the process STOPS there; the `except` path
does not. The interval was always this imprecise, master included; the archive
is what promotes it into a trusted witness, converting a case master healed by
re-walking into permanent silent loss.

So the interval is made PRECISE instead of the predicate being weakened. The
reverse stream descends monotonically, so the highest position a run failed to
complete is a floor `:lo-hash` may not cross for the rest of that run:
`_reverse_apply` takes `persist_claim`, and the end-of-walk
`_frontier_persist_span` flush clamps its lo bound to the same floor. Both
incompleteness paths raise it — a write that raised and an extraction that
raised — because they are the same defect. There is a third way a reverse
position retires incomplete that does NOT raise it: the shutdown `break` in
`_run_ingestion`'s pipeline loop, which leaves whatever is still in `pending`
unclaimed. That path is safe without raising the floor — nothing lower ever
claims after a shutdown, and `completed_all=False` gates the end-of-walk flush
off — so do not go looking for a third `_note_incomplete_rev` call to match it.
**This withholds BOOKKEEPING, never
WORK**: positions below the floor are still claimed, parsed and written in full,
they simply do not assert completion, so the next run re-walks them. Do not
"optimize" it into skipping the work. Cost is one run's re-walk below a
transient failure, which is what master effectively did anyway. A deterministic
failure at a fixed position therefore blocks reverse-frontier progress below it
for as long as it keeps failing — that is the accepted price of a precise
interval, and it is loud (`stderr_capture` reads the per-commit skip line;
`stderr_capture`'s `skipped_commits`, gated by `run_ingestion_benchmark._exit_code`,
fails on both the extraction case and the write-failure case — `_SKIPPED_COMMIT_RE`
matches both log lines).

**The floor also starves Stage B (the correction sweep), for the whole reverse
region below it, not just below the floor.**
`_correction_sweep_select_position` only selects once the PERSISTED gap reads
closed, and a floored run never advances frontier-high's `:lo-hash` down to
meet frontier-low — so the sweep runs zero times for that entire run, meaning
no lineage confirmation and none of `_forward_apply(..., lifecycle_only=True)`'s
D/R closes, renames, dependency churn or gitlink changes for the whole span.
It self-heals the next time a run completes cleanly; `_should_fold_lineage_watermark`
stays correct throughout, since it requires the sweep to have actually reached
the high bound.

`fwd` never skips, and one clause buys two properties. A forward claim inside a
provisional region is the authority upgrade that must still happen; and
`_forward_apply` mutates `_ForwardWalkState`'s cross-position preload dicts
in place, so a skipped forward position would desynchronize that state for every
later forward position, silently. `_reverse_apply` takes no state object and
reads what it needs from the graph, which is why reverse carries no equivalent
hazard.

The region type is deliberately absent from `MINIGRAF_SCHEMA`, like
`:type/ingest-interval` — `handle_minigraf_audit` iterates exactly the registered
types and would otherwise retract its attributes — and every write goes through
the internal `_transact`/`_retract`, since the public handler rejects an
unregistered type outright. Regions carry a string-valued `:ident` because
enumerating by `:entity-type` binds the entity in UUID space.

**A skipped position is still RETIRED, and that is not sloppiness.**
#317's `commit_census` reads `walk_claimed = prior_ingested + this_run.retired`
(`walk_claimed_from_progress`), so excluding skips would silently redefine the
number that gate compares against `git rev-list` and turn a clean skip-heavy
resume into a reported lost commit. The counter is `this_run.skipped`, never a
bare `skipped`: `status` already takes the value `"skipped"` (run declined,
another process owns the graph) and `stderr_capture` already reports
`skipped_commits` (extraction AND write failures — `_SKIPPED_COMMIT_RE`
matches both log lines).

**`walk_vs_graph` is NOT a backstop on the skip predicate, and an earlier draft
of this section said it was.** `prior_ingested` is the seed (the graph's commit
count at run start) and the retired count re-counts every position retired
this run, including positions already counted in that seed. So `walk_vs_graph`
is nonzero on ANY resume that touches already-ingested territory, skip or no
skip — measured 10 with the fast path against 9 without, on the same scenario.
It cannot discriminate a wrong skip from an ordinary resume.

State plainly what follows: **no existing gate catches a wrong skip.**
`fact_audit`'s `divergence` reads 0 because a skipped commit reaches neither
the graph nor the index, so the two witnesses agree about its absence; both
`:introduced-by` checks only examine entities that EXIST; `stderr_capture` has
nothing to read; and the at-scale `commit_census` runs on a fresh
ingestion-only graph where no archived region exists at all. The predicate's
soundness therefore rests entirely on the witness above and on its positive
control (the #313 torn-position test), plus the two stored denominators
described next — not on anything downstream noticing afterwards.

**A region is stored as two HASHES but consumed as a closed POSITION RANGE, and
that needs a denominator.** Every position between the bounds is
treated as proven-complete, which holds only if the linearization grew by
APPENDING above the region. `git log --topo-order --reverse` guarantees no such
thing: it places a new commit immediately after its branch point whenever the
old tip's line stalls behind it — "branch off an old commit, merge the mainline
in, fast-forward the mainline" is enough. That commit lands INSIDE the archived
bounds and is skipped, permanently and silently.

So the frontier interval carries `:pos-count`, the span it was CLAIMED under,
written at claim time in the same transact as the bound that moved, and
`_frontier_load` archives only an interval whose stored count still matches its
current span. The count MUST come from the interval, not be computed where the
region is archived: a count computed at archive time is computed from the very
span it would then be compared against, so it always agrees and discriminates
nothing. Archived regions carry the same denominator and
`_completed_regions_load` re-checks it, which covers an insertion that lands in
a LATER run. An interval or region carrying NO count is not trusted — "no
denominator" and "a denominator that still checks out" must not be the same
branch when the failure mode is silent permanent loss. Cost of a mismatch is one
full re-walk, i.e. exactly master's behaviour. This is #316's
`code_entities_scanned` idiom: every run re-proves its own positive control.

**The denominator is a CHECKSUM, not a proof of set identity, and the residual
is stated rather than papered over.** Equal count does not imply the same member
set: an old commit inside the range that is neither ancestor nor descendant of
`lo` could be reordered below `lo` by a later `git log --topo-order` while a new
commit lands inside, leaving the count unchanged and the region trusted. A real
repository realizing that was NOT constructed — git's tie-breaking constrains
which of the valid topological orders it actually emits, and the attempt did not
produce one — so this is an undemonstrated residual, not a measured loss. It is
recorded here because "the count makes the mapping SOUND" is the claim an
earlier draft made, and it overstates what a checksum can do. A per-position
marker (approach B in the design spec) is what would close it, at the cost of
one fact per commit on the write path this issue exists to make cheaper.

**#384 closed this residual, and the reasoning is structural, not measured.**
The linearization is now the first-parent chain, and a commit's first parent
never changes. So when both bounds resolve, the positions between them are
`hi`'s own first-parent ancestry down to `lo` -- the identical commit set the
interval was claimed over, whatever the tip has done since. An insertion
strictly inside two resolving bounds is unconstructible; the only way to put
a new commit below an old position is to rewrite the chain (a foxtrot
fast-forward or a force-push), which takes the old `hi` OUT of the chain and
sends the interval down the unresolvable-bounds discard path. `:pos-count`
stays, and still discards on a mismatch, but on a first-parent chain it can
no longer disagree when both bounds resolve. The "CHECKSUM, not a proof of set
identity" warnings below describe the topo-order walk and are kept as history.

**The end-of-walk flush's hi bound is the highest SKIPPED position, never the
highest reverse position claimed.** `_frontier_persist_span` moves `:hi-hash`
UP, which `_frontier_persist_claim` never does for the high interval. A reverse
position whose write FAILS takes the per-commit `except`, which retires the
position as failed, persists no claim, and leaves `completed_all` True — so a
flush bounded by the highest claim would raise the persisted top bound over it.
Once `:hi-hash` reaches the tip the interval is representable, so the next
`_frontier_load` RETAINS it instead of discarding it and nothing ever re-walks
those positions. The skipped span is the only thing the flush is entitled to
assert.

There is no `GRAPH_FORMAT_VERSION` bump — this only adds facts going forward.
Existing graphs are not repaired and need no migration: a region is only
knowable from an interval that exists at discard time, so there is nothing to
seed. They simply never skip until their first discard, and — as this was
true under #326's own discard-on-tip-growth mechanism, where a discarded
interval's bounds stayed resolvable in the very linearization that just
discarded it — archiving in `_frontier_load` at LOAD time meant the run that
discarded was the run that could skip via the archive. **This is no longer
true in general after #325 (below): retention removes the tip-growth case
that made it true, and the discard path that remains is either a count
mismatch (`_load_one_interval` discards without archiving at all — see the
retention paragraph below) or unresolvable bounds (archived, but by
definition NOT resolvable in this same run's linearization, so
`_completed_regions_load` cannot load it back until some later run's
history happens to regain those exact hashes — which ordinary history
rewrites never do in practice).** See the #325 section's "skip fast path is
now VESTIGIAL" paragraph for the corrected, general statement.

`handle_minigraf_ingest_status`'s report carries `this_run.skipped`; the old
bare/per-run pair (`positions_skipped`/`positions_skipped_this_run`) is gone —
there was never a separate lifetime figure behind the unqualified name, since
that counter reset at the start of every run rather than accumulating across
runs, and `this_run` says so by construction: it is this run's own work,
nothing more. The per-run figure is the one worth watching: #325's incident
read as healthy for 98 minutes because `walk_claimed` climbs on a replayed
position exactly as it does on a new one, and nothing distinguished the two. A
run whose `this_run.skipped` climbs alongside `this_run.retired` while the
graph's own commit count stays flat is re-walking territory it already holds,
not making progress.

**A provisional frontier is now a SET of intervals, not one scalar pair, and
#325 is what makes that safe under a growing branch tip.**
`:ingestion/frontier-high` is the LOWEST provisional interval — "the base" —
read and written at its own fixed ident exactly as before. Any additional
provisional interval a run opens above it (a fresh hole opened by new
commits on the tip, or a reload of one from a prior run) persists as its own
entity, ident-keyed via `_interval_ident(anchor_hash)` and carrying a
string-valued `:ident` fact — `_intervals_read_extra` enumerates by binding
`?ident`, since `[?e :entity-type :type/ingest-interval]` alone answers in
UUID space. The two FIXED idents — `:ingestion/frontier-high` and
`:ingestion/frontier-low` — carry NO `:ident` fact and are read by their
fixed name instead; that is exactly what makes the change migration-free,
since a pre-#325 graph's `:ingestion/frontier-high` fact set is untouched
and `_intervals_read_extra`'s query simply returns nothing extra for it. An
extra interval's ident is MINTED ONCE, at creation, from the anchor commit
hash it first claimed, and NEVER re-derived from its current bounds: a
provisional interval grows downward, so keying on `:lo-hash` would recreate
the entity on every claim, and keying on the current `:hi-hash` would rename
it on every merge — #326 already paid for the bounds-keyed version once
(two regions collided onto one entity, `:pos-count` went nondeterministic
through a last-write-wins join, and a retract destroyed the surviving
witness).

**The retain path's `:pos-count` check is mandatory, not defensive, and the
old path was safe only by accident.** `_load_one_interval` retains a
persisted interval iff both bounds resolve in the current linearization,
`lo <= hi`, and the stored `:pos-count` still equals `hi - lo + 1`. Master's
retain test was just `hi == last position` — no count check at all — and
that was safe only because a genuinely new commit forces a new tip: a commit
landing strictly INSIDE the old bounds makes `hi != last`, which pushed the
case onto the DISCARD path, where the count check already lived. #325
retains `hi < last` (that is the whole feature), which removes the
accident: an insertion strictly inside a retained interval is now reachable,
and without the count check it would be silent, permanent loss — the commit
reaches neither the graph nor the index, so `fact_audit`'s two witnesses
agree, both `:introduced-by` checks only examine entities that exist, and
stderr carries nothing. An interval carrying no `:pos-count` at all is not
retained either — "no denominator" and "a denominator that still checks
out" must not be the same branch when the failure mode is silent.

**`claim_low()` is contiguity-bound, not merely ascending, and that is a
corrected mistake in this branch's own earlier design, not an original
choice.** It serves ONLY the hole immediately adjacent to the authoritative
interval's own edge (`gap_lo == authoritative.hi_pos + 1`, or `gap_lo == 0`
with no authoritative interval yet) and returns `None` for every other
hole, including the lowest unclaimed one. The forward stream's real
contract is CONTIGUOUS FROM C0 — `:ingestion/watermark`,
`_preload_known_entities`'s `watermark_pos` bound, and
`:ingestion/lineage-confirmed-through` all read the authoritative
interval's reach as "the graph knows everything up to here." A `claim_low()`
that served the lowest unclaimed position in general — this branch's
original rule, "still strictly ascending" — would let the forward stream
jump over a retained provisional region it has never visited: a later
commit that merely re-touches an entity introduced inside that skipped
territory then reads as new to the forward walk's watermark-bounded preload
and mints a DUPLICATE `:introduced-by`. `TestMultiStreamParityWithForwardOnly`
(`tests/test_mcp_server.py`) caught exactly this end-to-end, ingesting the
same repo once at the shipping ratio and once forward-only and requiring
the two graphs to agree — master could never reach this bug because there
was only ever one gap. `claim_high()` needed no equivalent fix: the reverse
stream carries no contiguity contract, and serving the topmost hole before
falling through to the bulk gap is the entire point of #325.

**The reverse claim floor is now PER-INTERVAL (`rev_claim_floor`, keyed by
target ident), and a merge must carry the absorbed interval's floor to the
survivor.** #326 shipped a single run-global floor scalar, correct only
while the reverse stream made one contiguous descent. #325's allocator can
serve a tip gap and a disjoint bulk gap in the same run (`claim_high()` plus
a merge into a retained interval), so a write failure in the tip gap must
floor only the ident it belongs to — a run-global floor would sit above
every position in the disjoint bulk gap and withhold that gap's bookkeeping
entirely, for no reason, forcing a needless re-walk of work that actually
completed. The harder failure runs the other way: a merging claim's target
is always the SURVIVOR (`_coalesce`'s rule keeps the base, or else the lower
interval), and the survivor need not carry the absorbed interval's own floor
entry — floors are set at write-dispatch time, strictly after every claim in
the pipeline window has already happened, so the absorbed ident's floor
entry may not even exist yet when the merging claim is first allocated.
Checking only `claim_ident` at dispatch reads a floored merge as
unrestricted and persists a union spanning the very gap the failure sits
in, permanently sweeping a genuinely failed write into the graph's own
completion witness. The fix widens the dispatch-time check to
`max(rev_claim_floor[i] for i in [claim_ident, *absorbed_idents] if i in
rev_claim_floor)` — reproduced end-to-end by `TestPerIntervalReverseFloor::
test_merge_does_not_launder_a_floored_positions_failure_through_the_survivor`:
a minted tip interval floored by a failed write is later merged into a
retained base, and without the fix the base's persisted range silently
swallows the floored position. Ablation-proven, not merely asserted:
reverting the dispatch check to `claim_ident` alone reproduces the exact
regression the fix closes — `:ingestion/frontier-high` ends up persisted as
`[2,12]` with position 11 (the write that genuinely failed) inside that
range and no `:commit/...` entity for it (commit `c47e7c4`).

**The one genuine per-commit write-path cost this branch adds: a merging
claim now pays two extra reads.** `_frontier_persist_claim`'s
absorbed-interval loop (`mcp_server.py:7023` `_frontier_read_bounds`,
`:7032` `_frontier_read_pos_count`) reads both per absorbed ident before
discarding it, which master's single-interval version never did — there
was nothing to absorb. This is O(intervals) — bounded by how many idents
one claim's merge absorbs (0 in the common non-merging case, small in
practice, since a merge happens once per interval's lifetime when it first
touches a neighbour) — never O(commits), so it does not change the
per-commit cost SHAPE the rest of this section describes. It is stated here
rather than left to be found only in an ephemeral report, the way the
handle-drop checkpoint cost above is documented in comparable detail.

**The end-of-walk flush refuses a skipped-span persist on a DISJUNCTION,
`lo_pos > floor or len(sources) > 1`, and both halves are load-bearing — do
not describe either as covering the other.** `_frontier_persist_span`'s
union is advance-only and GAP-BLIND: it bridges from a flush target's
EXISTING on-disk `:hi-hash` to the flushed span's hi in one shot, proving
nothing about what lies in between. `lo_pos > floor` catches the shape
where the flushed span's own lo already sits above the floor, so the
ordinary clamp (`max(lo_pos, floor + 1)`) degenerates to a no-op and only
outright refusal still does anything. `len(sources) > 1` catches a SEPARATE
shape `lo_pos > floor` cannot see at all: a fold whose merged span
STRADDLES the floor (`lo_pos <= floor < hi_pos`). There the clamp fires and
looks fine in isolation — the clamped `lo_pos` still sits inside
`[lo_pos, hi_pos]` — but the union is against the fold TARGET's existing
hi, which a fold is exactly what can put far BELOW the floor, so the bridge
crosses the floored position regardless of what `lo_pos` was clamped to.
Only the STRADDLING shape is reproduced end-to-end, by
`tests/test_mcp_server.py::TestFoldedSkipSpanFlushDoesNotLaunderAFloor` —
and both of that class's two tests are FOLDS (`len(sources) == 2` in both),
so `len(sources) > 1` alone already refuses either one on its own. The
shape that would isolate `lo_pos > floor`'s own contribution — call it case
C: no fold (`len(sources) == 1`), span starts above the floor — is NOT
ruled out by needing a fold: within ONE ident, a same-run skip at a HIGHER
position followed by a write failure at a LOWER one produces exactly
`lo_pos > floor` with `sources == {that ident}` and no merge anywhere
(`skipped_span`/`skipped_span_sources` default to the singleton `{ident}`
until a merge unions another ident in, and `_note_incomplete_rev` floors
whichever ident the failing claim already belongs to — nothing here
requires two idents). **An earlier version of this section said case C
"is not constructible under today's allocator" and gave the fold
requirement as the reason — that reason is wrong, and so is the
conclusion it was used to support.** What actually keeps case C hard to
reach today is narrower and unrelated to folds: `_skip_claim` (the thing
that populates `skipped_span` at all) requires a loadable archived
`:type/completed-region` covering the position, and after #325 that only
exists for the narrow divergent-ref-regained case (see "#326's skip fast
path is now VESTIGIAL" above) — so constructing case C requires first
constructing that already-narrow prerequisite. No test isolates
`lo_pos > floor` from `len(sources) > 1`; that half is belt-and-braces
against exercising this narrow same-ident shape, not a demonstrated
requirement. **An earlier
version of this same comment in `mcp_server.py` claimed testing
`lo_pos > floor` alone "needs none of that side reasoning"
`len(sources) > 1` rested on — that claim was the bug it now describes**:
it swapped one case for the other instead of widening the refusal, and the
straddling scenario is the reachable counter-example. Refusing on either
condition costs nothing but a re-walk next run, the same accepted price
#326 established throughout.

**A base-less provisional side is reachable, and #325 repairs it ON DISK,
not just in memory.** If `frontier-high` is discarded on a count break (a
commit landed inside its own bounds) while an extra interval strictly above
it is unaffected and stays retained, nothing in the loaded set carries
`is_base` — `_load_one_interval` only ever passes `is_base=True` for
`:ingestion/frontier-high` itself, and `frontier_registry._extend`'s
`is_base = not any(iv.tag == tag for iv in self._intervals)` cannot
self-heal this once any same-tag interval already exists. Left alone,
`:ingestion/frontier-high` never comes back: `_correction_sweep_select_
position` returns `None` unconditionally on `high_bounds is None`, so Stage
B (the correction sweep) never runs again for the life of the graph,
`:ingestion/lineage-confirmed-through` never advances, and provisional
`:introduced-by` stays provisional forever — on a run that reports
`status: complete`. `_frontier_promote_base_if_missing` (`mcp_server.py`)
fixes this by picking the LOWEST retained extra (the one that would have
become the base under ordinary claiming, had frontier-high not been
discarded out from under it), retracting its facts at its own minted
ident, and re-writing them at the fixed `:ingestion/frontier-high` ident —
copying its stored `:pos-count` VERBATIM, never recomputed, since
recomputing would discard the claim-time origin the retain check itself
depends on. The write happens on disk, not only on the in-memory allocator,
because the write dispatch re-mints a claim's persist target from
`interval.is_base`/`.anchor_pos` every run, so an in-memory-only promotion
would still persist through the OLD minted ident next time.

**Stage B (the correction sweep) declines outright while the provisional
side is fragmented, and that is exactly what lets `:ingestion/correction-
sweep-through` keep its old meaning with no new semantics.**
`_correction_sweep_select_position` returns `None` whenever
`_intervals_read_extra(db)` is non-empty — a hole remains above
`frontier-high`, so Stream 2 could still descend past a position the sweep
would otherwise confirm, exactly the same "gap not yet closed" reasoning
the pre-#325 design already used for the single-interval case. Once
everything coalesces back into one provisional interval, the sweep's
existing gap-closed test is exact again and needs no change.

**#326's skip fast path is now VESTIGIAL for the case it was built for —
corrected in place above, restated here for the reader who lands on this
paragraph first.** After #325, `_load_one_interval` archives a
`:type/completed-region` only on the UNRESOLVABLE-bounds path (a divergent
ref whose hash no longer resolves in this linearization), and
`_completed_regions_load` only ever loads a region whose bounds DO
resolve — mutually exclusive within one run, so nothing this run archives
can be skipped by this same run's own load. **What #326 actually did,
measured rather than assumed: on MASTER, tip growth does NOT force a full
re-walk.** Master discards the off-tip interval on `_frontier_load`, but
archives it as a completed region whose hashes still resolve in the very
same run, and `_skip_claim` intercepts same-run, so master applies only the
newly appended positions. "#326 already removed #325's headline replay
cost" is therefore CORRECT for plain tip growth — what #325 changes is that
the interval is now RETAINED rather than discarded-and-immediately-
re-skipped, which matters for the count-check safety property above, not
for the ordinary-resume cost that #326 had already fixed.

**The `:pos-count` residual was unchanged by #325: it is a CHECKSUM, not a
proof of set identity — #384's first-parent chain is what later made
resolving bounds sound (see the #326 section).** Equal count does
not imply the same member set; the undemonstrated (not measured) residual
described in the #326 section above still applies verbatim to every
interval #325 retains, extras included.

**No `GRAPH_FORMAT_VERSION` bump, no migration.** #325 only adds facts
(extra interval entities) and changes a retain/discard boundary condition;
a pre-#325 graph has at most one provisional interval on disk
(`:ingestion/frontier-high`) and is read correctly by the new code with no
seeding step.

**The resume census probe (`evals/at_scale/probe_resume_census.py`, #325)
is the only at-scale check that can observe a wrongly-retained interval at
all.** It gates on `census_error is None and repo_vs_graph == 0`
(`resume_ok`), never `collect_commit_census`'s own `ok`
(`ident_collisions`, `walk_vs_graph` always, `repo_vs_walk` when complete).
Two earlier explanations of why were wrong; the mechanism is the one
already measured in the #326 section above (`walk_vs_graph` "is nonzero on
ANY resume that touches already-ingested territory, skip or no skip —
measured 10 with the fast path against 9 without"). That RE-TOUCHED set
includes the #326 same-run skip fast path, #313's torn-position repair
re-walk, and this branch's own below-`rev_claim_floor` re-walk — **all
three are CORRECT behaviour, not degraded resumes**, which is exactly what
makes a nonzero `walk_vs_graph` on any of them a FALSE positive rather than
a real one. `walk_claimed_from_progress` counts positions RETIRED this
run (skip, extraction failure, or reaching write dispatch — three
`run_progress.retired(...)` call sites in `_run_ingestion`: the `_skip_claim`
branch of its per-position claim loop, the per-commit extraction-failure
`except`, and the per-commit write-dispatch after the apply attempt), never
commits newly WRITTEN, added to `prior_ingested = _count_commit_entities(db)`
seeded at run start, so re-touching a position already inside that seed
double-counts it and drives `walk_claimed` — and `walk_vs_graph = walk_claimed -
graph_commit_entities` — positive on a perfectly healthy run.
`collect_commit_census` gates `walk_vs_graph` strictly BEFORE `repo_vs_walk`
(an `elif` chain, `commit_census.py`), so `walk_vs_graph` is the clause that
actually fails such a run. `repo_vs_walk`'s own clause
(`elif complete and deltas["repo_vs_walk"]:`) is a truthiness test that is
only reached once `walk_vs_graph` reads falsy (zero) — at which point
`walk_claimed == graph_commit_entities` forces `repo_vs_walk ==
repo_vs_graph`, zero on an intact graph, so the clause is falsy there too.
`repo_vs_graph` sidesteps both gates because it never routes through
`walk_claimed` at all. The nightly's own `commit_census` (#317) cannot
exercise this failure mode regardless, for a simpler reason than any of
that: it runs once on a fresh graph, which has no interval to retain in the
first place. `retention_engaged`
(`prior_ingested > 0 and retired_this_run < repo_commits`) is the probe's
positive control, RENDERED never gated: without it, a full regression back
to pre-#325 discard-on-tip-growth would re-walk everything on the "resume"
and still land on `repo_vs_graph == 0` (minigraf collapses a re-transacted
commit triple at an identical `commit_ts_iso` rather than duplicating it),
so `ok` alone cannot tell a correct skip apart from a wasteful total
re-walk that happens to land on the same total. It has ZERO MARGIN at the
boundary — a partial regression that re-walks all but one already-ingested
position still reads `True`, so it discriminates a TOTAL regression in the
retention predicate, not a partial one. The nightly step pins
`--branch`/`--truncate-by` to a fixed slice for cost, which is enough to
catch a regression in the retention predicate itself but can NEVER observe
a newly landed commit arriving INSIDE an already-retained interval's
bounds — the exact scenario the `:pos-count` checksum above exists to
catch — because the frozen slice never grows.

**A LOADED provisional set is now coalesced too, and #329 is why that is
not merely tidiness.** `frontier_registry._coalesce` runs only from
`_extend`, `_extend` only from a claim, and `FrontierAllocator.__init__`
stores what it is handed verbatim. So a load producing two contiguous or
overlapping provisional entities **with an already-empty gap** never merged:
no claim ever happens. `_intervals_read_extra` was then permanently
non-empty, and that condition makes both
`_correction_sweep_select_position` and `_should_fold_lineage_watermark`
return early — so Stage B never ran again,
`:ingestion/lineage-confirmed-through` never advanced, and provisional
`:introduced-by` stayed provisional for the life of the graph, on runs
reporting `status: complete` with a clean `divergence` and zero bytes on
stderr. **No detector saw it and it did not self-heal**, which is the
failure profile this arc exists to refuse: graph and index agree (nothing
is missing from either, the lineage is simply never upgraded), both
`:introduced-by` checks only examine entities that EXIST and are
well-formed, `stderr_capture` has nothing to read, and `commit_census`
compares commit counts that are correct.

The merge rule is now the module-level `frontier_registry.coalesce_
intervals`, called from BOTH `_coalesce` and `_frontier_load`'s
`_frontier_coalesce_loaded` — shared, not mirrored, so the load-time merge
cannot drift from the claim-time one. It runs AFTER
`_frontier_promote_base_if_missing`, and that order is load-bearing: the
survivor rule PRESERVES a base but never manufactures one, so merging first
would leave the union at a minted ident while `:ingestion/frontier-high`
stays absent — the very state that function exists to repair.

**The survivor's new `:pos-count` is the merged span, and that is a
CLAIM-TIME denominator, not #326's computed-where-it-is-read trap.** The
difference is which run does the comparing. Both components were validated
against THIS run's linearization moments earlier (`_load_one_interval`
retains only when the STORED claim-time count still equals the current
span), and their adjacency was established in that same linearization — so
the merged count is a fresh assertion about THIS run, compared in a LATER
run against a linearization that may differ. It discriminates. #326's
archive case was different: archiving and loading ran in the SAME run
against the SAME linearization, so the count always agreed. **Accepted
cost:** merging is coarser, so a later commit landing inside what used to be
the upper component now discards the whole union rather than that component
alone — a bigger re-walk, never a loss. The `:pos-count` residual was
unchanged by #329; #384's first-parent chain closed it (see the #326 section).

**The post-condition's two violations have deliberately different
consequences.** `_frontier_check_load_invariants` RAISES on an adjacent or
overlapping provisional pair — unreachable once the coalesce lands, so it
should never fire, and a raise reaches `_run_ingestion`'s run-level
`except` before any walk starts (`status: error`, traceback on fd 2, so
`stderr_capture`'s `error_signals` and `_exit_code` fail the at-scale
gate). It only WARNS when the base is not the lowest provisional interval:
coalescing does not enforce that — two DISJOINT intervals with a real gap
never merge, and `_intervals_read_extra` carries no positional predicate,
so a below-base extra would load. Nothing produces that state today and it
degrades conservatively, and raising on it would abort every future run on
such a graph forever with no repair path — permanent denial of service,
worse than the state being guarded. Cross-tag overlap is deliberately NOT
checked: it is unreachable (claims are served from `_unclaimed`, the
complement of the interval set), and cross-tag ADJACENCY is the normal
converged state, since the authoritative/provisional boundary is the
lineage frontier itself.

**No `GRAPH_FORMAT_VERSION` bump and no migration.** This changes no fact
shape — it retracts facts that already exist and widens bounds that already
exist, using the attributes `_frontier_persist_claim` already writes. This
is the one case in this arc that DOES self-heal an affected graph, because
the defective state is by definition present at load time and the fix runs
at load time.

**Ingestion status (#222 phase 4).** `processed` is gone. It was the graph's
commit count at run start plus every position retired, so it passed `total`
on any re-walk (28/20 measured) and read 20/20 on a run that had lost a
commit. `ingest_progress.RunProgress` now reports `this_run` (work, `retired
<= to_retire`), per-stream state and rate, `visibility` (what the frontier
can prove, which can dip between runs) and `lineage`. **Done is
`visibility.complete and lineage.complete`, never `status: complete`
alone.**

**A failed FORWARD write is no longer swallowed by frontier-low's range, and
#342 is #326's floor stated over the other stream.** `:ingestion/frontier-low`
is a closed RANGE bound, so a forward position whose write RAISED was swept
inside it by the next HIGHER position that succeeded — membership implied by a
NEIGHBOUR's claim, never by its own, which is #326 Finding A exactly. The
commit was then never re-walked: measured on a 20-commit linear repo with the
5th forward write injected to raise, the graph held 19 commits after the
failing run and **still 19 after a clean second run**, with frontier-low's
`:hi-hash` and `:ingestion/watermark` both sitting at position 9 while the
failure was at position 4.

`_forward_apply` takes `persist_claim` (mirroring `_reverse_apply`'s), and
`_run_ingestion` keeps `fwd_claim_ceiling`. A CEILING, not a floor: reverse
descends so a failure blocks every LOWER position from claiming, forward
ascends so it blocks every HIGHER one. As on the reverse side this withholds
BOOKKEEPING, never WORK — the positions above are still parsed and written in
full (19 commits, not 5), they simply do not assert completion — so do not
"optimize" it into skipping the work.

**All three forward watermarks move together or not at all.** `persist_claim`
gates the frontier-low claim, `:ingestion/watermark` AND
`:ingestion/lineage-confirmed-through` in one branch, because all three mean
"contiguous from C0"; a gate holding back only the frontier would leave the
other two asserting past the failure. Those three are also the only writes in
`_forward_apply` that assert anything about positions other than the one being
applied, and each has exactly ONE call site — all inside that branch.

**A run-scoped SCALAR, where the reverse floor needs a dict keyed by target
ident.** #325 made the reverse floor per-interval because one run's allocator
can serve a tip gap and a disjoint bulk gap together. The forward stream has no
such split: it claims exactly one interval (frontier-low, the authoritative
one) and `claim_low()` is CONTIGUITY-bound since #325 — one ident, one ascent,
one number. Widening `claim_low()` to serve a non-adjacent hole would require
making this per-ident with it. The check is evaluated at DISPATCH time, not
claim time, for the same reason the reverse one is: claims run ahead of writes
by `pipeline_depth`.

**Accepted cost, identical to #326's.** With frontier-low held below the
failure the persisted gap never reads closed, so Stage B declines `gap-open`
and `_should_fold_lineage_watermark` returns False — no lineage confirmation
for that whole span, self-healing on the next clean run. And a deterministic
forward failure at a fixed position blocks forward progress above it on every
run until it stops failing. There is no `GRAPH_FORMAT_VERSION` bump and no
migration: this only withholds writes.

The failing run itself still reports `complete: false`, and `skipped_commits`
stays loud. What has changed is that the failure now survives into the NEXT
run's view instead of that run counting the missing commit as verified.
Ablation-proven, with the dispatch argument forced to `True` (exactly what the
old code did, having no `persist_claim` at all): all three regression tests
redden, each on its own defect-naming assertion.

**Frontier-low is now held to the same three retention conditions as every
provisional interval (#222 phase 5, item A).** `_frontier_load` retains
`:ingestion/frontier-low` iff both bounds resolve in the current
linearization, `lo <= hi`, AND the stored `:pos-count` still equals
`hi - lo + 1`. Master retained it on bare resolving hash bounds alone — no
ordering guard and no denominator — while `_load_one_interval` had demanded
all three of the provisional side since #325. An interval carrying NO
`:pos-count` is not retained either, the same "no denominator and a
denominator that still checks out must not be the same branch" rule.

**It is a separate code path rather than a call to `_load_one_interval`, and
that is not duplication.** `_load_one_interval` also ARCHIVES a
`:type/completed-region` — on its UNRESOLVABLE-bounds discard path only (a
count mismatch discards without archiving; see its docstring) — and it stamps
that archive with the provisional tag, which it hardcodes. Routing
frontier-low through it would therefore record an AUTHORITATIVE forward span
as a PROVISIONAL completed region: a row `_completed_regions_load` never
loads, since its bounds are by construction unresolvable in that run's
linearization and regain resolvability only if those exact hashes reappear
(which no ordinary history rewrite produces) — and one `_skip_claim`, which
honours provisional regions only, would then misread under the wrong tag if
they ever did. The cost of
the discard is a full forward re-walk from C0: expensive, never lossy, which
is the same price every other "no denominator, no trust" branch in this arc
pays.

**The defect was MEASURED before the fix, and the measurement task was allowed
to stop the work.** Task 1 reproduced it: a commit grafted below the forward
frontier landed at position 1 of a 10-position linearization, strictly inside
frontier-low's retained `[0, 4]`, whose stored `:pos-count` read 4 against an
actual span of 5. Both bounds still resolved, so master retained the interval;
`FrontierAllocator._unclaimed()` is the COMPLEMENT of the interval set, so the
grafted position was handed to no stream and never walked — not skipped
loudly, never claimed. The graph held 9 of 10 commits and the missing set was
exactly `{grafted_hash}`, on a second run reporting no error and leaving
frontier-low's persisted bounds completely unchanged. Every detector read
clean, for the reasons this file already gives elsewhere: the commit reached
neither graph nor index, so `fact_audit`'s two witnesses agree about its
absence.

**The obvious graft recipe does NOT produce this, and an earlier draft of the
plan shipped one that did not work.** Branching off an old commit and then
`git checkout master && git merge --no-ff side` lands the grafted commit at
position 8 of 10 — the merge's FIRST parent is master's own tip, so
`git log --topo-order` exhausts the entire original mainline before the second
parent's exclusive ancestors become due. Backdating the grafted commit's
author and committer dates does not change it. The construction that works is
this file's own wording read literally: merge the mainline INTO the side
branch, so the grafted commit's descendant chain is the first parent, then
fast-forward master onto it. **The more dangerous half was that the test
asserted only `grafted in hashes`, which is VACUOUS under the broken recipe** —
a commit landing at the tip is walked by fixed and unfixed code alike, so the
test would have passed WITHOUT the fix. It now asserts containment
(`lo_pos < grafted_pos < hi_pos`) as a positive control, ordered strictly
before the defect-naming assertion, so a mis-placed graft fails as "this test
proves nothing" rather than passing green.

**After #384 that construction no longer inserts anything inside the
interval.** On the first-parent timeline it is a foxtrot fast-forward: the
new chain is root -> GRAFTED -> merge, the old mainline becomes side commits,
and frontier-low's old `hi` no longer resolves, so the interval is discarded
and the chain re-walked. The test (and its #326 twin,
`TestSkipFastPathInterleavedCommitIsNotSkipped`) now asserts THAT as its
positive control -- the old `hi` is gone from the chain -- before asserting
the grafted commit reached the graph.

**The same change closes a fact leak the plan did not name.** When a watermark
hash does not resolve in the linearization, `_frontier_seed_from_watermark`
writes bounds with no `:pos-count`; master skipped appending the interval but
left those facts LIVE, so the next `_frontier_persist_claim` read a non-None
`existing` and extended bounds the allocator no longer believed in. The `else`
branch now discards them. That claim shipped one commit ahead of its evidence
and was ablation-proven separately afterwards
(`TestFrontierLowRetractsUnresolvableBounds`): reverting to the two-condition
branch leaves `_frontier_read_bounds` returning `('h0', 'gone')` instead of
None. Unlike the provisional side, this discard archives no region, for the
`_skip_claim` reason above.

**`:ingestion/branch` is the discriminator the orphan check cannot work
without.** It records the ref this graph was last ingested against, written on
EVERY run — the branch can change between runs, so it is NOT a stamp-if-new
like `_graph_format_version_stamp_if_new`. It is value-diffed against the live
fact before writing, exactly as `_last_run_write` and `_ingest_tags` do:
minigraf is not idempotent at the graph level for re-transacting the same
`(entity, attribute, value)` at a fresh valid-from (#156), so an unconditional
re-transact accumulates one duplicate live fact per run. It is deliberately
NOT folded into `:ingestion/last-run-at`, which is written only under
`if completed_all:` — an interrupted run would then record no branch, and the
orphan check needs the discriminator MORE on an interrupted graph, not less.
`:branch` is registered in `MINIGRAF_SCHEMA` under the `ingestion` type for
the same reason `:version` is: `handle_minigraf_audit` iterates exactly the
registered types and retracts any attribute outside the allowed set, so an
unregistered `:branch` would be silently deleted by an audit run and every
orphan count afterwards made uninterpretable.

**NEVER add `:ingestion/branch` to `_graph_has_ingestion_state`'s
disjunction.** That function's three reads — `_watermark_query` and
`_frontier_read_bounds` on each of the two fixed frontiers — are exactly the
three things that mean a walk HAPPENED, and that is what makes an absent
format stamp mean "version 0" rather than "fresh". `:ingestion/branch` is
written before any walk, so a run that recorded a branch and then died would
afterwards read as "already ingested": it would suppress its own format stamp,
and then be refused by `_graph_format_version_verify` as a
state-present/stamp-absent pre-#263 graph. That condemns a graph holding no
ingested data at all. The write is placed after the stamp for the same
reason — defensively, not load-bearingly, since the fact is invisible to those
three reads either way.

**The branch must be READ before it is written, and 0 is the
false-but-plausible value the wrong order produces.** `_orphaned_commit_count`
compares the PREVIOUSLY-recorded branch against this run's ref; reading after
the write compares the run's ref against itself, which always matches and
silently defeats the guard. Ablation-proven: moving the read below the write
makes the guard report `0` instead of `None` when the branch changed with no
real orphans. The regression test isolates the hazard by construction — same
commits, two DIFFERENT branch names, no rewrite — and asserts `is None`, never
a falsy check, precisely because `0` is what the bug yields.

**Orphan detection lives BESIDE the commit census, not riding `fact_audit`'s
scan.** A commit rewritten out of history keeps its `:type/commit` entity and
every reference to it. The check holds a reference the graph did not
produce — the repo — and `fact_audit` deliberately takes no repo handle, while
`commit_census` already holds `repo_path`, the ref and a lease. It is also not
foldable into clause 8: an orphan drives `repo_vs_graph` NEGATIVE, which
matches none of the census's three delta diagnoses, so `ok` stays True.
`orphaned_commits` (`evals/at_scale/commit_census.py`) is gated as clause 9.

**`proved_nothing` is the positive control, and here it guards a false
positive with teeth.** The graph carries no per-commit branch, so a commit
entity absent from THIS ref's history is either a force-push orphan or a
commit from ANOTHER branch ingested into the same graph — indistinguishable
without `:ingestion/branch`. When the recorded branch is absent or does not
match the audited ref, the count is not gated, because failing on it would
condemn a legitimately ingested branch's entire history: the
`:type/external-dependency` trap of #316 exactly, and the same fix — ship the
denominator (`commit_entities_scanned`) and refuse to read a number whose
denominator was never established. A graph holding no commit entities reports
`proved_nothing` too, since a check that matched nothing also reports 0.
**The count and its denominator are COMPUTED and shipped in both cases, and
only `proved_nothing` differs — not gated is not unmeasured.**
`orphaned_commits` always returns the real `graph_hashes - repo_hashes`
difference in `entities`/`sample`; clause 9 gates it only when
`proved_nothing` is false, and no reader may take `entities` without
`proved_nothing` (the report row renders an uninterpretable count as "proved
nothing", never as findings or as clean). The first version of this check did
the opposite on the uninterpretable path — a hard-coded `"entities": 0` that
never computed the difference, a placeholder 0 beside a real denominator that
read as "verified clean" — while this very paragraph claimed the count
shipped; the review caught the prose, and the code was changed to match it.
Ablation-proven: restoring the placeholder reddens both
`TestOrphanedCommits` uninterpretable-path tests on their `entities == 1`
assertion. This is the harness channel only: the status channel,
`mcp_server._orphaned_commit_count`, returns `None` rather than a number on
the same uninterpretable path, which is honest there because status carries no
`proved_nothing` beside it. Measured clean
before the gate was wired, per the standing rule for a zero-tolerance gate:
`entities: 0`, `commit_entities_scanned: 957`, `proved_nothing: false` on the
957-commit at-scale run over this repo.

**Detection only — there is deliberately no repair.** The standing decision
throughout this arc holds: an affected graph is REBUILT into a fresh graph
path, never migrated and never repaired in place. #329 established separately
that shipping a detector does not violate a scope decision that excluded
repair. `handle_minigraf_ingest_status` reports the count as
`orphaned_commits`, computed ONCE per run where the linearization and a lease
are already in hand — never queried at poll time (phase 4's rule: status is
never derived from graph queries at poll time, which contends on
`_db_native_lock` and is staler than memory anyway) and never placed on
`RunProgress`, which is deliberately pure. It is reset at the top of
`_run_ingestion` (as `index_cross_check` is) and ALSO in
`handle_minigraf_ingest_git`'s declined-start branch, which `index_cross_check`
is not: without that, a run that failed or was declined before reaching the assignment
left the PREVIOUS run's value in the status response, misattributed to a run
that never happened.

**Ingestion holds the graph for its whole run, and hooks SPOOL instead of
waiting for it (#379).** Every window boundary used to release the lease, and
at refcount 1 -> 0 the handle drops -- on minigraf 2.x a full O(graph size)
checkpoint, outside `_CheckpointPolicy`. Measured on an ArangoDB ingest at
3.8 GB: ~7.5 s of drop per 2 s window, ~80% of the write path, ~26 GB/min of
disk writes for ~2 MB/min of growth, and ingestion rate falling as 1/graph
size. Worse, 2 s + 7.5 s already exceeded the hooks' 5 s deadline, so the
windows no longer protected the writes they existed for. The suppression
switch (`OpenOptions::wal_checkpoint_threshold = usize::MAX`) is not exposed
over FFI (minigraf#322), and minigraf 2.0.2 is tagged the final planned 2.x,
so it will not arrive under our `<3.0.0` cap.

`_run_ingestion` now takes a **run hold** -- one `db_lease_async(extended=True)`
from the start of the walk to after the final checkpoint -- so every lease
inside it (both stages' windows, per-commit leases, fold, tags, final
checkpoint) is a join whose exit drops nothing. `_SWEEP_YIELD_PAUSE_SECONDS`
is deleted; `_SWEEP_YIELD_COMMITS`/`_SECONDS` keep their names but now bound
how long a SPOOLED fact waits, not how long a hook is locked out.

The hook side (`hook_spool.py`, `_finalize_lease_or_spool`): a HOOK process
(`use_hook_lease_deadline`) spools when another process's fresh ownership
hint says `purpose: ingestion` -- without touching the graph -- or when the
lease deadline passes anyway (a hint-less holder, or a run that started after
the hint was read). Each record is one JSON file in `<graph>.spool/`, written
tmp-then-`os.replace` (atomic everywhere, no file locking), carrying the
extracted facts and the valid time they were extracted at. The drain
(`_drain_hook_spool`) applies records through `_apply_extracted_facts` --
the same closed-world validation as the direct path -- at every window
boundary of both stages and once more before the final checkpoint, on the
write executor with ingestion's batched `index_con`. A hook that DOES get the
lease drains stranded records first (one spooled after a run's final drain).

Four things it rests on:

  * **At-least-once, and that is safe.** A record is removed only after it is
    applied; a crash in between re-applies it at its own valid time, which
    minigraf collapses and the index's UNIQUE constraint ignores (tested: one
    row in each).
  * **The server process never spools and never drains.** In-process
    ingestion holds the fact index's write transaction on its own connection;
    a drain on any other connection would block on it (#347's shape).
  * **The spooled valid time is the extraction time**, so a fact drained a
    window later is stored when it was learned.
  * **`_query_canonical_entities` returns "" while spooling** -- the llm and
    agent strategies' prompt simply loses its canonical-ident section, as for
    an empty graph, rather than waiting out the deadline on a query.

**Measured on this repo, full history at `52bdeb3`**
(`results/379-run-hold-ab.json`, `probe_code_ab.py`, master vs branch
interleaved A B A B): **wall 289 s -> 254 s median (0.88x)**, both branch runs
faster than both master runs (spread 7% / 1%); handle drops 126 s -> 0.02 s;
parity identical in all four runs. **DB exec time DOUBLED (97 s -> 191 s), and
that is the cost moving, not a new one**: every drop's checkpoint reset
minigraf's WAL entry counter, so with no drops its 1000-entry auto-checkpoint
fires more often, inside `execute`. Attributed with `probe_lease_drop_cost.py`
(`results/379-checkpoint-attribution.json`, one sequential run per tree --
read its counts, not its wall): checkpoints of every kind went from 83
explicit (58 of them `before_drop`'s) + 58 drops + 9 auto = ~49 s to 22
explicit + 0 drops + 26 auto = ~20 s. On a ~0.3 GB graph that is the whole
win; the issue's 3.8 GB case was not measured. The PROJECTION, arithmetic
not measurement: drops are paced by the 2 s window clock while auto-checkpoints
are paced by WAL writes, so as commits slow with graph size the drops per commit
rise and auto-checkpoints per commit do not -- the saving should grow with
the graph. The remaining term is #376/#377's to shrink.

Status: `minigraf_ingest_status` reports `handle_drops` (`count`, `seconds`,
this run, pre-drop checkpoint included) and `hook_spool` (`records`, `facts`,
`quarantined`). `_DbLeaseManager.drops`/`drop_seconds` are the cumulative
counters behind it. `TestRunHold` asserts zero drops between Stage A start and
sweep end.

Residuals, stated not fixed: another process's `call_tool` (a second MCP
session's `minigraf_query`) is locked out for the whole run and fails after
~2.6 s -- it effectively was before (its gapped retries missed 0.1 s
pauses); `prepare_hook`'s rare backfill lease (index missing) cannot run
mid-ingestion; a spooled fact is invisible to retrieval until the next
boundary drains it; minigraf's own 1000-WAL-entry auto-checkpoint is still
O(graph size) and is now the dominant checkpoint term during a run (#376/#377
reduce its frequency). When the cap moves to 3.x and minigraf#322 lands, the
run hold could be replaced by opening with the threshold suppressed -- but
nothing about the spool depends on that.

**SUPERSEDED IN PART by #379 (the next paragraph and the window/yield
paragraphs after it, down to `probe_sweep_window_cost.py`, are kept as
history).** Ingestion no longer releases the graph at window boundaries, there
is no pause, and the hooks no longer land in a release -- they spool. What
still holds from those paragraphs: boundaries fall only between fully-swept
commits, every committing lease commits `index_con` before its exit, and the
count/clock disjunction (now bounding spool-drain latency).

**Stage B now yields its lease on a bounded window, and the whole-sweep hold
it replaced was silently discarding auto-memory writes (#222 phase 5, item
C).** Stage B held ONE lease across its entire sweep. A lease is cheap
in-process — at count > 0 `try_acquire` joins and returns the same handle, so
a concurrent `call_tool` never blocks — but EXCLUSIVE out-of-process, and both
auto-memory hooks are `command` hooks in separate processes whose acquire
budget is bounded and which swallow failures with `except Exception: pass`. So
the hold did not block queries; it silently discarded every auto-memory write
for the sweep's duration, which on a large repo is a large fraction of the
ingest. Yielding only lets a hook's write SUCCEED because
every window commits the fact index before releasing the lease; without that
the yield deadlocks the hook against ingestion instead (see "The fact index
must be COMMITTED" below).

**Stage A takes the same window since #280.** `_LeaseWindow` (`mcp_server.py`,
beside `_db_lease_async_committing_index`) holds its OWN lease across a
bounded run of Stage A commits; Stage A's existing per-commit
`async with _db_lease_async_committing_index(...)` then JOINS it at refcount
1 → 2 instead of opening a second handle, so its exit is 2 → 1 and drops
nothing. `window.maybe_yield()` is called at exactly one place — the dispatch
loop's HEAD, after the shutdown check and before the next commit's future is
awaited — and closes the window (a real release) when `count >= max_commits
or elapsed >= max_seconds`, then pauses `_SWEEP_YIELD_PAUSE_SECONDS` OUTSIDE
the lease. The shutdown flag is re-checked immediately after that call
(`mcp_server.py:15039`), because it can be set DURING the boundary itself —
inside `maybe_yield`'s drop or its pause — and without the re-check the loop
falls through to `window.ensure_open()` and applies one more commit before
the next head would have seen it. Because that boundary sits at the loop head and nowhere else,
**the window's lease is held across the NEXT commit's extraction wait
(`await fut`)** — a window stays open through however long that one
extraction takes — and since `maybe_yield` checks the clock only there, a
long extraction stall or an individually slow commit can stretch hook
lockout past `_SWEEP_YIELD_SECONDS`, the same shape as Stage B's own
per-swept-commit boundary check above. `try: ... finally: await
window.close()` wraps the whole dispatch loop, so the shutdown `break`,
`BrokenProcessPool` and any other propagating exception all release the
window's lease — no pause paid, since `close()` never sleeps — and no lease
leaks past Stage A. Stage A reuses Stage B's `_SWEEP_YIELD_COMMITS`,
`_SWEEP_YIELD_SECONDS` and `_SWEEP_YIELD_PAUSE_SECONDS` rather than minting
its own knobs: both stages exist to bound how long an out-of-process hook is
locked out, not to describe anything specific to either stage's own work,
so a second set of constants would be two answers to one question. The
`_IngestTrace` record gains a `yield_s` field — seconds spent inside
`maybe_yield` boundaries since the previously emitted record — so the cost
this section exists to expose stays visible in the per-commit trace and does
not go dark the way it did before #280 (#260).
`test_a_hook_writing_between_stage_a_leases_lands_in_both` (adapted from
its pre-#280 form) pins `_SWEEP_YIELD_COMMITS = 1`: under a multi-commit
window the lease after a reverse write is a JOIN, so the test's 1 s
widening would lock the hook OUT instead of letting it in, and only a
1-commit window makes every commit's boundary a real release again — the
gap the test needs to exercise #347's per-release index commit.
Measured, same-batch A/B against master
(`evals/at_scale/results/280-stage-a-window-ab.json`,
`probe_lease_drop_cost.py`): Stage B's own window already crosses minigraf's 1000-WAL-entry
auto-checkpoint threshold mid-sweep — Stage B makes about 237 WAL writes per
swept commit (142512/600 at 600 commits), so its 25-commit window is ~5.9k
WAL entries — and this is unaffected by #280 and recorded only as an
out-of-scope observation: 75-77 auto-checkpoint firings (≈23.5-24.5 s) plus
~22-24 s of drops at 600 commits, both essentially identical between arms,
rising to 157 firings (≈80 s) at full history (1024 commits) — small against
Stage B's own ~845-865 s wall.

A hook using its OWN shipped retry schedule (`_LOCK_RETRY_MAX=5,
_LOCK_RETRY_BASE=0.05` doubling) cannot reliably land in the window's
0.1 s release even though the window itself is genuine: measured 8/8 misses
at shipped settings on this branch, and the SAME schedule also landed 0 of 6
on the pre-#280 per-commit-lease code (which offered no explicit pause at all).
So #280 did not make hook access worse — it did not by itself fix the
hook's coarse backoff either. That gap is pre-existing and separate from
this window's own guarantee, and was filed as issue #366; the branch's own
`TestStageAYieldsTheLock` test for the window's release interval therefore
drives the hook with a deliberately non-shipped continuous-polling retry
configuration instead, to isolate the window's own contract from #366's.

**#366 fixed it on the hook side: the hooks poll back to back to a deadline.**
The `_LOCK_RETRY_*` schedule had DEAD GAPS — under minigraf ≥2.0 each `open()`
polls the kernel lock for ~0.377 s, then the schedule sleeps 0.05/0.1/0.2/0.4 s,
so it listened only during `[0,.377] [.428,.805] [.905,1.282] [1.482,1.859]
[2.260,2.637]` (real budget ~2.6 s, not the "1.55 s" an old comment claimed).
A 0.1 s release inside a 0.4 s gap is missed deterministically, not unluckily.
Both hooks now call `mcp_server.use_hook_lease_deadline()`, which switches
THAT PROCESS's non-extended `db_lease`/`db_lease_async` to back-to-back
attempts until `_HOOK_LOCK_DEADLINE_SECONDS` (5 s) passes; `open()`'s own
5-50 ms internal polling leaves no gap, and `_HOOK_LOCK_POLL_SECONDS` only
floors a hot spin should `open()` ever fail fast. The MCP server never calls
it, so `call_tool`'s `_LOCK_RETRY_*` paths are unchanged — separate for the
same reason `_INGEST_LOCK_RETRY_*` is. 5 s, not more, because `codex.toml` and
`hermes.yaml` give the hooks 5 s / 10 s (`claude-code.json`: 30 s / 60 s); a
hook killed while still polling holds nothing. Raising the shared
`_SWEEP_YIELD_PAUSE_SECONDS` to ≥0.45 s instead was rejected: ~18% of wall at
2 s windows in both stages, and still no guarantee.

**Once hooks can land, ingestion must outwait them — the second half of the
same fix.** A hook that wins a release can hold the graph past ~2.6 s (the LLM
strategy holds its lease across a network call), and ingestion's next
re-acquire used `_LOCK_RETRY_*`, so the run would end `status: error`.
`_db_lease_async_committing_index` (every mid-run ingestion lease, both
stages' windows included) and the final-checkpoint lease now take
`db_lease_async(extended=True)`, the `_INGEST_LOCK_RETRY_*` 120 s budget.
Residual, stated not fixed: `try_acquire`'s blocking `open()` runs ON the event
loop, so each retry freezes it for ~0.377 s — pre-existing, now reachable for
longer while a hook holds the graph.

`TestHooksCatchLeaseWindowReleases` runs at SHIPPED window and retry constants.
One test runs the real `hooks/finalize_hook.py` (via `runpy`, JSON on stdin)
mid-Stage A and requires its fact in graph AND index, with the positive control
that the hook process EXITED before Stage A ended. The other has a hook-mode
process hold the graph 4 s from inside a Stage A release and requires
`status: complete`. Ablation-proven: deleting the hook's opt-in call reddened
the first 4 of 4; putting the committing lease back on the short budget
reddened the second 3 of 3 (`could not acquire a lease ... after 5 attempts`).
Both passed 8 of 8 under 2x-nproc CPU load.

**A WINDOW rather than a per-commit release, because the release is not
free.** `_DbLeaseManager.release()` at refcount 1 → 0 drops the handle, and
minigraf's `Drop for Inner` then runs a full O(graph size) checkpoint — #280,
measured at 47.3% of Stage A's write time, outside `_CheckpointPolicy`'s duty
gate and invisible to the trace's `ckpt_d_seconds`. Measured against a
baseline of one lease for the whole sweep, same binary and graph size: at the
shipped `_SWEEP_YIELD_COMMITS` of 25, +5.3% (60 commits, 0.9 MB graph) and
+2.1% (200 commits, 2.9 MB); at 1, +40.8% and +100.8%, which is why the
default is not 1. Marginal cost per extra handle drop was 4.4 ms at 0.9 MB and
14.4 ms at 2.9 MB — the graph grew 3.2x and the cost 3.3x, confirming the drop
checkpoint is O(graph size). Every config swept the same commits and reported
complete, so the window costs time, not outcome. When upstream minigraf#322
exposes `OpenOptions` (`wal_checkpoint_threshold = usize::MAX` suppresses the
Drop checkpoint), the drop checkpoint is suppressed and N can safely go to 1
— which is why this is a constant to lower rather than a structure to
rewrite. #280 itself landed as the `_LeaseWindow` described above, which
amortises the drop checkpoint over a window but does not remove it — the
constant still cannot go to 1 after #280, only after minigraf#322.

**The fact index must be COMMITTED before every window's lease release, and
for a while it was not — so the window, as first shipped, broke ingestion
instead of saving the hook's write (final whole-branch review C1).**
`_correction_sweep_through_update` writes index rows on ingestion's batched
`index_con` AFTER `_forward_apply`'s only `_commit_index_writer_safe`, and
`_index_write` never commits a caller-supplied connection. So a window ended
with SQLite's writer lock still held and the graph lock free — a LOCK-ORDER
INVERSION. The hook (`finalize_hook.py` → `handle_minigraf_transact` →
`_transact` with no `index_con`) takes the GRAPH lock first, then blocks on
SQLite for up to `fact_index.open_writer`'s 5 s busy timeout while still
holding the graph; ingestion holds SQLite and needs the graph back, gives up
after `_LOCK_RETRY_MAX` attempts (~2.6 s) outside the per-commit `try`, and
the run ends `status: error`. The hook's index insert then fails "database is
locked", swallowed by `_index_write`: the fact is in the graph and missing from
the index, a #302 divergence. Measured at shipped defaults, 100 commits,
real processes: 2 of 2 by the reviewer and 1 of 1 again on the pre-fix code
(`status: error`, `[fact_index] insert failed: database is locked`, the
hook's `:description` in the graph and not the index); after the fix 3 of 3
complete with the hook's fact in both. Every window now goes through
`_db_lease_async_committing_index`, which commits in a `finally` INSIDE the
lease — every exit (count or clock boundary, sweep done, abort, shutdown,
exception) — and after the window's last `_correction_sweep_through_update`,
so a window still ends only between fully-swept commits.
`TestStageBYieldsTheLock::test_a_hook_writing_graph_and_index_mid_sweep_lands_in_both`
drives a real `handle_minigraf_transact` from a separate process; with the
commit deleted it reddens on `status == "complete"` 5 of 5.

**Every lease `_run_ingestion` takes that writes index rows now commits
before it releases, not only Stage B's windows (#347).** Five more sites had
the same inversion: the preload lease (format stamp, `:ingestion/branch`,
`_frontier_load`'s migrations), Stage A's per-commit dispatch
(`_reverse_apply` writes index rows and never commits — only `_forward_apply`
does — so a reverse-heavy stretch held one SQLite transaction open across many
lease releases), the end-of-walk skipped-span flush, the lineage fold, and
`_ingest_tags`/`_last_run_write`. All five now go through
`_db_lease_async_committing_index`. Stage A takes no pause between leases, so
a real hook lands there rarely, but when it does the run ends `status: error`
exactly as in Stage B: reproduced by holding the graph free for 1 s after a
reverse write, with a real hook process
(`TestIngestionCommitsTheIndexBeforeReleasingTheGraph`). The class's
deterministic test checks `index_con.in_transaction` at every release and
names the offending line; each of the five sites was ablated on its own and
reddened it. The skipped-span flush needed `_skip_claim` forced, because a
fresh run never reaches it (see "#326's skip fast path is now VESTIGIAL").
The final-checkpoint lease writes no index rows and is unchanged. **Cost,
measured:** a 200-commit synthetic run went from 206 to 407 index commits,
+~10 ms total (~0.05 ms each), well inside run-to-run wall-clock noise. That
is expected, since `_forward_apply` already paid one commit per forward
position.

**Boundaries fall only between fully-swept commits.**
`_correction_sweep_apply`, `_forward_apply(lifecycle_only=True)` and
`_correction_sweep_through_update` are ONE unit — the watermark is deliberately
deferred until both halves land — so a boundary anywhere inside that triple
creates exactly the half-processed state the deferral exists to prevent. The
window closes after the watermark has landed and `nxt` already names the next
commit, so the next window re-enters carrying it across and does not re-plan.
`sweep_fragmented`, `nxt` and `skipped` are hoisted above the window loop for
the same reason.

**The pause is what makes the yield real, and without it the window is
worthless.** Releasing the lease and re-acquiring it crosses no await, so the
graph is free for MICROSECONDS — a free instant, not a free interval, and no
hook, however it polls, can reliably land in it. `_SWEEP_YIELD_PAUSE_SECONDS` (0.1) is awaited at the boundary, OUTSIDE the
lease by construction, and skipped once the sweep is done so the last window
never pays it. 0.1 s is sized against minigraf 2.0.0's `open()`, which does
not fail fast: it blocks ~375 ms polling 5 → 50 ms and returns as soon as the
lock frees, so a hook ALREADY blocked wins within ~5-50 ms of a boundary.
Measured +0.43 s over 4 boundaries against an arithmetic prediction of 0.4;
the cost is a flat 0.1 s per boundary from 1 to 100 boundaries and does not
grow with sweep length. On this repo's own history that PROJECTS to ~19
boundaries and ~1.9 s — arithmetic from the measured flat per-boundary cost,
not itself a measurement.
`asyncio.sleep`, never `time.sleep` — this runs on the event loop (#99), and
`_forbid_blocking_sleep_on_event_loop` fires on exactly that.

**Two stated residuals, neither fixed.** `_SWEEP_YIELD_SECONDS` (2.0) is
UNVALIDATED by measurement — it is sized by argument against the hooks' retry
budget, not by an experiment. The boundary is a disjunction and for a while
only one half had ever fired: every test set `_SWEEP_YIELD_COMMITS` to 1, so
the count operand was True at the first check and Python short-circuited the
`or` — the clock operand was never EVALUATED, not merely never true, while it
is the disjunct that delivers the feature in production, where one window's
commits can individually be slow. `test_the_clock_alone_closes_a_window` now
makes the count disjunct impossible (10**9) so only the clock can end a
window. And a hook that has not started blocking when a boundary arrives gains
nothing from that PARTICULAR boundary — it simply blocks and wins at the next
one — so the guarantee is "a waiter wins within one window", never "within one
pause". `_DbLeaseManager` exposes no waiter or contention signal, so "release
only when something is actually waiting" is not available without building one.

`evals/at_scale/probe_sweep_window_cost.py` is the instrument behind those
numbers, kept in the repo rather than a scratchpad (precedent:
`probe_lease_drop_cost.py`, #281). Its own caveats are load-bearing: synthetic
linear graphs of 0.9-3.2 MB against this repo's ~179 MB real one, no merges,
and **absolute numbers are NOT comparable across invocation batches** — the
baseline configuration, where neither window nor pause can apply by
construction, drifted 2.4x between two rounds on the same machine with no code
change. Run the arms you mean to compare back to back, interleaved, and repeat
them. All three constants are read at IMPORT, so the conftest `MINIGRAF_*`
scrub cannot reach them: a test that depends on a value must patch the
CONSTANT, not the variable.

**`_forward_apply`'s positional-argument hazard was the most valuable thing
phase 5 learned about code it did not change, and #346's prerequisite closed
it.** `lifecycle_only` and `persist_claim` were arguments 9 and 10, both
defaulted, and both reached the function POSITIONALLY through
`run_in_executor` (which takes no kwargs) — Stage B's call already passed fewer
than the full count. So inserting a parameter ahead of them raised no
`TypeError`; it silently rebound the existing booleans, and a wrong
`lifecycle_only` flips the whole function's behaviour. `_reverse_apply` had the
same shape (`persist_claim`, `claim_ident`, `absorbed_idents`). **Every
defaulted parameter of both functions is now KEYWORD-ONLY** (a bare `*` after
the required positionals), and all three dispatch sites submit a
`functools.partial` naming each flag, so a positional flag is a `TypeError` at
the first call rather than a silent rebind. Keep it that way: a new parameter
on either function goes after the `*`. `TestApplyDispatchIsKeywordSafe` pins
the signatures and spies on a real 1:1 run, requiring that it saw a Stage A
forward, a Stage A reverse AND a Stage B lifecycle call — a spy that never saw
a site proves nothing about it. Test spies read these flags from `kwargs`, never
by argument index.

The decomposition was DECLINED on a first pass and filed as #346 rather than
attempted, then done as a second PR (design doc
`docs/superpowers/specs/2026-09-20-forward-apply-decomposition-design.md`) once
the axis problem below had an answer. Every seam that would meaningfully
decompose the function moves mutable `_ForwardWalkState` across a new
boundary: the per-file loop alone was 243 lines carrying 16 in-place mutations
that touch 8 of the state's 12 dicts, with further mutation happening
indirectly through `_forget_closed_entity` and `_build_code_triples`.
Splitting by `lifecycle_only` is the wrong axis — the mutations partition by
FILE STATUS (D / R / A-M), not by the flag, which is why the flag leaves 183
unguarded lines stranded in the middle belonging to neither side, measured
before the shipped design was chosen.

**What shipped splits by file status into ten module-level helpers, behind
two carriers extracted first.** `_FwdCommitCtx` (frozen: commit_hash,
commit_ident, commit_ts_iso, reason, index_con) and `_ForwardCommitWrites`
(the five accumulators — add_triples, dep_add_triples, close_items,
closed_idents, renamed_old_paths — previously threaded through every branch
by hand) are what made any extraction possible at all: `add_triples` alone
was appended to or extended at 11 sites spread across the whole body, so
extracting a helper without first giving it somewhere to write meant either
returning a value from every call site or reaching back into the caller's
locals. `_forward_apply`'s EXECUTABLE body — the function's AST span minus its
own docstring's span, the number that does not rot when the prose around it
changes — shrank by two-thirds doing this: 525 lines (master `428ac7e`) to
171 (post-extraction, `86cd586`), and it stays 171 here, since this
documentation pass adds no code. Two numbers around it, stated separately so
neither is mistaken for the other: def-to-end (the whole `def` block,
docstring included) went 592 to 238 over the same two commits, then to 290 as
this pass grew the docstring itself from 67 lines to 119 documenting exactly
this change — at every revision, def-to-end equals docstring plus executable,
so any one of the three is checkable against the other two. (The plan
recorded the pre-refactor figure as 594; that came from a line-slice that
swept in trailing blank lines — AST says 592.) The ten helpers:
`_fwd_close_entity` and `_fwd_close_dep_edges` (two repeated sequences
collapsed into shared helpers — a three-step entity close that appeared six
times, and a dep-edge close that appeared in two of its three sites, the
third staying inline because it closes only a diffed subset rather than
everything recorded); `_fwd_apply_deleted_file`, `_fwd_apply_renamed_head`,
`_fwd_reconcile_and_build`, `_fwd_close_removed_children`,
`_fwd_diff_dependencies` (the per-status/per-file dispatch); and
`_fwd_apply_renamed_pairs`, `_fwd_close_renamed_old_paths`,
`_fwd_apply_gitlinks` (the three post-loop passes). The write tail —
:parent edges, the three watermarks, the checkpoint — was NOT moved; see
below.

**`_fwd_reconcile_and_build` is INDIVISIBLE, and the reason is a specific
ordering dependency, not a size judgment.** It is the single helper covering
BOTH of the old flag's sites 2 and 3 (the reconciliation gate and the
emission gate) because site 2's `state.entity_valid_from.pop(ident, None)`
exists precisely so that site 3's `_build_code_triples` treats that ident as
newly introduced. Extracting the pop into one helper and the build into
another — or extracting the gate without the pop — mints a SECOND
`:introduced-by` alongside the reverse stream's provisional guess (#235).
The two gates stay separate booleans inside the one function rather than
being fused into a single predicate, even though they evaluate identically
today: fusing would remove the ability to change reconciliation ownership
without also changing emission, and the two exist for different documented
reasons.

**Call order.** Process files in `extracted_files` order. A deleted file
("D") does not go through the added, modified or renamed paths ("A"/"M"/"R").
For a rename, run `_fwd_apply_renamed_head` first. Capture `previous_idents`
from `state.file_entities` before `_fwd_reconcile_and_build` appends to the
same list, so the comparison uses only identifiers that were already there.
Then run `_fwd_close_removed_children` for modifications and
`_fwd_diff_dependencies` for the applicable files.

After the per-file loop, keep the existing order so records are written in
the same sequence. Run `_fwd_apply_renamed_pairs` to close matched entities
and record their rename links. Then run `_fwd_close_renamed_old_paths`; it
uses `renamed_pairs` to skip those identifiers and closes the remaining
children and dependencies. Then apply gitlinks and write the collected records.

**State mutation is DECLARED, not enforced, and that distinction is
deliberate rather than a shortfall to close later.** Each helper's
docstring states which `_ForwardWalkState` fields it reads and writes
(direct or via `_forget_closed_entity`/`_build_code_triples`) and which
`_FwdCommitCtx` fields it reads and `_ForwardCommitWrites` fields it
appends to — but nothing raises if a future edit touches a dict a helper's
docstring does not mention; the state object stays a plain mutable dataclass
passed by reference. A narrowed view object that raises on access outside
its declared field set was considered (approach C in the design doc) and
deferred, not rejected: it costs a wrapper class and per-access indirection
on a hot path, and two of the shared helpers take raw dicts positionally in
a way that fights it. It can be layered on top of the current shape later
without redoing the split.

**Verification was a differential write-sequence oracle, not the suite
alone.** This is a pure refactor — no new fact shape, no `GRAPH_FORMAT_VERSION`
bump — so its acceptance criterion is that ingestion issues the identical
sequence of database commands before and after, and the suite cannot show
that on its own. `evals/at_scale/probe_forward_apply_write_parity.py`
records every `_db_execute`/`_index_write`/`_commit_index_writer_safe` call
and every `_db_checkpoint_gated` CALL (never its outcome, since
`_CheckpointPolicy`'s duty gate makes whether a given call actually
checkpoints vary run to run on identical code) issued while a THREAD-LOCAL
tag names the commit currently being applied — not while any frame is "on
the stack" in a general sense. The probe's `spy_forward`/`spy_reverse`
wrappers set that tag on entry to the real `_forward_apply`/`_reverse_apply`
call and clear it on exit, on whichever thread makes that call (the write
executor thread, synchronously); a command is tagged if and only if it runs
on that same thread while the tag is set. It is a thread-local rather than a
plain global for exactly this reason — a plain global would also mis-tag
work the event-loop thread happens to run while an apply is in flight — and
the same property cuts the other way: work an apply call dispatches onto a
DIFFERENT thread would carry no tag at all, tagged nowhere and compared by
nothing, even though it is logically part of that apply. Nothing in either
apply function does this today, so the oracle's coverage is currently
complete, but this is a property to re-check before trusting the oracle
again, not a guarantee that survives such a change automatically. The probe
compares two recordings per commit rather than as one global list (the two
streams interleave through executors, so global order is not stable run to
run). **`PYTHONHASHSEED=0` is required in every arm**: several sites
iterate sets/dicts of strings (`current_deps - previous_deps`,
`submodule_paths`, `renamed_old_paths`), so hash randomization alone
reorders emitted triples between two runs of IDENTICAL code and would make
a real difference look like noise, or a non-difference look like one. The
probe's own `record_run()` refuses to run unless it is set from the command
line, since assigning it to `os.environ` from inside a running process
changes nothing. The recording's own dropped-command count
(`untagged_mismatch`, everything recorded while the executing thread carries
no tag) is reported but deliberately NOT gating: measured directly, it drifted between
invocation batches on completely unmodified code (475641 vs. 475623 of the
same corpus, same ratio, same seed), so treating a difference there as a
finding would be exactly the kind of batch-drift noise this repo has
already been burned by elsewhere (`probe_sweep_window_cost.py`'s 2.4x
baseline drift). It was run over four corpora arms — this repo's own
history and a mandatory synthetic repo covering gitlink and rename branches
this repo's history barely exercises, at both the 1:1 and forward-only
stream ratios — and reported zero diffs.

**`_lineage_marker_ident` is injective only over `_code_ident` output, and the
precondition is structural rather than conventional.** It collapses every `/`
in the entity ident to `-`, so the raw function is NOT injective in general.
It is safe because every real caller passes a `_code_ident`-produced ident,
which always carries exactly ONE `/`: `_canonical_ident`'s
`re.sub(r"[^a-z0-9_-]", "-", ...)` replaces every character outside
`[a-z0-9_-]`, `/` included, so no `/` from a source path can survive into the
ident body, and the single `/` is the type-prefix separator appended
afterwards. **Single-slash is necessary but not sufficient: the type prefix
must also be HYPHEN-FREE**, so that the one `/` sits at a fixed boundary the
`-` it collapses into cannot be confused with — with a hyphenated prefix,
`:a-b/c` and `:a/b-c` both become `:lineage/a-b-c`. That holds today because
`_code_ident` is only ever called with the literals
`module`/`function`/`class`/`variable`/`field` (verified by grep: every call
site passes one of those literals, a loop over exactly the four child
categories, or a `renamed_pairs` category drawn from the same pools); minting
a hyphenated code entity type would break it. Both halves — that the raw function is not injective, and that
`_code_ident` output is single-slash — are pinned by test rather than asserted
by reasoning: `test_lineage_marker_ident_is_not_injective_on_raw_input` and
`test_code_idents_carry_exactly_one_slash` (tests/test_mcp_server.py), driven
over adversarial paths (`a/b.py`, `a-b.py`, `a/b/c.py`, `a-b/c.py`,
`a/b-c.py`). If a future caller ever mints a marker from something other than
a `_code_ident` output, re-check this before trusting it.

**No `GRAPH_FORMAT_VERSION` bump anywhere in phase 5, and no migration.**
`:ingestion/branch` only adds a fact going forward; the frontier-low retention
check only discards facts that already exist; the yield window writes nothing
at all. A graph that predates phase 5 records no branch and therefore reads
`proved_nothing` on the orphan check — the honest answer, and the reason
`_ingestion_branch_read` returns None rather than defaulting to `"master"`.
Existing graphs are not repaired; an affected one is rebuilt into a fresh
graph path, as everywhere else in this arc.

**Stage B writes one kind of entity rather than reconciling it: a REBIRTH
inside the reverse region (#349).** The reverse stream cannot see
incarnations: it skips "D" files, and a commit removing a function from a
surviving file simply lacks it, so it writes ONE entity, walks its guess down
to the first birth, and leaves a retroactive `:modified-in` at each rebirth.
Stage B's lifecycle pass closes that entity at the first removal, and before
the fix nothing re-opened it — `_forward_apply(lifecycle_only=True)` discards
its A/M output, and `_correction_sweep_apply` met the reborn entity in case
3's ambiguous-zero skip. The run reported `complete` with the entity not live
at HEAD. No gate could see it: not live, so both `:introduced-by` checks skip
it; graph and index agree, so `divergence` is 0. stderr was NOT silent, as the
issue said — each rebirth printed an ordinary "left unreconciled ...
introduced-by values: []" line — but that only feeds
`correction_sweep_skipped`, which nothing gates. The same failure hit an
entity born in the FORWARD region and then removed and reborn inside the
reverse one.

`_correction_sweep_apply` now treats **zero `:introduced-by` AND no live
`:ident`** as a rebirth: it writes the entity's full candidate triples at this
commit (`:contains` one per call) and retracts `[ident :modified-in <this
commit>]`. Both halves are load-bearing, and ablation proves it: without the
write the entities are not live; without the retract the self-modification
check and the point-in-time comparison go red. Liveness is what separates a
rebirth from #313's torn entity (live, zero values), which keeps the
fail-safe skip. The check sits only on the zero-values path, so the common
case pays no extra query. `TestRebirthInsideReverseRegion` runs the parity
oracle plus point-in-time snapshots at every commit date, over two lives of a
module and a function in each group.

**Measured exposure on this repo: nil at FUNCTION level too.** The 957-commit
history (`49acbb1`) was built three ways: forward-only, 1:1 pre-fix, and 1:1
post-fix. All three agree exactly on 3988 live code entities and 3899
`:introduced-by` facts, and pre and post are identical in every compared set.
The forward-only graph did carry 23 `:modified-in` edges the multi-stream
graphs lack. They were NOT this defect: every one sat at the entity's own
introduction commit, from a name defined twice in one file (`_ingest` in
several test classes) — #351, below. No graph format bump and no migration:
this only changes what Stage B writes going forward.

**One file defining one name twice yields ONE entry, the FIRST (#351).**
`_code_ident` maps a method name shared by several classes, a redefined
function, or a class-level attribute that `__init__` also assigns through
`self` to a single ident, and `_precompute_file_triples` used to emit an entry
per occurrence. `_build_code_triples` then introduced the ident from the first
and took the "already known" branch on the second, asserting `:modified-in` at
the entity's own `:introduced-by` commit — in the forward walk of BOTH modes,
not only forward-only. The close path had a second defect of the same shape:
`field_static_map` kept the LAST declaration's `:static` while the
introduction wrote the FIRST's (`x = 1` at class level is `true`, `self.x` in
`__init__` is `false`), so a close retracted a value never asserted and left
the real `:static` live on a closed field; and
`_forward_structural_triples_by_ident` kept the last entry's triples. Now
`_first_entry_per_ident` dedupes all four entry lists at source and
`field_static_map` uses `setdefault`, so every consumer sees the same entity.
Each half was ablated separately and reddens its own tests
(`TestDuplicateNameInOneFile`). No format bump, no migration: existing graphs
keep their self-edges and stale `:static` facts and get rebuilt, per the
standing decision.

**Lineage point queries are cached for the length of an ingestion run
(#239).** minigraf 2.0.2 (#380) cut a bound-entity point query to O(that
attribute's own history), which leaves exactly the attributes lineage keeps
rewriting — `:introduced-by`, `:modified-in` — expensive until minigraf#379
(v3.0.0, excluded by our cap). `_LineageQueryCache` (mcp_server.py) caches
`[<e> <attr> ?v]` for `:introduced-by`, `:modified-in`, `:ident` and the
lineage marker's `:entity`, read through `_point_query_values`. Measured before
it was built (`evals/at_scale/probe_lineage_cache_hit_rate.py`, full history):
2.64M such queries, 653 s of exec time; write-through at whole-run scope hits
**99.4% with zero mismatches** against the real query, where a
never-invalidating control mismatches 482,079 times. A/B:
`results/239-lineage-cache-ab.json` — full history at `15bcb6d`, one
interpreter, cache off/on interleaved A B A B: **wall 2272 s → 1644 s median
(0.72x)**, both cache-on runs faster than both cache-off runs (spread 4–5%
per arm), point-query exec time 584 s → 2.5 s, handle drops unchanged
(403 s → 391 s) — the explicit pre-drop checkpoint moved that work rather
than adding to it. Parity identical across all four runs (fact_audit
divergence 0, census clean).
Spec: `docs/superpowers/specs/2026-09-29-lineage-point-query-cache-design.md`.

Four things it rests on, each ablation-proven in `tests/test_lineage_cache.py`:

  * **Write-through lives in `_transact`/`_retract`, the only graph writers in
    the module**, so no call site maintains it by hand. A current transact adds
    the value, a retract removes it (minigraf removes a value even when it was
    asserted twice), and anything it cannot model — a bounded or future window,
    a `#uuid` entity, an escaped string, a write that raised, a watched
    attribute `_FACTS_TRIPLE_PATTERN` did not parse — drops the key. A new
    writer that bypasses those two functions breaks the cache silently.
  * **`_db_native_lock` is an `RLock` now**, held across a read's query AND
    store and a write's execute AND update. A write landing between a fill's
    query and its store would otherwise be a no-op on the uncached key and the
    fill would store the pre-write answer.
  * **Across handles it is kept only while no other process can have
    written.** Per-handle scope would forfeit ~510 of the 650 s (a run opens
    ~319 handles, #280's windows). `before_drop` checkpoints while we still
    hold the handle and records `_graph_stamp` — the v7 header's
    `last_checkpointed_tx_count` (bytes 24..32) plus the `.wal` size — and
    `on_open` compares it right after the next open, clearing on any
    difference, a missing stamp, or a header version other than 7. **The
    stamp is taken BEFORE the drop, never after**: the drop releases the
    kernel lock, and a foreign writer landing in that gap would be baked into
    the stamp. It costs nothing, because minigraf's drop-time checkpoint skips
    when nothing is pending — the work moves, it is not repeated. A foreign
    read or bare open/close moves neither half (measured, and pinned by
    `TestGraphStamp`), so the hooks' reads do not cost the cache.
  * **Active only inside `_run_ingestion`** (enabled in its try, disabled in
    the outer finally, and by `_lease_manager.reset()`), so `call_tool` and the
    long-lived server's memory are unchanged. `_LINEAGE_CACHE_ENABLED` is the
    kill switch — a CONSTANT, patched, never an env var.

**The whole suite runs in verify mode** (`tests/conftest.py` sets
`_LINEAGE_CACHE_VERIFY`): every hit also runs the real query and raises on a
difference, so every ingestion test re-proves the probe's zero-mismatch result.
`TestVerifyMode` is its positive control. Write parity with the cache on vs
off was checked with `probe_forward_apply_write_parity.py` on reads-filtered
recordings (hits skip their queries by design): identical on the synthetic
corpus (428 = 428 write commands) and a 300-commit slice of this repo
(22,146 = 22,146), with a forward-only arm as the negative control.

`_point_query_values` returns values SORTED, where the old helpers returned
the backend's order, so a hit and a miss agree and `_entity_introduced_by_query`
picks the same value of a corrupt two-valued entity (#235) with the cache on
or off. Residual, stated not fixed: a fill reflects the clock at fill time, so
a fact already stored with a FUTURE `:valid-from` (a commit dated ahead of the
clock) that becomes current mid-run stays invisible to the cache until the run
ends. No `GRAPH_FORMAT_VERSION` bump: nothing written changes.

**The reverse walk no longer writes a retroactive `:modified-in` it would have
to take back (#369).** After #239, Stage B's retracts were the largest bucket
left. `evals/at_scale/probe_sweep_retract_attribution.py` keys every write by
phase, call site and attribute set, and tracks live facts so each retract
names the site that WROTE what it removes
(`results/369-retract-attribution.json`, full history at `daf1b8d`): 232,182
of Stage B's 239,866 retracts, 545 s of 650 s of write time, were
`_correction_sweep_apply`'s case-3 unchanged-ident retract, and 230,829 of the
facts they removed came from `_reverse_apply`'s retroactive
`[ident :modified-in <superseded guess S>]`. That edge was written on every
provisional move without asking whether the body changed at S; the sweep then
reached S, found the ident in S's `unchanged_idents`, and took it back.

`_reverse_apply` now takes a run-scoped `guess_unchanged` map
(`_run_ingestion`'s `rev_guess_unchanged`), ident -> (current guess, unchanged
at that guess), and skips the edge only on an exact `(S, True)` entry. Three
things it rests on, each ablation-proven in
`TestReverseRetroactiveEdgeSkipsUnchanged`:

  * **The criterion is the sweep's own.** Both sides read
    `precomputed["unchanged_idents"]` of S from the same extraction, so a
    skipped edge is exactly one case 3 would retract.
  * **The map is updated AFTER the retroactive loop**, which reads each
    ident's PREVIOUS entry; updating first overwrites S with C and the skip
    never fires. Only idents whose guess this commit asserted or moved are
    recorded (the provisional batch's return set, which now has a production
    consumer), and the flag defaults to False, the side that writes the edge.
  * **Never persisted.** A missing or stale entry -- a resumed run, another
    interval, a guess moved by anything else -- writes the edge as before, and
    the sweep still owns it. `_reverse_apply` runs only on `write_executor`'s
    single worker, so the map needs no lock.

The one permitted difference: an entity the sweep leaves PROVISIONAL (case 2)
used to keep the unchanged edge, since only case 3 retracts it; it now never
gets one. It does not occur on this repo: full history under both builds gave
identical graphs -- 40,163 current facts differing only in
`:ingestion/last-run-at`, 4,385 `:modified-in` across valid time, identical,
fact_audit divergence 0 (`results/369-parity.json`).

Measured (`results/369-sweep-retract-ab.json`, `probe_code_ab.py`: master vs
branch as two source trees, one interpreter, cache on, interleaved A B A B, full history at `daf1b8d`):
**wall 1627 s -> 796 s median (0.49x)**, both branch runs faster than both
master runs (spread 4% / 1%); DB exec 668 s -> 108 s; Stage B retracts
239,866 -> 9,037 (567 s -> 14 s); handle drops 402 s -> 223 s, since the graph
FILE fell 604 MB -> 339 MB -- 232k assert/retract pairs no longer sit in
history. Why a retract cost ~2.4 ms: not the entity's history. minigraf
2.0.2's retract materializes a retraction fact with no lookup, then takes the
transact path -- one WAL entry, `fdatasync` under the default
`SyncMode::Full`, and the 1000-entry auto-checkpoint, which counts CALLS, not
facts (p50 1.33 ms against a 2.35 ms mean; the tail is the checkpoint).

**Retracts collapse under minigraf#287 exactly as transacts do**, measured on
2.0.2: two retracts of one `(entity, attribute)` in one call leave one of the
two facts visible until the next checkpoint. Batching retracts is safe only
across DISTINCT `(entity, attribute)` pairs. The 1,353 edges
`_forward_reconcile_provisional` writes at a superseded guess are the same
shape and were left alone (~2 s); it lacks the guess commit's parse, as its
own comment says. No `GRAPH_FORMAT_VERSION` bump: existing graphs keep their
retracted edges in history, which costs file size, not correctness.

**Stage B parses ahead of itself (#372).** After #280/#239/#369 Stage B was
~66% of wall and untraced. `evals/at_scale/probe_sweep_parse_cost.py` now
splits it into serial, non-overlapping components with an explicit remainder
(`results/372-stage-b-attribution.json`, full history at `e89a021`): of
412.5 s, **327.5 s (79%) was the parent waiting on the re-parse** (#352),
~57 s window boundaries (pre-drop checkpoint 31, pause 13.6, reopen 12.2),
17 s policy checkpoints, 9.5 s every Stage B write, 1.2 s unaccounted. The
wait was serial with the process pool otherwise idle.

`_SweepPrefetch` (mcp_server.py) submits the next `pipeline_depth` positions,
never past the ceiling, while the current commit's writes run, because
`_correction_sweep_next` always selects `through + 1`. A result is used only
when the selected hash matches the submitted one; `_extract_commit` is a pure
function of (repo, hash, ignore_patterns), so a hit writes what a fresh parse
would. #352's sidecar stays rejected. `_SWEEP_PREFETCH` is the kill switch —
a CONSTANT, patched, never an env var — and False is the serial loop exactly.

Two things it rests on, each ablation-proven in
`TestStageBPrefetchesExtraction`:

  * **`discard()` runs in a `finally` around the whole window loop** and
    cancels BOTH futures. The concurrent one stops a queued parse from ever
    starting — cancelling only the asyncio wrapper reaches it a loop tick
    later, by which time a free worker has started it (measured). The
    wrapper's cancel silences a failure of a parse nobody took, whether it
    already landed or lands later. A done-callback retrieving the exception
    was tried and was DEAD CODE: `Future.cancel()` clears the
    never-retrieved flag even on a done future, so its ablation stayed green.
  * **The ordering test spies `ProcessPoolExecutor.submit`**, not
    `loop.run_in_executor`: every route to the pool ends there, so it sees
    the old serial loop's single submission too, and the old loop fails it.

Measured (`results/372-sweep-prefetch-ab.json`, `probe_code_ab.py`, master vs
branch, interleaved A B A B, full history at `e89a021`): **wall 814 s -> 507 s
median (0.62x)**, both branch runs faster than both master runs (spread 2% /
1%). Parity identical in all four runs: 40,468 facts, divergence 0, census
clean, both `:introduced-by` checks 0. The ~307 s saved matches the parse
wait; DB exec (108 -> 114 s) and drops (223 -> 199 s) barely moved, so Stage
B's remaining cost is now the window boundary and policy checkpoints. No
`GRAPH_FORMAT_VERSION` bump: nothing written changes.

**A forward position's three "contiguous from C0" markers go down in ONE
retract and ONE transact (#377).** `:ingestion/watermark`, frontier-low's
moved bound + `:pos-count` and `:ingestion/lineage-confirmed-through` were
three retract+transact pairs per forward position. They are now built by
`_ingestion_marker_delta` / `_frontier_claim_delta` and written together in
`_forward_apply`. Three distinct entities, so minigraf#287 cannot collapse
them, and #342's "together or not at all" becomes atomic. `_watermark_update`,
`_lineage_confirmed_through_update` and `_frontier_persist_claim` still exist
for every other caller; a test that breaks the forward write phase patches
`_ingestion_marker_delta`, not `_watermark_update`.

**The issue's premise was measured before anything was built, and it was
smaller than claimed.** `probe_sweep_retract_attribution.py` on full history at
`b6fb093`: bookkeeping was 12.1% of Stage A write calls, 2.1% of Stage B's,
0.7% of facts and 1.8 s of 55 s write exec — not "a large share" of the graph.
The issue's "replay is cheap because of #326's skip" is also wrong (the skip
is vestigial since #325). So cadence batching (deferring claims to a window
flush) was DECLINED by the user: it would buy the other ~6% at the price of
re-proving #326's per-interval floor, #342's ceiling and the end-of-walk span
flush under deferral. The value is at scale, where minigraf's 1000-entry
auto-checkpoint counts CALLS and is the dominant checkpoint term since #379.
Measured (`results/377-forward-bookkeeping-batch.json`): Stage A write calls
14,354 -> 13,488 (-6.0%), Stage B unchanged, current facts identical
(40,817 = 40,817, only `:last-run-at` differs). No `GRAPH_FORMAT_VERSION` bump.

## Claude Code Plugin Publishing

The plugin is published via a stub architecture — `install.py` handles all registration automatically.

**Why a stub:** Claude Code's internal copier (`mc$()`) copies the plugin source tree to a versioned cache. REPO_DIR contains `.venv/` (hundreds of MB), causing the copy to fail silently. `install.py` builds a minimal stub at `~/.claude/plugins/stubs/temporal-reasoning-local/` containing only `.claude-plugin/` and `skills/`, which `mc$()` can copy successfully.

**Five files that must be correct** (all written by `install.py`):

1. `~/.claude/plugins/stubs/…/.claude-plugin/marketplace.json` — must have `owner` field; plugin `source: "./"`
2. `~/.claude/plugins/stubs/…/.claude-plugin/plugin.json` — plugin identity and version
3. `~/.claude/settings.json` — `enabledPlugins` + `extraKnownMarketplaces` → stub dir
4. `~/.claude/plugins/installed_plugins.json` — `installPath` → versioned cache dir
5. `~/.claude/plugins/known_marketplaces.json` — **authoritative store**; `source.path` and `installLocation` → stub dir (settings.json changes don't propagate here automatically)

**Version bumps:** canonical version lives in `.claude-plugin/plugin.json`; `install.py` reads it via `PLUGIN_VERSION`. Stale versioned cache dirs are deleted on each run. That read has **no fallback** and exits on failure, deliberately: the version names the cache dir Claude Code is told to copy the stub into, and the same run deletes every cache dir that is not it — so a guessed version deletes the working install and registers a path nothing will populate, while the script prints a tick and exits 0. It used to fall back to a hardcoded `0.3.0`.

**Diagnosing failures:** `claude plugin list` shows per-plugin status and errors. "Plugin X not found in marketplace Y" means marketplace.json failed validation — check the `owner` field and run `claude plugin validate <stub-dir>`.

**Official directory structure** (from docs): the recommended layout separates marketplace root from plugin subdir, with `source: "./plugins/my-plugin"` in marketplace.json. Our stub uses `source: "./"` (root = plugin), which is non-standard but works. A proper separation would let `mc$()` copy without the stub workaround.

**Offline resilience:** set `CLAUDE_CODE_PLUGIN_KEEP_MARKETPLACE_ON_FAILURE=1` to prevent Claude Code from wiping the marketplace cache when a git pull fails.

**Files outside plugin dir:** plugins are copied to cache, so `../relative-paths` break. Use symlinks if the plugin needs to reference files outside its directory.

## Query Examples

```python
# Basic query
minigraf_query(datalog="[:find ?x :where [?e :attr ?x]]")

# With temporal
minigraf_query(datalog="[:find ?x :as-of 5 :where [?e :attr ?x]]")

# Count
minigraf_query(datalog="[:find (count ?e) :where [?e :description ?d]]")
```
