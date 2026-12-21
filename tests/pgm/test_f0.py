import json
import subprocess
import sys
from dataclasses import asdict

import pytest

from pgm.graph import Snapshot, initial_graph, preview, proposal


def test_cli_preview_replays_from_artifact(tmp_path):
    cmd = [sys.executable, "-m", "pgm", "--smoke", "--run-dir", str(tmp_path)]
    subprocess.run(cmd, check=True)
    path = tmp_path / "preview_smoke.json"
    assert list(tmp_path.iterdir()) == [path]
    record = json.loads(path.read_text(encoding="utf-8"))
    assert record["status"] == "preview_only"
    assert not ({"score", "gain", "decision"} & record.keys())
    assert record["parent"] == asdict(initial_graph())
    assert record["ops"] == proposal()
    base = Snapshot(**record["parent"])
    candidate = preview(base, record["ops"])
    assert asdict(candidate) == record["candidate"]
    assert candidate.plugins["tool-fs"]["read"] is True
    assert candidate.plugins["route-policy"]["low"] == "text-model"
    assert base == initial_graph()
    other = tmp_path / "via_proposal"
    subprocess.run([sys.executable, "-m", "pgm", "--smoke", "--run-dir",
                    str(other), "--proposal", str(path)], check=True)
    assert (other / path.name).read_bytes() == path.read_bytes()


@pytest.mark.parametrize("ops", [
    [], [dict(proposal()[0], plugin_id="verifier")],
    [dict(proposal()[0], config_patch={"write": True})],
    [dict(proposal()[0], config_patch={"read": "false"})],
    [dict(proposal()[0], entry="other.py")],
    [proposal()[0]] * 2,
])
def test_invalid_previews_are_read_only(ops):
    graph = initial_graph()
    with pytest.raises(ValueError):
        preview(graph, ops)
    assert graph == initial_graph()
