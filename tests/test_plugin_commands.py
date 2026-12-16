"""#402 — installed command contracts and their MCP behavior on real storage."""

import asyncio
import json
from pathlib import Path
import subprocess

import pytest

import fact_index
import install
import mcp_server as server


@pytest.mark.parametrize(
    "name,tools",
    [
        ("ingest", ("minigraf_ingest_status", "minigraf_ingest_git")),
        ("audit", ("minigraf_audit",)),
        ("remember", ("minigraf_transact",)),
        ("forget", ("minigraf_retract",)),
        ("stats", ("memory_stats",)),
        ("summarize", ("memory_summarize",)),
    ],
)
def test_installed_commands(tmp_path, monkeypatch, name, tools):
    monkeypatch.setenv("HOME", str(tmp_path))
    command = Path(install._build_plugin_stub()) / "commands" / f"{name}.md"
    assert command.is_file()
    prompt = command.read_text()
    assert "disable-model-invocation: true" in prompt
    assert "$ARGUMENTS" in prompt and "--raw" in prompt
    if name in {"ingest", "audit", "remember", "forget"}:
        assert "confirm" in prompt.lower()
    for tool in tools:
        assert tool in prompt


def test_counts_include_history_and_exclude_maintenance_and_memory(tmp_path):
    con = fact_index.open_writer(str(tmp_path / "facts.sqlite3"))
    try:
        fact_index.insert_facts(
            con,
            [
                (":module/old", ":description", "old", "2020-01-01", "2020-02-01"),
                (":module/old", ":path", "old.py", "2020-01-01", "2020-02-01"),
                (":tag/v1", ":description", "v1", "2020-01-01", None),
                (":decision/cache", ":description", "cache", "2020-01-01", None),
                (":lineage/module-old", ":description", "marker", "2020-01-01", None),
                (":ingestion/watermark", ":description", "mark", "2020-01-01", None),
            ],
        )
        assert fact_index.ingestion_counts(con) == (2, 3)
    finally:
        con.close()
    assert fact_index.ingestion_counts(con) is None
    assert fact_index.ingestion_counts(None) is None


async def call(name, **kwargs):
    return json.loads((await server.call_tool(name, kwargs))[0].text)


@pytest.fixture
def graph(monkeypatch):
    server._reset_db_state()
    monkeypatch.setattr(server, "_ingest_task", None)
    monkeypatch.setattr(server, "_ingest_progress", {"status": "idle"})
    monkeypatch.setattr(server, "_shutdown_requested", asyncio.Event())
    yield
    server._reset_db_state()


async def test_audit_previews_current_violations_and_only_retracts_approved_entities(graph):
    def seed(ident):
        with server.db_lease() as db:
            db.execute(
                f"(transact {{}} [[{ident} :entity-type :type/decision] "
                f'[{ident} :ident "{ident}"] [{ident} :rationale "missing description"]])'
            )

    seed(":decision/first")
    preview = await call("minigraf_audit", dry_run=True)
    assert [v["entity"] for v in preview["violations"]] == [":decision/first"]
    assert preview["retracted"] == 0
    seed(":decision/later")
    query = "[:find ?i :where [?e :ident ?i] [?e :rationale ?r]]"
    assert len((await call("minigraf_query", datalog=query))["results"]) == 2
    fixed = await call("minigraf_audit", entities=[":decision/first"])
    assert fixed["retracted"] == 1
    assert (await call("minigraf_query", datalog=query))["results"] == [[":decision/later"]]


@pytest.fixture
def repo(graph, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MINIGRAF_INGEST_WORKERS", "1")
    monkeypatch.setenv("MINIGRAF_INGEST_IGNORE", "deps/, *.gen")
    (tmp_path / ".temporalignore").write_text("# local\ngenerated/\n")
    (tmp_path / "sample.py").write_text("def hello(): pass\n")
    (tmp_path / "generated").mkdir()
    (tmp_path / "generated/skip.py").write_text("def skip(): pass\n")
    for args in [
        ["init"],
        ["add", "."],
        ["-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-m", "seed"],
    ]:
        subprocess.run(["git", *args], check=True, capture_output=True)
    return tmp_path


async def test_ingest_preview_is_read_only_and_uses_actual_config(repo):
    try:
        preview = await call("minigraf_ingest_git", action="preview")
        assert server._ingest_task is None
        assert preview["repo_path"] == str(repo)
        assert preview["branch"] == "master"
        assert preview["ignore_patterns"] == [
            *server._DEFAULT_IGNORE_PATTERNS,
            "deps/",
            "*.gen",
            "generated/",
        ]
        assert not (repo / "default.graph").exists()
        assert server._ingest_progress["status"] == "idle"
    finally:
        if server._ingest_task:
            await server._ingest_task


async def test_ingest_progress_and_summary_are_per_run(repo):
    await call("minigraf_transact", facts='[[:decision/test :description "seed"]]', reason="seed")
    for first_run in (True, False):
        started = await call("minigraf_ingest_git")
        assert started["ok"]
        try:
            status = await call("minigraf_ingest_status")
            assert status["status"] in ("starting", "running")
            assert status["elapsed_seconds"] >= 0
        finally:
            await server._ingest_task
        final = await call("minigraf_ingest_status")
        assert final["status"] == "complete", final
        assert final["this_run"]["written"] == int(first_run)
        assert final["elapsed_seconds"] >= status["elapsed_seconds"]
        assert (await call("minigraf_ingest_status"))["elapsed_seconds"] == final["elapsed_seconds"]
        if first_run:
            # Only the commit, sample module and hello function. No memory or bookkeeping.
            assert final["entities_added"] == 3
            assert final["facts_added"] > 3
        else:
            assert final["entities_added"] == final["facts_added"] == 0


async def test_stop_does_not_shut_down_server_and_resume_finishes(repo):
    assert (await call("minigraf_ingest_git"))["ok"]
    stopped = await call("minigraf_ingest_git", action="stop")
    await server._ingest_task
    assert stopped["ok"]
    assert (await call("minigraf_ingest_status"))["status"] == "stopped"
    assert not server._shutdown_requested.is_set()
    assert not (await call("minigraf_ingest_git", action="stop"))["ok"]
    assert (await call("minigraf_ingest_git"))["ok"]
    await server._ingest_task
    final = await call("minigraf_ingest_status")
    assert final["status"] == "complete" and final["total_ingested"] == 1
