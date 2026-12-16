"""Exercise #401 through MCP and separate Claude Code hook processes."""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

import install
import mcp_server as server
import uninstall

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def graph(monkeypatch):
    server._reset_db_state()
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "one")
    yield
    server._reset_db_state()


async def call(name, **kwargs):
    result = (await server.call_tool(name, kwargs))[0].text
    if name == "memory_prepare_turn":
        return result
    return json.loads(result)


async def test_trace_uses_real_ranking_and_exact_rendered_subset(monkeypatch):
    monkeypatch.setenv("MINIGRAF_PREPARE_MAX_ENTITIES", "1")
    await call(
        "minigraf_transact",
        reason="seed",
        session_id="seed",
        facts=(
            '[[:decision/cache :description "fast cache"] '
            '[:constraint/cache :description "cache on disk"]]'
        ),
    )
    block = await call("memory_prepare_turn", user_message="the cache?")
    trace = await call("memory_trace", turn=1)
    assert trace["session_id"] == "one"
    assert trace["terms"] == ["cache"]
    assert len(trace["retrieved"]) >= 2
    assert all(f["score"] < 0 and f["bm25"] < 0 for f in trace["retrieved"])
    (fact,) = trace["injected"]
    assert fact["attribute"] == ":description"
    assert fact["entity"] in block and fact["value"] in block
    await call("memory_finalize_turn", conversation_delta=f"User: {fact['value']}\nAssistant: ok")
    assert (await call("memory_trace", turn=1))["referenced"] == []
    await call("memory_prepare_turn", user_message="cache")
    await call(
        "memory_finalize_turn", conversation_delta="User: ok\nAgent: " + fact["value"].upper()
    )
    assert (await call("memory_stats", turn=2)) == (await call("memory_trace", turn=2))
    stats = await call("memory_stats")
    assert stats["turns"] == stats["turns_with_injection"] == 2
    assert (stats["injected"], stats["referenced"], stats["used_rate"]) == (2, 1, 0.5)
    assert stats["top_entities"] == {fact["entity"]: 1}
    assert stats["avg_prepare_ms"] >= 0 and stats["avg_finalize_ms"] >= 0
    assert stats["graph"]["entities"] == 2 and stats["graph"]["facts"] >= 2


async def test_provenance_retractions_and_session_isolation(monkeypatch):
    await call("memory_prepare_turn", user_message="anything")
    await call("memory_prepare_turn", user_message="another", session_id="two")
    await call("memory_finalize_turn", conversation_delta="We chose Redis.")
    monkeypatch.setenv("MINIGRAF_EXTRACTION_STRATEGY", "llm")
    monkeypatch.setenv("MINIGRAF_LLM_MODEL", "test-model")
    monkeypatch.setattr(
        server,
        "_call_llm",
        lambda *_: (
            '[[:dependency/python :description "Python"] [:decision/bad :unknown "invalid"]]'
        ),
    )
    await call("memory_finalize_turn", session_id="two", conversation_delta="second")
    await call(
        "minigraf_retract",
        session_id="two",
        mode="correct",
        reason="mistake",
        facts='[[:decision/redis :description "Redis"]]',
    )
    stats = await call("memory_stats")
    assert stats["turns"] == stats["stored"] == 1
    assert stats["retracted"] == stats["used_rate"] == 0
    totals = await call("memory_stats", all=True)
    assert totals["turns"] == 2 and totals["retracted"] == 1
    assert totals["by_source"]["agent"]["retracted"] == 1
    assert totals["by_source"]["llm"]["stored"] == 1
    assert totals["by_source"]["heuristic"]["stored"] == 1
    summary = await call("memory_summarize")
    assert [f["value"] for f in summary["current"]] == ["Python"]
    assert summary["recent_retractions"][0]["value"] == "Redis"
    write = summary["recent_writes"][0]
    assert (write["source"], write["model"], write["session_id"], write["turn"]) == (
        "llm",
        "test-model",
        "two",
        1,
    )
    assert (await call("memory_trace", session_id="two", turn=1))["stored"] == [write]
    assert not (await call("memory_trace", turn=999))["ok"]


def hook(script, level="summary", **payload):
    result = subprocess.run(
        [sys.executable, str(ROOT / "hooks" / (script + "_hook.py"))],
        input=json.dumps({"session_id": "one", **payload}),
        text=True,
        env=dict(os.environ, MINIGRAF_MEMORY_STATUS=level),
        capture_output=True,
        check=True,
        timeout=30,
    )
    return json.loads(result.stdout)


async def test_claude_hook_transcript_tool_use_and_report(tmp_path):
    await call(
        "minigraf_transact",
        session_id="seed",
        reason="seed",
        facts='[[:decision/db :description "Use Postgres"]]',
    )
    out = hook("prepare", "full", prompt="Postgres")
    assert ":decision/db" in out["systemMessage"]
    assert "Use Postgres" in out["hookSpecificOutput"]["additionalContext"]
    transcript = tmp_path / "claude.jsonl"
    transcript.write_text(
        "\n".join(
            json.dumps({"type": role, "message": {"role": role, "content": content}})
            for role, content in [
                ("user", "We chose Previous"),
                ("assistant", "Earlier."),
                ("user", "We chose Valkey"),
                ("assistant", [{"type": "tool_use", "input": {"query": ":decision/db"}}]),
                ("user", [{"type": "tool_result", "content": "we chose Never"}]),
                ("assistant", [{"type": "text", "text": "Okay."}]),
            ]
        )
    )
    stop = hook("finalize", "full", transcript_path=str(transcript))
    assert ":decision/valkey" in stop["systemMessage"]
    assert "heuristic" in stop["systemMessage"]
    trace = await call("memory_trace", turn=1)
    assert trace["referenced"] == trace["injected"]
    assert [f["value"] for f in trace["stored"]] == ["Valkey"]
    report = hook("session_end")
    assert "1 injected, 1 referenced, 1 stored" in report["terminalSequence"]
    assert hook("session_end", "off") == {}
    silent = hook("prepare", "off", prompt="Valkey")
    assert "systemMessage" not in silent and "hookSpecificOutput" in silent
    assert (await call("memory_stats"))["turns"] == 2


def test_installer_registers_session_report_and_plugin_commands(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    for _ in range(2):
        assert install.setup_claude_settings(str(tmp_path))
    settings = tmp_path / ".claude/settings.local.json"
    entries = json.loads(settings.read_text())["hooks"]["SessionEnd"]
    assert len(entries) == 1 and "session_end_hook.py" in entries[0]["hooks"][0]["command"]
    stub = Path(install._build_plugin_stub())
    assert "memory_stats" in (stub / "commands/stats.md").read_text()
    assert "memory_summarize" in (stub / "commands/summarize.md").read_text()
    uninstall.remove_project_settings_local_json(str(tmp_path))
    assert not json.loads(settings.read_text())["hooks"].get("SessionEnd")


async def test_provenance_survives_drain_and_replay(monkeypatch):
    import socket
    import hook_spool

    graph = os.environ["MINIGRAF_GRAPH_PATH"]
    await call("memory_prepare_turn", user_message="db")
    monkeypatch.setattr(server, "_hook_lease_deadline", 1.0)
    hint = Path(server._owner_hint_path(graph))
    hint.write_text(
        json.dumps({"pid": os.getpid() + 1, "host": socket.gethostname(), "purpose": "ingestion"})
    )
    result = await call("memory_finalize_turn", conversation_delta="We chose SQLite.")
    assert result["queued"] == 1
    assert (await call("memory_trace", turn=1))["stored"] == []
    [(record_path, _)] = list(hook_spool.pending(graph))
    contents = Path(record_path).read_bytes()
    hint.unlink()
    with server.db_lease() as db:
        assert server._drain_hook_spool(db)["facts"] == 1
        Path(record_path).write_bytes(contents)
        assert server._drain_hook_spool(db)["facts"] == 1
    del db
    (stored,) = (await call("memory_trace", turn=1))["stored"]
    assert stored["source"] == "heuristic" and stored["model"] is None
    await call("memory_prepare_turn", user_message="SQLite", session_id="next")
    (injected,) = (await call("memory_trace", session_id="next", turn=1))["injected"]
    assert injected["provenance"] == {
        "source": "heuristic",
        "model": None,
        "session_id": "one",
        "turn": 1,
    }


async def test_trace_failure_cannot_lose_context_or_writes():
    Path(os.environ["MINIGRAF_GRAPH_PATH"] + ".trace.sqlite3").mkdir()
    result = await call("memory_finalize_turn", conversation_delta="We chose MariaDB.")
    assert result["stored_count"] == 1
    assert "MariaDB" in await call("memory_prepare_turn", user_message="MariaDB")
    assert not (await call("memory_trace", turn=1))["ok"]


async def test_llm_fallback_provenance_and_summary_topic(monkeypatch):
    monkeypatch.setenv("MINIGRAF_EXTRACTION_STRATEGY", "llm")

    def fail(*_):
        raise RuntimeError("provider unavailable")

    monkeypatch.setattr(server, "_call_llm", fail)
    await call("memory_finalize_turn", conversation_delta="We chose Redis. I prefer SQLite.")
    summary = await call("memory_summarize", topic="sqlite")
    (fact,) = summary["current"]
    assert fact["value"] == "SQLite"
    (write,) = summary["recent_writes"]
    assert write["source"] == "heuristic" and write["model"] is None
    assert (await call("memory_stats"))["by_source"]["heuristic"]["stored"] == 2


async def test_agent_sampling_model_and_explicit_tool_inputs(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    sampling = AsyncMock(
        return_value=SimpleNamespace(
            model="sampled-model",
            content=SimpleNamespace(text='[[:decision/db :description "use a local database"]]'),
        )
    )
    monkeypatch.setattr(
        server,
        "_server_ref",
        SimpleNamespace(
            request_context=SimpleNamespace(session=SimpleNamespace(create_message=sampling))
        ),
    )
    monkeypatch.setenv("MINIGRAF_EXTRACTION_STRATEGY", "agent")
    await call("memory_finalize_turn", conversation_delta="We chose a local database.")
    (write,) = (await call("memory_trace", turn=1))["stored"]
    assert (write["model"], write["source"]) == ("sampled-model", "agent")
    await call("memory_prepare_turn", user_message="database")
    monkeypatch.setenv("MINIGRAF_EXTRACTION_STRATEGY", "heuristic")
    await call(
        "memory_finalize_turn",
        conversation_delta="User: database",
        assistant_response="OK",
        tool_calls="[:decision/db :description ?d]",
    )
    assert (await call("memory_stats"))["referenced"] == 1


async def test_closed_fact_keeps_provenance_in_history_only():
    fact = '[[:decision/db :description "Use Postgres"]]'
    await call("minigraf_transact", reason="seed", facts=fact, valid_at="2020-01-01")
    await call("memory_prepare_turn", user_message="Postgres")
    await call("minigraf_retract", reason="changed", facts=fact, valid_at="2022-01-01")
    assert not (await call("memory_summarize"))["current"]
    await call("memory_prepare_turn", user_message="Postgres")
    trace = await call("memory_trace", turn=2)
    (historical,) = trace["injected"]
    assert historical["valid_to"].startswith("2022-01-01")
    assert historical["provenance"]["source"] == "agent"
    assert "was valid" in trace["context"]
    assert trace["context"] != (await call("memory_trace", turn=1))["context"]
