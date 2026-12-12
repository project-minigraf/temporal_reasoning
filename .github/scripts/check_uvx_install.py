"""Check that the documented uvx invocation installs the release just published.

uvx backtracks to an older release without a warning when it cannot resolve the
newest one (#433), and only a run against PyPI can show that. Exits nonzero if
the resolved version is not the one in plugin.json.
"""
import pathlib
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
import install  # noqa: E402

ATTEMPTS = 10
DELAY_SECONDS = 30  # PyPI's index can lag a publish by a few minutes


def resolved_version() -> str:
    """Return the temporal-reasoning version the documented arguments install."""
    *options, package = install._UVX_ARGS
    # `python -c` searches the working directory first, so a checkout's egg-info
    # would hide the installed version. Run from an empty directory.
    with tempfile.TemporaryDirectory() as empty:
        result = subprocess.run(
            ["uvx", "--refresh-package", "temporal-reasoning", "--refresh-package", "minigraf",
             *options, "--from", package, "python", "-c",
             "import importlib.metadata as m; print(m.version('temporal-reasoning'))"],
            stdout=subprocess.PIPE, text=True, timeout=300, cwd=empty,
        )
    return result.stdout.strip() if result.returncode == 0 else "nothing (uvx failed)"


def main() -> int:
    expected = install.PLUGIN_VERSION
    for attempt in range(ATTEMPTS):
        if attempt:
            time.sleep(DELAY_SECONDS)
        found = resolved_version()
        print(f"uvx {' '.join(install._UVX_ARGS)} -> {found} (expected {expected})", flush=True)
        if found == expected:
            return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
