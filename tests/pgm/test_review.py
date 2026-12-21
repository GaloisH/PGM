import json

import pytest

from pgm.host import Unknown
from pgm.swe import reviewed_scores


@pytest.fixture
def case(tmp_path):
    name = "repo__project-1"
    report = {"submitted_ids": [name], "completed_ids": [name], "resolved_ids": [],
              "unresolved_ids": [name], "ambiguous_failure_ids": [name],
              "failure_reasons": {name: "no_tests_collected"}, "empty_patch_ids": [],
              "incomplete_ids": [], "infra_failure_ids": [], "error_ids": []}
    tests = [{"instance_id": name, "FAIL_TO_PASS": ["a"], "PASS_TO_PASS": ["b"]}]
    detail = {"resolved": False, "infra_failure": False, "patch_successfully_applied": True,
              "tests_status": {"FAIL_TO_PASS": {"success": [], "failure": ["a"]},
                               "PASS_TO_PASS": {"success": ["b"], "failure": []}}}
    directory = tmp_path / name
    directory.mkdir()
    (directory / "report.json").write_text(json.dumps({name: detail}))
    (directory / "test_output.txt").write_text(
        ">>>>> Start Test Output\ncollected 0 items\nFAILED a - assertion\nPASSED b\n"
        ">>>>> End Test Output\n>>>>> Test Exit Code: 1\n")
    return report, {name: "diff"}, tests, tmp_path, tmp_path / "review.json"


def test_complete_evidence_keeps_official_failure(case):
    assert reviewed_scores(*case) == {"repo__project-1": 0}
    assert case[0]["ambiguous_failure_ids"]
    assert json.loads(case[-1].read_text())["repo__project-1"]["evidence"] == {"a": "FAILED", "b": "PASSED"}


@pytest.mark.parametrize("replacement", ["", "PASSED b\nFAILED b", "PASSED b\nPASSED b",
                                         "FAILED b", "SKIPPED b", "PASSED b_longer"])
def test_incomplete_execution_never_resolves_ambiguity(case, replacement):
    path = case[3] / "repo__project-1/test_output.txt"
    path.write_text(path.read_text().replace("PASSED b", replacement))
    with pytest.raises(Unknown):
        reviewed_scores(*case)
    assert not case[-1].exists()


def test_unlisted_test_and_unrelated_warning(case):
    case[2][0]["PASS_TO_PASS"].append("extra")
    with pytest.raises(Unknown):
        reviewed_scores(*case)
    case[2][0]["PASS_TO_PASS"].pop()
    case[0]["failure_reasons"]["repo__project-1"] = "timeout"
    with pytest.raises(Unknown):
        reviewed_scores(*case)


def test_interleaved_streams_only_allow_one_explicit_exit(case):
    path = case[3] / "repo__project-1/test_output.txt"
    path.write_text(path.read_text().replace(">>>>> End Test Output\n", "") + ">>>>> End Test Output\n")
    assert reviewed_scores(*case) == {"repo__project-1": 0}
    path.write_text(path.read_text() + ">>>>> Test Exit Code: 0\n")
    with pytest.raises(Unknown):
        reviewed_scores(*case)
