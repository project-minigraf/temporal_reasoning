"""Attribute correction sweep pauses to actual prefetch waits and writer work (#435).

    python evals/at_scale/probe_sweep_pauses.py --repo PATH --extract HASH HASH^
    python evals/at_scale/probe_sweep_pauses.py --repo PATH --ref HASH~64..HASH
    python evals/at_scale/probe_sweep_pauses.py --repo PATH --ref HASH --scratch-dir .

Ranges exercise real commit diffs on an initially empty graph. Only a full ref
reproduces the graph history. Times use a common Linux monotonic clock across
the parent and spawned workers. Worker totals overlap other positions. Only
wait_s and writer_s are charged to each interval between swept() calls.
"""

import argparse
from collections import Counter
from contextlib import ExitStack
from importlib.metadata import version
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from time import monotonic
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import mcp_server as server
from evals.at_scale.bench_sweep_read_cost import replay


class Timings:
    """Exclusive timings for nested synchronous calls on one worker or writer."""

    def __init__(self):
        self.seconds = Counter()
        self.calls = Counter()
        self.accounted = 0.0

    def wrap(self, name, fn):
        def timed(*args, **kwargs):
            before = self.accounted
            start = monotonic()
            try:
                return fn(*args, **kwargs)
            finally:
                elapsed = monotonic() - start
                self.seconds[name] += elapsed - (self.accounted - before)
                self.accounted = before + elapsed
                self.calls[name] += 1

        return timed

    def install(self, stack, groups):
        for name, attrs in groups.items():
            for attr in attrs:
                timed = self.wrap(name, getattr(server, attr))
                stack.enter_context(patch.object(server, attr, timed))


def timed_extract(repo, commit, patterns):
    """Top-level spawn target. Return the real result with small timing metadata."""
    started = monotonic()
    timing = Timings()
    parser_for = server._thread_parser

    def parser(path):
        real = parser_for(path)
        if real is not None:
            return SimpleNamespace(parse=timing.wrap("parse", real.parse))

    with ExitStack() as stack:
        stack.enter_context(patch.object(server, "_thread_parser", parser))
        timing.install(
            stack,
            {
                "git": ["_git_diff_tree_raw", "_git_blob_content", "_git_file_content"],
                "tree_inventory": ["_known_files_at_commit", "_SegmentSuffixIndex"],
                "ast": [
                    "_collect_entity_nodes",
                    "_extract_globals_and_fields",
                    "_extract_from_source",
                ],
                "rename": ["_match_renamed_entities"],
                "imports": ["_resolve_module_import"],
                "triples": ["_precompute_file_triples"],
            },
        )
        result = server._extract_commit(repo, commit, patterns)
    return result, dict(
        hash=commit,
        started=started,
        finished=monotonic(),
        files=len(result[0]),
        calls=timing.calls,
        worker_s=timing.seconds,
    )


def split_wait(task, take):
    """Intersect each phase with the actual await, including a cold submit on a miss."""
    parts = {}
    cursor = take
    for name, end in (
        ("queue", "started"),
        ("worker", "finished"),
        ("transfer", "received"),
        ("resume", "consumed"),
    ):
        parts[name] = max(0, task[end] - cursor)
        cursor = max(cursor, task[end])
    return parts


def measure(repo, ref, graph):
    positions = []
    writer = Timings()
    marks = {}
    progress = server.ingest_progress.RunProgress
    planned, swept, ended = progress.sweep_planned, progress.swept, progress.sweep_ended

    class Prefetch(server._SweepPrefetch):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs, extract=timed_extract)
            self.tasks = {}

        def _submit(self, commit_hash):
            task = self.tasks[commit_hash] = dict(submitted=monotonic())
            future = super()._submit(commit_hash)

            # Registered before take awaits the future. Includes IPC,
            # deserialization and delivery to the parent event loop.
            def received(_):
                task["received"] = monotonic()

            future.add_done_callback(received)
            return future

        async def take(self, commit_hash):
            take = monotonic()
            result, row = await super().take(commit_hash)
            consumed = monotonic()
            row.update(self.tasks.pop(commit_hash), take=take, consumed=consumed)
            # An already-done future can be taken in the same loop tick
            # that resolves it, before its callback runs. In that case
            # take is an upper bound on delivery and none of it blocked.
            row.setdefault("received", take)
            row["wait_s"] = split_wait(row, take)
            positions.append(row)
            return result

    def start(run, *args, **kwargs):
        planned(run, *args, **kwargs)
        marks["start"] = marks["previous"] = monotonic()
        writer.install(
            stack,
            {
                "reconcile": ["_correction_sweep_apply"],
                "lifecycle": ["_forward_apply"],
                "watermark": ["_correction_sweep_through_update"],
                "select": ["_next_in_sweep_region"],
                "index": ["_index_write", "_commit_index_writer_safe"],
                "checkpoint": ["_db_checkpoint"],
            },
        )

    def complete(run, pos):
        swept(run, pos)
        now = monotonic()
        positions[-1].update(
            position=pos, gap_s=now - marks["previous"], writer_s=dict(writer.seconds)
        )
        writer.seconds.clear()
        marks["previous"] = now

    def finish(run, outcome):
        marks["end"] = monotonic()
        marks["tail_writer_s"] = dict(writer.seconds)
        ended(run, outcome)

    with ExitStack() as stack:
        stack.enter_context(patch.object(server, "_SweepPrefetch", Prefetch))
        stack.enter_context(patch.object(progress, "sweep_planned", start))
        stack.enter_context(patch.object(progress, "swept", complete))
        stack.enter_context(patch.object(progress, "sweep_ended", finish))
        report = replay(repo, ref, graph)

    status = server.handle_minigraf_ingest_status()
    run = status["this_run"]
    sweep_s = marks["end"] - marks["start"]
    pauses = [r for r in positions if r["gap_s"] >= 60]
    report.update(
        positions=positions,
        sweep_s=sweep_s,
        per_min=60 * len(positions) / sweep_s,
        tail_writer_s=marks["tail_writer_s"],
        long_pauses=len(pauses),
        long_pause_s=sum(r["gap_s"] for r in pauses),
        retired=run["retired"],
        failed=run["failed"],
        lineage=status["lineage"],
    )
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--extract", nargs="+", help="time isolated commits in order")
    mode.add_argument("--ref", help="replay a Git ref or range on Linux")
    parser.add_argument("--scratch-dir", type=Path)
    args = parser.parse_args()
    if args.extract:
        patterns = server._load_ignore_patterns(str(args.repo))
        report = {"extractions": []}
        for rev in args.extract:
            commit = subprocess.check_output(
                ["git", "rev-parse", "--verify", rev + "^{commit}"], cwd=args.repo, text=True
            ).strip()
            report["extractions"].append(timed_extract(str(args.repo), commit, patterns)[1])
    else:
        with tempfile.TemporaryDirectory(dir=args.scratch_dir) as temp:
            report = measure(args.repo, args.ref, Path(temp) / "g.graph")
    report.update(python=sys.version.split()[0], tree_sitter=version("tree-sitter"))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
