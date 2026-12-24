"""#406. Exercise both write paths, git, the graph and its independent witness."""

import os
import subprocess

import pytest

import fact_index
import mcp_server as server
from evals.at_scale.fact_audit import audit_graph_against_index
from tests.test_mcp_server import execute_spy


@pytest.fixture(autouse=True)
def graph(tmp_path, monkeypatch):
    server._reset_db_state()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for name in ("CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID"):
        monkeypatch.delenv(name, raising=False)
    yield
    server._reset_db_state()


def git(*args):
    subprocess.run(["git", *args], check=True, capture_output=True)


@pytest.fixture
def repo():
    git("init", "-b", "experiment/nectarine")
    git("config", "user.name", 'A "Pomegranate" B')
    git("config", "user.email", "test@example.org")
    git("commit", "--allow-empty", "-m", "init")


def attributes(entity):
    result = server.handle_minigraf_query(f"[:find ?a ?v :where [{entity} ?a ?v]]")
    assert result["ok"], result
    return {tuple(row) for row in result["results"]}


def check_index():
    path = fact_index.index_path_for(server._graph_path_current())
    audit = audit_graph_against_index(path)
    assert audit["audit_error"] is None and audit["graph_facts"] > 0
    assert audit["divergence"] == 0, audit


async def test_sources_are_atomic_auditable_and_search_invisible(repo):
    entities = [":constraint/db", ":preference/ui", ":dependency/lib"]
    facts = " ".join(
        f'[{e} :description "cobalt"] [{e} :entity-type :type/{e.split("/")[0][1:]}]'
        for e in entities
    )
    with execute_spy() as calls:
        assert server.handle_minigraf_transact(
            f'[{facts} [:module/util :description "utilities"]]', "test", session_id="papaya"
        )["ok"]
        result = await server.handle_memory_finalize_turn("We chose Redis.", 'kiwi"\\id')
        assert result["stored_count"] == 1
    for description, source in [("cobalt", "explicit"), ("Redis", "auto-memory")]:
        (write,) = [c for c in calls if c.startswith("(transact") and f'"{description}"' in c]
        assert f":source :source/{source}" in write
    audit = server.handle_minigraf_audit()
    assert audit["audited"] == 4 and not audit["violations"] and not audit["skipped"], audit
    common = {(":branch", "experiment/nectarine"), (":asserted-by", 'A "Pomegranate" B')}
    for entity in entities:
        assert common | {(":source", ":source/explicit"), (":session", "papaya")} <= attributes(
            entity
        )
    assert common | {(":source", ":source/auto-memory"), (":session", 'kiwi"\\id')} <= attributes(
        ":decision/redis"
    )
    assert attributes(":module/util") == {(":description", "utilities")}
    check_index()
    for term in ("nectarine", "pomegranate", "kiwi", "papaya", "explicit", "auto-memory"):
        assert server.handle_memory_prepare_turn(term) == ""
        assert not server.handle_memory_summarize(topic=term)["current"]
    assert "Redis" in server.handle_memory_prepare_turn("Redis")
    assert len(server.handle_memory_summarize()["current"]) == 4


async def test_absent_metadata_is_unknown_and_host_session_is_used(monkeypatch):
    assert server.handle_minigraf_transact('[[:decision/a :description "a"]]', "test")["ok"]
    assert attributes(":decision/a") == {
        (":description", "a"),
        (":ident", ":decision/a"),
        (":source", ":source/explicit"),
    }
    await server.handle_memory_finalize_turn("We chose Redis.")
    assert not any(a == ":session" for a, _ in attributes(":decision/redis"))
    monkeypatch.setenv("CODEX_THREAD_ID", "thread")
    assert server.handle_minigraf_transact('[[:decision/b :description "b"]]', "test")["ok"]
    assert (":session", "thread") in attributes(":decision/b")


def test_distinct_provenance_keeps_first_valid_time_and_handles_detached_head(repo):
    def write(day, session):
        return server.handle_minigraf_transact(
            f'[[:decision/db :description "choice {day}"]]',
            "test",
            f"2024-01-0{day}",
            session_id=session,
        )

    assert write(1, "session-one")["ok"]
    git("switch", "-c", "second")
    assert write(2, "session-two")["ok"]
    git("switch", "--detach")
    assert write(3, "session-two")["ok"]
    attrs = attributes(":decision/db")
    assert {v for a, v in attrs if a == ":branch"} == {"experiment/nectarine", "second"}
    assert {v for a, v in attrs if a == ":session"} == {"session-one", "session-two"}
    result = server.handle_minigraf_query(
        '[:find ?v :valid-at "2024-01-01" :where [:decision/db :source ?v]]'
    )
    assert result["results"] == [[":source/explicit"]]
    check_index()


def test_spooled_metadata_comes_from_extraction(repo, monkeypatch):
    facts = server.heuristic_extract("We chose Redis.")
    with monkeypatch.context() as patch:
        patch.setattr(server, "_spool_target", server._graph_path_current())
        assert (
            server._transact_extracted_facts(
                facts, origin={"session_id": "original", "source": "heuristic"}
            )
            == 1
        )
    git("switch", "-c", "after")
    git("config", "user.name", "New Name")
    with server.db_lease() as db:
        assert server._drain_hook_spool(db)["facts"] == 1
    del db
    attrs = attributes(":decision/redis")
    assert {v for a, v in attrs if a == ":branch"} == {"experiment/nectarine"}
    assert (":asserted-by", 'A "Pomegranate" B') in attrs
    assert (":session", "original") in attrs
    check_index()


def test_discount_precedes_limit_and_leaves_unknown_and_mixed_sources_neutral(monkeypatch):
    with server.db_lease() as db:
        for name, sources in [
            ("auto", ["auto-memory"]),
            ("old", []),
            ("mixed", ["auto-memory", "explicit"]),
            ("new", ["explicit"]),
        ]:
            e = f":decision/{name}"
            metadata = " ".join(f"[{e} :source :source/{src}]" for src in sources)
            server._transact(
                db, f'[[{e} :description "cobalt"] [{e} :ident "{e}"] {metadata}]', "2024-01-01"
            )
    del db
    monkeypatch.setenv("MINIGRAF_AUTO_MEMORY_DISCOUNT", "0.8")
    details = {}
    server.handle_memory_prepare_turn("cobalt", details=details)
    rows = details["retrieved"]
    assert {r["entity"]: r["score"] / r["bm25"] for r in rows} == pytest.approx(
        {":decision/old": 2, ":decision/new": 2, ":decision/mixed": 2, ":decision/auto": 1.6}
    )
    monkeypatch.setenv("MINIGRAF_PREPARE_SCAN_LIMIT", "3")
    assert ":decision/auto" not in server.handle_memory_prepare_turn("cobalt")
    check_index()


def test_unlabelled_hook_does_not_persist_a_process_id():
    import json
    from pathlib import Path
    import sys

    script = Path(__file__).resolve().parents[1] / "hooks" / "finalize_hook.py"
    subprocess.run(
        [sys.executable, str(script)],
        input=json.dumps({"last_assistant_message": "We chose Redis."}),
        text=True,
        capture_output=True,
        check=True,
        timeout=30,
    )
    attrs = attributes(":decision/redis")
    assert (":source", ":source/auto-memory") in attrs
    assert not any(a == ":session" for a, _ in attrs)


def test_audit_retracts_keyword_source_together_with_a_violator(repo):
    facts = '[[:decision/db :description "cobalt"] [:decision/db :entity-type :type/decision]]'
    assert server.handle_minigraf_transact(facts, "seed")["ok"]
    with server.db_lease() as db:
        server._transact(db, '[[:decision/db :bogus "bad"]]', "2024-01-01")
    del db
    assert server.handle_minigraf_audit()["retracted"] == 1
    assert not attributes(":decision/db")


def test_direct_extraction_and_uuid_update_share_one_memory_entity(repo):
    facts = server.heuristic_extract("We chose Redis.")
    with server.db_lease() as db:
        assert server._apply_extracted_facts(db, facts, "2024-01-01") == 1
    del db
    assert (":branch", "experiment/nectarine") in attributes(":decision/redis")
    [[uid]] = server.handle_minigraf_query('[:find ?e :where [?e :ident ":decision/redis"]]')[
        "results"
    ]
    assert server.handle_minigraf_transact(
        f'[[#uuid "{uid}" :description "new choice"]]',
        "update",
        session_id="second",
    )["ok"]
    attrs = attributes(":decision/redis")
    assert {v for a, v in attrs if a == ":source"} == {":source/auto-memory", ":source/explicit"}
    assert (":session", "second") in attrs
    check_index()


def test_invalid_discount_is_neutral(monkeypatch):
    assert server._transact_extracted_facts(server.heuristic_extract("We chose Redis.")) == 1
    for bad in ("typo", "nan", "-1", "2"):
        monkeypatch.setenv("MINIGRAF_AUTO_MEMORY_DISCOUNT", bad)
        details = {}
        assert "Redis" in server.handle_memory_prepare_turn("Redis", details=details)
        assert all(r["score"] == 2 * r["bm25"] for r in details["retrieved"])


def test_provenance_is_server_managed():
    facts = '[[:decision/db :description "Redis"] [:decision/db :source :source/auto-memory]]'
    result = server.handle_minigraf_transact(facts, "test")
    assert not result["ok"] and ":source" in result["error"]
    assert not attributes(":decision/db")
    extracted = server._parse_transact_facts(
        '[[:decision/db :description "Redis"] [:decision/db :branch "made-up"]]'
    )
    assert server._transact_extracted_facts(extracted) == 0
    assert not attributes(":decision/db")


def test_legacy_queue_preserves_known_session_without_guessing_git(repo):
    import hook_spool

    facts = server.heuristic_extract("We chose Redis.")
    facts[0]["origin"] = {"session_id": "previous", "source": "heuristic"}
    hook_spool.write_record(server._graph_path_current(), facts, "2024-01-01")
    with server.db_lease() as db:
        assert server._drain_hook_spool(db)["facts"] == 1
    del db
    attrs = attributes(":decision/redis")
    assert (":session", "previous") in attrs
    assert not any(a in (":branch", ":asserted-by") for a, _ in attrs)


def test_provenance_does_not_shift_neutral_lexical_scores(repo, tmp_path):
    """#406 review: search must rank against the ordinary-fact corpus alone."""
    facts = (
        '[[:decision/cobalt :description "cobalt"] [:decision/two :description "amber"]'
        ' [:constraint/other :description "unrelated"]]'
    )
    assert server.handle_minigraf_transact(facts, "test", session_id="papaya")["ok"]
    path = fact_index.index_path_for(server._graph_path_current())
    con = fact_index.open_reader(path)
    try:
        rows = con.execute(
            "SELECT entity, attribute, value, nullif(valid_from, ''), nullif(valid_to, '') "
            "FROM facts_dedup"
        ).fetchall()
    finally:
        con.close()
    ordinary = [r for r in rows if r[1] not in fact_index.PROVENANCE_ATTRIBUTES]
    assert len(ordinary) < len(rows)
    baseline = str(tmp_path / "ordinary.fts.sqlite3")
    fact_index.rebuild_index(baseline, ordinary)

    def ranked(index):
        return fact_index.ranked_facts(index, "cobalt amber", 10, 2.0, 0.5, memory_only=True)

    # The live corpus also holds :ident rows, so the order differs from the
    # three-row index case in test_fact_index. Only equality with the
    # ordinary-fact corpus is asserted here.
    live = ranked(path)
    assert {":decision/cobalt", ":decision/two"} <= {r[0] for r in live}
    assert live == ranked(baseline)
    check_index()
