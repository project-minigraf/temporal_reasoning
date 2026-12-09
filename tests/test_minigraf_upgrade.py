"""Exercise the server's normal writable open on a graph checkpointed by MiniGraf 2.0.2."""

import gzip
import json
from pathlib import Path

import mcp_server


def test_v2_graph_migrates_and_reopens(tmp_path, monkeypatch):
    # Transactions in the frozen v7 fixture: assert "old", retract it, assert
    # "current", then assert "bounded" for calendar 2020 and again for calendar 2022.
    fixture = Path(__file__).parent / "fixtures" / "minigraf-2.0.2.graph.gz"
    graph = tmp_path / "memory.graph"
    graph.write_bytes(gzip.decompress(fixture.read_bytes()))
    assert graph.read_bytes()[:8] == b"MGRF\x07\x00\x00\x00"
    monkeypatch.setattr(mcp_server, "_lease_manager", mcp_server._DbLeaseManager())
    mcp_server.open_db(str(graph))

    queries = {
        ":where [:decision/test :description ?v]": [["current"]],
        ":as-of 1 :where [:decision/test :description ?v]": [["old"]],
        ":as-of 2 :where [:decision/test :description ?v]": [],
        ':as-of 4 :valid-at "2020-05-01" :where [:decision/test :alias ?v]': [["bounded"]],
        ':valid-at "2020-05-01" :where [:decision/test :alias ?v]': [],
        ':valid-at "2022-05-01" :where [:decision/test :alias ?v]': [["bounded"]],
        ':valid-at "2021-05-01T00:00:00Z" :where [:decision/test :alias ?v]': [],
    }
    with mcp_server.db_lease() as db:
        for clauses, expected in queries.items():
            assert json.loads(db.execute(f"(query [:find ?v {clauses}])"))["results"] == expected
        db.execute('(transact [[:decision/test :rationale "written after migration"]])')

    assert graph.read_bytes()[:8] == b"MGRF\x08\x00\x00\x00"
    queries[":where [:decision/test :rationale ?v]"] = [["written after migration"]]
    with mcp_server.db_lease() as db:
        for clauses, expected in queries.items():
            assert json.loads(db.execute(f"(query [:find ?v {clauses}])"))["results"] == expected
