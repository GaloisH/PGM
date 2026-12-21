"""F1 acceptance includes the real DSH adapter. Run python -m pgm.prepare first."""
from dataclasses import asdict
import json
import subprocess
import sys

import pytest

from pgm.graph import Snapshot, initial_graph, proposal, preview
from pgm.host import DOMAIN, Unknown, observe
from pgm.round import run_round
from pgm.verify import checked, difference


def records(path):
    return [json.loads(line) for line in (path / "ledger.jsonl").read_text().splitlines()]


def test_f0_to_real_dsh_to_next_round(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    subprocess.run([sys.executable, "-m", "pgm", "--smoke", "--run-dir", str(tmp_path)], check=True)
    subprocess.run([sys.executable, "-m", "pgm", "--proposal", str(tmp_path / "preview_smoke.json"),
                    "--run-dir", str(first)], check=True)
    loss, repaired = records(first)
    assert loss["status"] == "LOSS" and loss["decision"] == "repair"
    assert loss["witness"] == {"tool": "read_image", "budget": "low", "attachments": True}
    assert loss["cube"] == {"low_budget": True, "attachments": True}
    assert loss["cause_indices"] == [1]
    assert [trial["indices"] for trial in loss["trials"]] == [[0], [1]]
    assert loss["trials"][0]["observations"][0]["correct"]
    assert loss["trials"][1]["observations"][0]["code"] == "MODEL_DOES_NOT_SUPPORT_IMAGES"
    assert loss["after"] == repaired["after"] == {"read": 1, "read_image": 1}
    assert repaired["before"] == {"read": 0, "read_image": 1}
    assert repaired["status"] == "PASS" and repaired["decision"] == "commit"
    assert repaired["gain"] == 0.5
    assert repaired["ops"] == proposal()[:1]
    assert len(loss["parent_observations"]) == len(loss["observations"]) == 8
    assert len(repaired["observations"]) == 8
    for row in repaired["observations"]:
        if row["tool"] == "read":
            assert row["correct"] and row["lines"] == ["The field sample is basalt."]
        elif row["attachments"]:
            assert row["mediaType"] == "image/png" and row["bytes"] > 0 and row["correct"]
        else:
            assert row["outcome"] == "missing"
    prior = json.loads((first / "snapshots/v1.json").read_text())
    current = json.loads((first / "snapshots/v2.json").read_text())
    assert prior == asdict(initial_graph())
    assert current == repaired["candidate"] == asdict(preview(initial_graph(), proposal()[:1]))
    parent = Snapshot(**current)
    disable = [dict(proposal()[0], config_patch={"read": False})]
    assert run_round(parent, disable, second) == parent
    assert records(second)[0]["witness"]["tool"] == "read"
    assert not (second / "snapshots/v3.json").exists()


@pytest.mark.parametrize("reverse_fault", [False, True])
def test_localization_uses_replay_not_identity_or_position(tmp_path, reverse_fault):
    base, ops = initial_graph(), proposal()[::-1]
    if reverse_fault:
        # The routing patch now helps. The file-tool patch is the harmful one.
        base.plugins["tool-fs"]["read"] = True
        base.plugins["route-policy"]["normal"] = "text-model"
        ops = [dict(proposal()[0], config_patch={"read": False}),
               dict(proposal()[1], config_patch={"normal": "vision-model"})]
    result = run_round(base, ops, tmp_path)
    loss, accepted = records(tmp_path)
    assert loss["cause_indices"] == [0]
    assert accepted["ops"] == ops[1:] and accepted["decision"] == "commit"
    assert result == preview(base, ops[1:])


def test_equivalent_route_passes_but_tie_does_not_commit(tmp_path):
    base = initial_graph()
    ops = [dict(proposal()[1], config_patch={"low": "vision-alt"})]
    assert run_round(base, ops, tmp_path) == base
    row, = records(tmp_path)
    assert (row["status"], row["gain"], row["decision"]) == ("PASS", 0, "reject")
    assert any(r.get("resolved") == "vision-alt" for r in row["observations"])


def test_same_reachability_does_not_preset_gain(tmp_path):
    def bad_output(graph, requests):
        rows = observe(graph, requests)
        for row in rows:
            if row["tool"] == "read" and row["outcome"] == "returned":
                row.update(lines=["corrupted"], correct=False)
        return rows

    base = initial_graph()
    assert run_round(base, proposal()[:1], tmp_path, probe=bad_output) == base
    row, = records(tmp_path)
    assert row["status"] == "PASS" and row["gain"] == 0
    assert row["decision"] == "reject"


def test_missing_or_contradictory_observations_are_unknown(tmp_path):
    base = initial_graph()
    with pytest.raises(Unknown):
        checked(base, DOMAIN, [])
    rows = observe(base, DOMAIN)
    row = next(r for r in rows if r["outcome"] == "returned")
    row.update(outcome="missing", registered=[])
    assert run_round(base, proposal(), tmp_path, probe=lambda *_: rows) == base
    assert records(tmp_path)[0]["status"] == "UNKNOWN"
    row.update(outcome="error", registered=["read_image"], code="ATTACHMENT_WRITE_FAILED")
    with pytest.raises(Unknown):
        checked(base, DOMAIN, rows)


def test_timeout_and_illegal_patch_preserve_parent(tmp_path):
    def timeout(*args):
        raise TimeoutError("fixture timeout")

    base = initial_graph()
    assert run_round(base, proposal(), tmp_path, probe=timeout) == base
    assert records(tmp_path)[0]["status"] == "UNKNOWN"
    assert not (tmp_path / "snapshots/v2.json").exists()
    path = tmp_path / "invalid"
    ops = [dict(proposal()[0], config_patch={"passed": True})]
    assert run_round(base, ops, path, probe=timeout) == base
    assert records(path)[0]["status"] == "INVALID"


def test_no_store_no_image_obligation_and_no_tool_no_route_obligation():
    parent = initial_graph()
    loss = difference(parent, preview(parent, [{"op": "patch", "plugin_id": "tool-fs",
                                                "config_patch": {"readImage": False}}]))
    assert loss[1] == {"attachments": True}
    parent.plugins["tool-fs"]["readImage"] = False
    assert difference(parent, preview(parent, proposal()[1:])) is None


@pytest.mark.parametrize("content", [json.dumps({"ops": proposal(), "gain": 1.0}), '{"ops":'])
def test_cli_refuses_injected_score_or_broken_json_before_probing(tmp_path, content):
    path = tmp_path / "untrusted.json"
    path.write_text(content)
    result = subprocess.run([sys.executable, "-m", "pgm", "--run-dir", str(tmp_path),
                             "--proposal", str(path)])
    assert result.returncode == 2
    summary = json.loads((tmp_path / "summary.json").read_text())
    assert summary["status"] == "INVALID" and summary["gain"] is None
    assert summary["requested_observations"] == 0
