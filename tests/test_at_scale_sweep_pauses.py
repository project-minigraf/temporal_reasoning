"""Check #435's timing accounting and the actual spawn/prefetch path."""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from evals.at_scale import probe_sweep_pauses as probe


def test_wait_only_charges_the_unhidden_part_of_each_phase():
    task = dict(submitted=1, started=3, finished=10, received=12, consumed=13)
    assert probe.split_wait(task, 2) == dict(queue=1, worker=7, transfer=2, resume=1)
    assert probe.split_wait(task, 8) == dict(queue=0, worker=2, transfer=2, resume=1)
    assert probe.split_wait(task, 12.9) == pytest.approx(
        dict(queue=0, worker=0, transfer=0, resume=0.1)
    )


@pytest.mark.skipif(sys.platform != "linux", reason="replay reads /proc thread counters")
def test_replay_records_actual_sweep_tasks_and_completed_lineage(tmp_path):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "-q")
    git("config", "user.email", "probe@example.org")
    git("config", "user.name", "Probe")
    hashes = []
    for i in range(6):
        (tmp_path / "file.py").write_text(f"import os\ndef f(): return {i}\n")
        git("add", "file.py")
        git("commit", "-qm", str(i))
        hashes.append(git("rev-parse", "HEAD"))

    raw = subprocess.check_output(
        [
            sys.executable,
            str(Path(probe.__file__)),
            "--repo",
            str(tmp_path),
            "--ref",
            "HEAD~4..HEAD",
            "--scratch-dir",
            str(tmp_path),
        ],
        env=dict(os.environ, MINIGRAF_INGEST_WORKERS="2"),
    )
    report = json.loads(raw)
    assert report["lineage"]["confirmed"] == report["retired"] == 4
    assert report["failed"] == 0
    assert report["swept"] == 2
    assert [r["hash"] for r in report["positions"]] == hashes[-2:]
    for row in report["positions"]:
        assert row["calls"]["parse"] == 3
        assert row["calls"]["imports"] == 1
        assert sum(row["worker_s"].values()) <= row["finished"] - row["started"]
        assert sum(row["wait_s"].values()) == pytest.approx(row["consumed"] - row["take"])
        assert row["gap_s"] >= sum(row["wait_s"].values()) + sum(row["writer_s"].values())
        assert row["writer_s"]["reconcile"] > 0
        assert row["writer_s"]["index"] > 0
    assert report["sweep_s"] >= sum(r["gap_s"] for r in report["positions"])
