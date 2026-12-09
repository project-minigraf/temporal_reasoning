"""Measure graph reads by Stage B operation on Linux (#400).

    python evals/at_scale/bench_sweep_read_cost.py --filler-facts 1000000
    python evals/at_scale/bench_sweep_read_cost.py --snapshot offline.graph
    python evals/at_scale/bench_sweep_read_cost.py --repo /path/to/repo --ref HEAD

The synthetic run holds marker history constant as unrelated data grows.
An offline ingestion snapshot preserves real frontier and watermark histories.
The repo run ingests the given Git ref and reports individual sweep queries
and writes that read at least the pre-call graph size. All modes write to a
temporary graph and index under --scratch-dir.
The open control includes MiniGraf 2.x checksum verification. rchar includes
page-cache hits and a small read of /proc itself. A shrinking WAL across a
write indicates a native checkpoint within that call.
"""
import argparse
import asyncio
from importlib.metadata import version
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from minigraf import MiniGrafDb
import mcp_server as server


def replay(repo, ref, graph):
    os.environ["MINIGRAF_GRAPH_PATH"] = str(graph)
    wal = Path(str(graph) + ".wal")
    events = []
    execute = server._db_execute

    def observe(db, datalog):
        run = server._ingest_progress.get("_run")
        if run is None or run._sweep_state != "running":
            return execute(db, datalog)
        size = graph.stat().st_size
        wal_before = wal.stat().st_size if wal.exists() else 0
        tid = threading.get_native_id()
        before = server._thread_rchar(tid)
        if before is None:
            raise RuntimeError("the replay requires Linux thread I/O accounting")
        started = time.perf_counter()
        result = execute(db, datalog)
        seconds = time.perf_counter() - started
        read = server._thread_rchar(tid) - before
        if size and read >= size:
            wal_after = wal.stat().st_size if wal.exists() else 0
            caller = []
            frame = sys._getframe(1)
            while frame is not None and frame.f_globals is vars(server):
                caller.append(f"{frame.f_code.co_name}:{frame.f_lineno}")
                frame = frame.f_back
            events.append(dict(operation=datalog.partition(" ")[0].lstrip("("),
                               completed_positions=run._swept, graph_bytes=size,
                               rchar_bytes=read, seconds=seconds, wal_shrank=wal_after < wal_before,
                               caller=caller))
        return result

    server._db_execute = observe
    started = time.perf_counter()
    try:
        asyncio.run(server._run_ingestion(str(repo.resolve()), ref))
    finally:
        server._db_execute = execute
    status = server.handle_minigraf_ingest_status()
    sweep = status.get("streams", {}).get("sweep", {})
    if status["status"] != "complete" or not sweep.get("swept"):
        raise RuntimeError(f"no completed sweep for {ref}: {status}")
    return dict(minigraf=version("minigraf"), repo=str(repo.resolve()), ref=ref,
                status=status["status"], swept=sweep["swept"], seconds=time.perf_counter() - started,
                graph_bytes=graph.stat().st_size, graph_sized_reads=events)


def populate(path, count):
    db = MiniGrafDb.open(str(path))
    payload = "x" * 600
    for start in range(0, count, 500):
        triples = " ".join(
            f'[:bench/e{i} :payload "{payload}{i}"]' for i in range(start, min(start + 500, count))
        )
        db.execute(f"(transact [{triples}])")
        if (start + 500) % 50000 == 0:
            db.checkpoint()  # stay below 2.0.2's 65,535 pending-fact limit
    db.checkpoint()
    del db


def probe(path):
    os.environ["MINIGRAF_GRAPH_PATH"] = str(path)
    wal = Path(str(path) + ".wal")
    tid = threading.get_native_id()
    rows = []

    def wal_size():
        return wal.stat().st_size if wal.exists() else 0

    def measure(label, fn, *args, **kwargs):
        before_wal = wal_size()
        before = server._thread_rchar(tid)
        if before is None:
            raise RuntimeError("the benchmark requires a readable Linux /proc thread I/O counter")
        started = time.perf_counter()
        result = fn(*args, **kwargs)
        seconds = time.perf_counter() - started
        after = server._thread_rchar(tid)
        rows.append(dict(operation=label, rchar_bytes=after - before, seconds=seconds,
                         wal_shrank=wal_size() < before_wal))
        return result

    size = path.stat().st_size
    db = measure("open", MiniGrafDb.open, str(path))
    ts = "2020-01-01T00:00:00Z"
    entity = ":function/probe-" + uuid.uuid4().hex
    triple = f"[{entity} :modified-in :commit/probe]"
    con = server.fact_index.open_writer(server.fact_index.index_path_for(str(path)))
    try:
        for ident in (server._FRONTIER_LOW_IDENT, server._FRONTIER_HIGH_IDENT):
            if server._frontier_read_bounds(db, ident) is None:
                server._transact(db, f'[[{ident} :lo-hash "{ident}-lo"] [{ident} :hi-hash "{ident}-hi"]]',
                                 ts, index_con=con)
        if server._correction_sweep_through_query(db) is None:
            server._correction_sweep_through_update(db, "first", ts, index_con=con)
        server._transact(db, f"[{triple}]", ts, index_con=con)
        server._lineage_mark_provisional(db, entity, ts, index_con=con)
        db.checkpoint()

        assert measure("modified-in hit", server._point_query_values, db, entity,
                       ":modified-in") == [":commit/probe"]
        assert measure("marker hit", server._lineage_is_provisional, db, entity)
        measure("retract modified-in", server._retract, db, f"[{triple}]", index_con=con)
        assert not measure("modified-in miss", server._point_query_values, db, entity,
                           ":modified-in")
        measure("transact modified-in", server._transact, db, f"[{triple}]", ts, index_con=con)
        measure("confirm", server._lineage_confirm_batch, db, [entity], index_con=con)
        assert not measure("marker miss", server._lineage_is_provisional, db, entity)
        assert server._point_query_values(db, entity, ":modified-in") == [":commit/probe"]

        birth = (f'[[{entity} :ident "{entity}"] [{entity} :entity-type :type/function] '
                 f'[{entity} :description "probe"] [{entity} :introduced-by :commit/probe]]')
        measure("transact rebirth triples", server._transact, db, birth, ts, index_con=con)
        assert server._entity_introduced_by_query(db, entity) == ":commit/probe"
        measure("retract introduced-by", server._retract, db,
                f"[[{entity} :introduced-by :commit/probe]]", index_con=con)
        assert server._entity_introduced_by_query(db, entity) is None

        for ident in (server._FRONTIER_LOW_IDENT, server._FRONTIER_HIGH_IDENT):
            assert measure(ident, server._frontier_read_bounds, db, ident) is not None
        assert measure("read watermark", server._correction_sweep_through_query, db) is not None
        new_hash = uuid.uuid4().hex
        measure("move watermark", server._correction_sweep_through_update,
                db, new_hash, ts, index_con=con)
        assert server._correction_sweep_through_query(db) == new_hash
        # Compare the two production selection paths on the same history.
        # Give the current watermark and next position places between the
        # stored high bounds. A singleton or overlapping region cannot model
        # an interior position, so leave the individual query rows above.
        low = server._frontier_read_bounds(db, server._FRONTIER_LOW_IDENT)
        high = server._frontier_read_bounds(db, server._FRONTIER_HIGH_IDENT)
        hashes = [low[1], high[0], new_hash, "next-probe-position", high[1]]
        if len(set(hashes)) == len(hashes):
            positions = {h: i for i, h in enumerate(hashes)}
            metadata = [(h, ts, "probe", "") for h in hashes]
            planned = measure("select including frontiers", server._correction_sweep_next,
                              db, hashes, metadata, positions, False)
            reused = measure("select in planned region", server._next_in_sweep_region,
                             db, hashes, metadata, positions, planned.region_lo, planned.ceiling_pos)
            assert reused == planned and reused.selected == (hashes[3], ts)

        measure("explicit checkpoint", db.checkpoint)

        # MiniGraf 2.0.2 checkpoints inside the 1,000th write. Compare the same
        # retract with and without that work charged to its execute() call.
        for i in range(999):
            db.execute(f'(transact [[:bench/wal :sample "{i}"]])')
        measure("retract at WAL threshold", server._retract, db, f"[{triple}]", index_con=con)
        assert not server._point_query_values(db, entity, ":modified-in")
    finally:
        con.close()
        del db
    return dict(minigraf=version("minigraf"), graph_bytes=size, calls=rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--snapshot", type=Path, help="closed, checkpointed .graph snapshot")
    source.add_argument("--filler-facts", type=int, default=0, help="number of unrelated facts")
    source.add_argument("--repo", type=Path, help="replay a local Git repository into a fresh graph")
    parser.add_argument("--ref", help="Git revision for --repo (default HEAD)")
    parser.add_argument("--scratch-dir", type=Path)
    args = parser.parse_args()
    if args.filler_facts < 0:
        parser.error("filler-facts must be nonnegative")
    if args.ref and not args.repo:
        parser.error("--ref requires --repo")
    with tempfile.TemporaryDirectory(dir=args.scratch_dir) as temp:
        graph = Path(temp) / "g.graph"
        if args.repo:
            result = replay(args.repo, args.ref or "HEAD", graph)
        else:
            if args.snapshot:
                wal = Path(str(args.snapshot) + ".wal")
                if wal.exists() and wal.stat().st_size:
                    parser.error("snapshot has an outstanding WAL; supply a checkpointed copy")
                shutil.copyfile(args.snapshot, graph)
            else:
                populate(graph, args.filler_facts)
            result = probe(graph)
        print(json.dumps(result, indent=2))
