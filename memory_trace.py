"""Local turn history, independent of the rebuildable FTS index and graph leases.

Only derived search terms, fact data and timings are persisted. The assistant's
response and tool inputs are used transiently for reference matching.
"""

import contextlib
import json
import os
import re
import sqlite3
import sys
import time
import uuid
from collections import Counter

_PROCESS_SESSION = uuid.uuid4().hex


def host_session(explicit=None):
    """Only a supplied or host-provided ID belongs in the durable graph."""
    return explicit or os.getenv("CLAUDE_CODE_SESSION_ID") or os.getenv("CODEX_THREAD_ID")


def session_id(explicit=None):
    return host_session(explicit) or _PROCESS_SESSION


@contextlib.contextmanager
def connection(graph):
    path = str(graph) + ".trace.sqlite3"
    # Restrict a newly created trace even if the project directory is shared.
    os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
    with contextlib.closing(sqlite3.connect(path, timeout=0.25)) as db, db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE IF NOT EXISTS turns (
                session_id TEXT, turn INTEGER, created TEXT DEFAULT CURRENT_TIMESTAMP,
                details TEXT DEFAULT '{}', injected INTEGER DEFAULT 0,
                referenced TEXT DEFAULT '[]', reference_count INTEGER DEFAULT 0,
                prepare_ms REAL, finalize_ms REAL,
                PRIMARY KEY(session_id, turn)
            );
            CREATE TABLE IF NOT EXISTS changes (
                event_id TEXT UNIQUE, session_id TEXT, turn INTEGER, action TEXT,
                entity TEXT, attribute TEXT, value TEXT, source TEXT, model TEXT, valid_from TEXT,
                created TEXT DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS by_fact ON changes(entity, attribute, julianday(valid_from));
            CREATE INDEX IF NOT EXISTS by_turn ON changes(session_id, turn);
        """)
        yield db


def best_effort(operation, *args):
    """A broken or busy trace must never hide context or invalidate a graph write."""
    try:
        return operation(*args)
    except Exception as exc:
        print(f"[memory_trace] {operation.__name__} failed: {exc}", file=sys.stderr)
        return None


def _latest(db, session):
    return db.execute(
        "SELECT coalesce(max(turn),0) FROM turns WHERE session_id=?", (session,)
    ).fetchone()[0]


def prepare(graph, session, details, started):
    with connection(graph) as db:
        db.execute("BEGIN IMMEDIATE")
        # Snapshot provenance now. A later reassertion must never change
        # what an earlier trace says was injected. Compare instants since
        # index backfill expands date-only values to UTC midnight.
        for fact in details["retrieved"]:
            origin = db.execute(
                """
                SELECT source,model,session_id,turn FROM changes
                WHERE entity=? AND attribute=? AND value=?
                  AND julianday(valid_from)=julianday(?) AND action='stored'
                ORDER BY rowid DESC LIMIT 1""",
                (fact["entity"], fact["attribute"], fact["value"], fact["valid_from"]),
            ).fetchone()
            if origin:
                fact["provenance"] = dict(origin)
        turn = _latest(db, session) + 1
        db.execute(
            """INSERT INTO turns(session_id,turn,details,injected,prepare_ms)
                      VALUES(?,?,?,?,?)""",
            (
                session,
                turn,
                json.dumps(details),
                len(details["injected"]),
                (time.perf_counter() - started) * 1000,
            ),
        )
        return turn


def begin_finalize(graph, session):
    """Pin the turn before slow extraction, including when prepare was skipped."""
    with connection(graph) as db:
        db.execute("BEGIN IMMEDIATE")
        turn = _latest(db, session)
        if (
            not turn
            or db.execute(
                "SELECT finalize_ms FROM turns WHERE session_id=? AND turn=?", (session, turn)
            ).fetchone()[0]
            is not None
        ):
            turn += 1
            db.execute("INSERT INTO turns(session_id,turn) VALUES(?,?)", (session, turn))
        return turn


def record(graph, action, facts, origin):
    """Log successful writes. Stable event IDs make spool replay idempotent."""
    if not facts:
        return
    session = origin["session_id"]
    with connection(graph) as db:
        turn = origin.get("turn") or _latest(db, session)
        db.executemany(
            """
            INSERT OR IGNORE INTO changes
            (event_id,session_id,turn,action,entity,attribute,value,source,model,valid_from)
            VALUES (?,?,?,?,?,?,?,?,?,?)""",
            [
                (
                    fact.get("event_id"),
                    session,
                    turn,
                    action,
                    fact["entity"],
                    fact["attribute"],
                    fact["value"],
                    origin["source"],
                    origin.get("model"),
                    fact.get("valid_from"),
                )
                for fact in facts
            ],
        )


def _mentioned(fact, text):
    ident = re.escape(fact["entity"])
    if re.search(r"(?<![\w/-])" + ident + r"(?![\w/-])", text, re.I):
        return True
    value = fact["value"].strip()
    return bool(value and re.search(r"(?<!\w)" + re.escape(value) + r"(?!\w)", text, re.I))


def finalize(graph, session, turn, response, started):
    with connection(graph) as db:
        row = db.execute(
            "SELECT details FROM turns WHERE session_id=? AND turn=?", (session, turn)
        ).fetchone()
        injected = json.loads(row[0]).get("injected", [])
        used = [f for f in injected if _mentioned(f, response)]
        db.execute(
            "UPDATE turns SET referenced=?,reference_count=?,finalize_ms=? WHERE session_id=? AND turn=?",
            (json.dumps(used), len(used), (time.perf_counter() - started) * 1000, session, turn),
        )
        return len(used)


def _changes(db, where, params):
    return [
        dict(r)
        for r in db.execute(
            "SELECT session_id,turn,entity,attribute,value,source,model,created,valid_from FROM changes WHERE "
            + where,
            params,
        )
    ]


def trace(graph, session, turn):
    with connection(graph) as db:
        row = db.execute(
            "SELECT * FROM turns WHERE session_id=? AND turn=?", (session, turn)
        ).fetchone()
        if row is None:
            return {"ok": False, "error": f"No trace for turn {turn} in session {session}"}
        result = dict(row)
        result.update(json.loads(result.pop("details")))
        for field in ("terms", "retrieved", "injected"):
            result[field] = result.get(field) or []
        result["referenced"] = json.loads(row["referenced"])
        for action in ("stored", "retracted"):
            result[action] = _changes(
                db, "session_id=? AND turn=? AND action=? ORDER BY rowid", (session, turn, action)
            )
        return {"ok": True, **result}


def recent(graph, limit, topic):
    with connection(graph) as db:
        return {
            label: _changes(
                db,
                """action=? AND
                (instr(lower(entity),lower(?)) OR instr(lower(value),lower(?)))
                ORDER BY rowid DESC LIMIT ?""",
                (action, topic, topic, limit),
            )
            for label, action in (("recent_writes", "stored"), ("recent_retractions", "retracted"))
        }


def session_totals(graph, session):
    """Hook reports need only counts. Avoid decoding every prior turn."""
    with connection(graph) as db:
        return dict(
            db.execute(
                """
            SELECT count(*) AS turns, coalesce(sum(injected),0) AS injected,
                   coalesce(sum(reference_count),0) AS referenced,
                   (SELECT count(*) FROM changes WHERE session_id=? AND action='stored') AS stored,
                   (SELECT count(*) FROM changes WHERE session_id=? AND action='retracted') AS retracted
            FROM turns WHERE session_id=?""",
                (session, session, session),
            ).fetchone()
        )


def stats(graph, session):
    where = "" if session is None else " WHERE session_id=?"
    params = () if session is None else (session,)
    sources = {s: {"stored": 0, "retracted": 0} for s in ("heuristic", "llm", "agent")}
    entities = Counter()
    with connection(graph) as db:
        info = dict(
            db.execute(
                """
            SELECT count(*) AS turns, count(nullif(injected,0)) AS turns_with_injection,
                   coalesce(sum(injected),0) AS injected, avg(prepare_ms) AS avg_prepare_ms,
                   avg(finalize_ms) AS avg_finalize_ms FROM turns"""
                + where,
                params,
            ).fetchone()
        )
        for row in db.execute("SELECT referenced FROM turns" + where, params):
            entities.update(f["entity"] for f in json.loads(row[0]))
        for source, action, count in db.execute(
            "SELECT source,action,count(*) FROM changes" + where + " GROUP BY source,action", params
        ):
            sources[source][action] = count
    referenced = sum(entities.values())
    return dict(
        ok=True,
        session_id=session,
        **info,
        referenced=referenced,
        used_rate=referenced / info["injected"] if info["injected"] else 0,
        by_source=sources,
        top_entities=dict(entities.most_common(10)),
        stored=sum(s["stored"] for s in sources.values()),
        retracted=sum(s["retracted"] for s in sources.values()),
    )


def status_level():
    return os.environ.get("MINIGRAF_MEMORY_STATUS", "summary").lower()


def _idents(facts):
    if status_level() != "full":
        return ""
    return " " + ", ".join(dict.fromkeys(f["entity"] for f in facts))


def _types(facts):
    counts = Counter(f["entity"].split("/")[0].lstrip(":") for f in facts)

    def plural(t):
        return "dependencies" if t == "dependency" else t + "s"

    return ", ".join(f"{n} {t if n == 1 else plural(t)}" for t, n in counts.items())


def prepare_status(details):
    if status_level() == "off":
        return ""
    facts = details.get("injected", [])
    if facts:
        noun = "fact" if len(facts) == 1 else "facts"
        line = f"memory: {len(facts)} {noun} injected ({_types(facts)})"
        if status_level() == "full":
            sources = dict.fromkeys(f["provenance"]["source"] for f in facts if "provenance" in f)
            if sources:
                line += " via " + ", ".join(sources)
        return line + _idents(facts)
    if details.get("navigation"):
        return "memory: added code navigation hint"
    return "memory: nothing relevant found" if status_level() == "full" else ""


def totals(info):
    return f"{info['injected']} injected, {info['referenced']} referenced, {info['stored']} stored"


def stop_status(graph, session, result):
    if status_level() == "off" or not result.get("turn"):
        return ""
    turn = trace(graph, session, result["turn"])
    parts = []
    for action in ("stored", "retracted"):
        facts = turn[action]
        if facts:
            sources = ", ".join(dict.fromkeys(f["source"] for f in facts))
            parts.append(f"{action} {_types(facts)} ({sources})" + _idents(facts))
    if result.get("queued"):
        parts.append(f"queued {result['queued']} for ingestion")
    if not parts and not turn["injected"]:
        return ""
    parts.append("session " + totals(session_totals(graph, session)))
    return "memory: " + " · ".join(parts)
