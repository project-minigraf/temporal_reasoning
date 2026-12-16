"""Project paths and session identity shared by Claude Code hook processes."""

import json
import os
from pathlib import Path


def configure(data):
    project = Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
    if "MINIGRAF_GRAPH_PATH" not in os.environ:
        _load_paths(project)
    os.environ.setdefault("MINIGRAF_GRAPH_PATH", str(project / "memory.graph"))
    return data.get("session_id") or os.getenv("CLAUDE_CODE_SESSION_ID") or f"hook-{os.getppid()}"


def _load_paths(project):
    try:
        config = json.loads((project / ".mcp.json").read_text(encoding="utf-8"))
        env = config["mcpServers"]["temporal-reasoning"]["env"]
        for name in ("MINIGRAF_GRAPH_PATH", "MINIGRAF_INDEX_PATH"):
            if env.get(name) and "$" not in env[name]:
                os.environ.setdefault(name, str(project / env[name]))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
