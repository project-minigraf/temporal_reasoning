#!/usr/bin/env python3
"""Send session totals without importing the server or opening the graph."""

import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def main():
    out = {}
    try:
        from claude_memory import configure
        import memory_trace

        session = configure(json.load(sys.stdin))
        if memory_trace.status_level() != "off":
            info = memory_trace.session_totals(os.environ["MINIGRAF_GRAPH_PATH"], session)
            if info["turns"] or info["stored"] or info["retracted"]:
                message = "memory: " + memory_trace.totals(info)
                # Claude discards systemMessage at SessionEnd. OSC 9 is a
                # notification on supporting terminals. Only counts go here.
                out["terminalSequence"] = "\033]9;" + message + "\007"
    except Exception:
        pass
    print(json.dumps(out))


if __name__ == "__main__":
    main()
