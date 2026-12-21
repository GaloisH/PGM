"""Protocol checks. The live Verified assessment runs separately through pgm.swe."""
import json

import pytest

from pgm.graph import initial_graph, preview, proposal
from pgm.host import Unknown
from pgm.round import run_round
from pgm.swe import collect, scores, stage, view


def report():
    return {"resolved_ids": ["a"], "unresolved_ids": ["b"], "empty_patch_ids": ["c"],
            "submitted_ids": ["a", "b", "c"], "completed_ids": ["a", "b"],
            "error_ids": [], "incomplete_ids": [], "infra_failure_ids": [],
            "ambiguous_failure_ids": []}


def test_scores_only_from_complete_report():
    patches = {"a": "diff", "b": "diff", "c": ""}
    assert scores(report(), patches) == {"a": 1, "b": 0, "c": 0}
    for invalid in ({"resolved_ids": ["b"]}, {"error_ids": ["a"]}, {"infra_failure_ids": ["b"]},
                    {"incomplete_ids": ["c"]}, {"ambiguous_failure_ids": ["a"]},
                    {"empty_patch_ids": []}, {"completed_ids": ["b"]}):
        with pytest.raises(Unknown):
            scores(report() | invalid, patches)


def test_dsh_view_isolated_and_edit_replay(tmp_path):
    task = {"instance_id": "example", "problem_statement": "change x", "base_commit": "abc",
            "patch": "secret", "test_patch": "secret", "FAIL_TO_PASS": ["secret"]}
    source = {"src/example.py": "x = 1\ny = 2\n"}
    graph = preview(initial_graph(), proposal()[:1])
    limited = preview(graph, [dict(proposal()[0], config_patch={"readLimit": 1})])
    public, visible, reads, digest = view(limited, task, source)
    assert "secret" not in json.dumps(public)
    assert visible == {"src/example.py": "x = 1\n"}
    assert reads["src/example.py"]["outcome"] == "returned"
    assert not reads["src/example.py"]["correct"]
    full = view(graph, task, source)
    assert full[1] == source and full[3] != digest
    assert not view(initial_graph(), task, source)[1]
    tasks, sources = [task], {"example": source}
    stage(tmp_path, graph, tasks, sources)
    work = tmp_path / "example" / full[3]
    (work / "repo/src/example.py").write_text("x = 3\ny = 2\n")
    with pytest.raises(Unknown, match="no agent submission"):
        collect(tmp_path, graph, tasks, sources, tmp_path)
    (work / "ready").touch()
    assert "+x = 3" in collect(tmp_path, graph, tasks, sources, tmp_path)["example"]
    assert source["src/example.py"].startswith("x = 1")


def test_failed_audit_records_raw_disagreement(tmp_path):
    from pgm.host import observe

    def inconsistent(graph, requests):
        rows = observe(graph, requests)
        rows[0].update(outcome="returned", correct=False)
        return rows

    base = initial_graph()
    assert run_round(base, proposal(), tmp_path, probe=inconsistent) == base
    row = json.loads((tmp_path / "ledger.jsonl").read_text())
    assert row["status"] == "UNKNOWN"
    comparison = row["parent_audit"][0]
    assert not comparison["predicted_return"] and comparison["observed_return"]


def test_independent_losses_are_rechecked(tmp_path):
    base = preview(initial_graph(), proposal()[:1])
    ops = [dict(proposal()[0], config_patch={"read": False}), proposal()[1]]
    assert run_round(base, ops, tmp_path) == base
    rows = list(map(json.loads, (tmp_path / "ledger.jsonl").read_text().splitlines()))
    assert [r["witness"]["tool"] for r in rows] == ["read", "read_image"]
    assert [r["decision"] for r in rows] == ["repair", "reject"]
    assert not (tmp_path / "snapshots/v3.json").exists()


def test_instance_scores_cannot_override_loss(tmp_path):
    def evaluate(graph, out):
        if graph.version == 1:
            return {"one": 1, "two": 0, "three": 0}
        return {"one": 0, "two": 1, "three": 1}

    run_round(initial_graph(), proposal(), tmp_path, evaluator=evaluate)
    first, second = map(json.loads, (tmp_path / "ledger.jsonl").read_text().splitlines())
    assert first["decision"] == "repair" and "gain" not in first
    assert first["changes"]["lost"] == ["one"]
    assert second["changes"]["gained"] == ["three", "two"]
    assert second["gain"] == pytest.approx(1 / 3)


def test_missing_evaluation_never_creates_gain(tmp_path):
    def incomplete(graph, out):
        return {"a": 0, "b": 0} if graph.version == 1 else {"a": 1}

    parent = initial_graph()
    assert run_round(parent, proposal()[:1], tmp_path, evaluator=incomplete) is parent
    summary = json.loads((tmp_path / "summary.json").read_text())
    assert summary["status"] == "UNKNOWN" and summary["gain"] is None
    assert not (tmp_path / "snapshots/v2.json").exists()


@pytest.mark.parametrize("limit", [True, 0, -1, 1.5])
def test_reject_invalid_source_limit(limit):
    with pytest.raises(ValueError):
        preview(initial_graph(), [dict(proposal()[0], config_patch={"readLimit": limit})])


def test_joint_failure_requires_both_operations(monkeypatch):
    # Isolate the subset search. This is not evidence of a joint DSH failure.
    from pgm import round as engine
    from pgm.host import Request

    q = Request("read_image", "low", True)
    monkeypatch.setattr(engine, "checked", lambda graph, requests, rows: {q: rows[0]})
    trials = []
    cause = engine._cause(initial_graph(), proposal(), q, {"outcome": "missing"},
                          trials, lambda *_: [{"outcome": "returned"}])
    assert cause == (0, 1)
    assert [t["indices"] for t in trials] == [(0,), (1,)]
