#!/usr/bin/env python3
"""
Claude Code Stop hook — extract and store facts after each turn.

Claude Code calls this script after the agent stops responding. The hook reads
the transcript to reconstruct the last user+assistant exchange, then calls
memory_finalize_turn to extract and store durable facts.

Usage (hooks/claude-code.json):
  "command": "python PATH_TO_REPO/hooks/finalize_hook.py"
"""

import asyncio
import json
import os
import sys
import time

REPO_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_DIR)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def _read_exchange(path):
    """Return latest user text, assistant text and tool inputs separately.

    Claude stores messages under message and emits tool results as user
    records. Neither a tool result nor injected hook context starts a turn.
    """
    user, replies, calls = "", [], []
    try:
        with open(path, encoding="utf-8") as stream:
            for line in stream:
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if (
                    not isinstance(record, dict)
                    or record.get("isMeta")
                    or record.get("isSidechain")
                ):
                    continue
                msg = record.get("message", record)
                if not isinstance(msg, dict):
                    continue
                role = msg.get("role", record.get("type"))
                content = msg.get("content", "")
                if isinstance(content, list):
                    parts = [part for part in content if isinstance(part, dict)]
                    if role == "assistant":
                        calls.extend(
                            json.dumps(p.get("input", {}), ensure_ascii=False)
                            for p in parts
                            if p.get("type") == "tool_use"
                        )
                    content = "\n".join(
                        p["text"]
                        for p in parts
                        if p.get("type", "text") == "text" and isinstance(p.get("text"), str)
                    )
                if not isinstance(content, str) or not content:
                    continue
                if role == "user":
                    user, replies, calls = content, [], []
                elif role == "assistant":
                    replies.append(content)
    except (OSError, TypeError, ValueError):
        pass
    return user, "\n".join(replies), "\n".join(calls)


def main() -> None:
    started = time.perf_counter()
    try:
        data = json.loads(sys.stdin.read())
        if not isinstance(data, dict):
            data = {}
    except (json.JSONDecodeError, ValueError):
        data = {}

    transcript_path = data.get("transcript_path", "")
    user, reply, calls = _read_exchange(transcript_path)
    reply = reply or data.get("last_assistant_message", "")
    conversation_delta = "\n".join(
        f"{role}: {text}" for role, text in (("User", user), ("Assistant", reply)) if text
    )
    out = {}
    if conversation_delta or calls:
        try:
            from claude_memory import configure

            session = configure(data)
            import mcp_server
            import memory_trace

            # Poll back to back to a deadline instead of the server's gapped
            # retry schedule, or ingestion's 0.1 s lease-window releases are
            # missed and this turn's facts are silently lost (#366).
            mcp_server.use_hook_lease_deadline()
            # No explicit open: handle_memory_finalize_turn takes its own
            # lease (db_lease_async(), conditional on
            # MINIGRAF_EXTRACTION_STRATEGY), which carries the same
            # retry/backoff, and releases when it returns so the next
            # turn's hook process can acquire the file lock (#255). The
            # stale-lock self-heal this used to mention was deleted in #284:
            # minigraf's lock is now held by the kernel and released on
            # process exit, so there is nothing stale left to heal.
            result = asyncio.run(
                mcp_server.handle_memory_finalize_turn(
                    conversation_delta,
                    data.get("session_id"),
                    trace_session_id=session,
                    assistant_response=reply,
                    tool_calls=calls,
                    started=started,
                )
            )
            status = memory_trace.stop_status(os.environ["MINIGRAF_GRAPH_PATH"], session, result)
            if status:
                out["systemMessage"] = status
        except Exception:
            pass  # Never block on memory errors

    print(json.dumps(out))


if __name__ == "__main__":
    main()
