import io
import json

import pytest

from pgm.agent import solve
from pgm.billing import Budget, LIMIT, complete
from pgm.graph import coding_graph, preview
from pgm.host import Unknown
from pgm.repo import execute, tools_for


def test_shared_limits(tmp_path):
    path = tmp_path / "db"
    first, second = Budget(path), Budget(path)
    try:
        with pytest.raises(Unknown):
            first.reserve([{"content": "x" * 2_600_000}])
        assert first.spent() == 0
        messages = [{"content": "x" * 1_400_000}]
        key = first.reserve(messages)
        assert second.spent() == first.spent() < LIMIT
        with pytest.raises(Unknown):
            second.reserve(messages)
        usage = dict(prompt_tokens=120, prompt_cache_hit_tokens=100, completion_tokens=10)
        assert first.settle(key, usage) == 124
        assert second.spent() == 124
    finally:
        first.db.close()
        second.db.close()


def test_untrusted_endpoint(monkeypatch):
    monkeypatch.setattr("pgm.billing.dotenv_values", lambda *a, **k: {
        "BASE_URL": "https://example.org", "MODEL": "deepseek-flash", "MODEL_API_KEY": "fake"})
    with pytest.raises(Unknown, match="configuration"):
        complete([], None)


def test_network_failure_keeps_reservation(monkeypatch, tmp_path):
    import httpx

    monkeypatch.setattr("pgm.billing.dotenv_values", lambda *a, **k: {
        "BASE_URL": "https://api.deepseek.com", "MODEL": "deepseek-flash", "MODEL_API_KEY": "private"})
    def fail(url, **kwargs):
        assert url == "https://api.deepseek.com/chat/completions"
        assert not kwargs["follow_redirects"]
        raise httpx.ReadTimeout("private")
    monkeypatch.setattr("pgm.billing.httpx.post", fail)
    budget = Budget(tmp_path / "meter")
    try:
        with pytest.raises(Unknown) as error:
            complete([{"role": "user", "content": "public"}], budget)
        assert "private" not in str(error.value)
        assert 0 < budget.spent() < LIMIT
        assert budget.db.execute("SELECT usage FROM calls").fetchone() == (None,)
    finally:
        budget.db.close()


def test_native_loop_and_plugins():
    graph = coding_graph()
    changed = preview(graph, [
        dict(op="patch", plugin_id="search", config_patch={"limit": 3}),
        dict(op="patch", plugin_id="context", config_patch={"chars": 6}),
        dict(op="patch", plugin_id="guidance", config_patch={"instruction": "Check regressions."}),
    ])
    calls = []
    def answer(request):
        assert "Check regressions." in request[0]["content"]
        if not calls:
            action = {"name": "search", "args": {"query": "name"}}
        else:
            assert "abcdef\n[truncated]" in request[-1]["content"]
            action = {"name": "finish", "args": {}}
        return {"reply": json.dumps(action), "usage": {"prompt_tokens": 12, "completion_tokens": 7}}
    def shell(cmd):
        calls.append(cmd)
        return "abcdefg"
    log = io.StringIO()
    solve(changed, "find name", shell, log, answer)
    assert len(calls) == 1 and calls[0].endswith("head -n 3")
    assert graph.plugins["search"]["limit"] == 40
    assert [json.loads(line)["event"] for line in log.getvalue().splitlines()] == [
        "start", "model", "tool", "model", "stop"]


def test_disabled_reader_and_limits():
    base = coding_graph()
    off = preview(base, [dict(op="patch", plugin_id="tool-fs", config_patch={"read": False})])
    assert "read" in tools_for(base) and "read" not in tools_for(off)
    with pytest.raises(Unknown):
        execute(off, None, "read", {"path": "x"})
    assert "5,124p" in execute(base, str, "read", {"start": 5, "path": "x"})


def test_native_loop_step_limit(monkeypatch):
    monkeypatch.setattr("pgm.agent.STEPS", 2)
    model_calls, tools = [], []
    def model(request):
        model_calls.append(request)
        return dict(reply='{"name":"shell","args":{"cmd":"pwd"}}',
                    usage=dict(prompt_tokens=3, completion_tokens=7))
    log = io.StringIO()
    solve(coding_graph(), "test", lambda command: tools.append(command) or "ok", log, model)
    assert len(model_calls) == 2 and tools == ["pwd", "pwd"]
    assert json.loads(log.getvalue().splitlines()[-1])["reason"] == "step_limit"


def test_candidate_only_cannot_admit(tmp_path, monkeypatch):
    import sys
    import pyarrow as pa
    import pyarrow.parquet as pq
    from pgm import agent

    columns = ("instance_id base_commit problem_statement image repo version FAIL_TO_PASS "
               "PASS_TO_PASS eval_script eval_type log_parser test_patch").split()
    data = tmp_path / "sample.parquet"
    pq.write_table(pa.table({k: ["example"] for k in columns}), data)
    dest = tmp_path / "run"
    monkeypatch.setattr(agent, "LEDGER", tmp_path / "budget.sqlite")
    monkeypatch.setattr(sys, "argv", ["agent", "--dataset", str(data), "--run-dir", str(dest),
                                     "--ids", "example", "--proposal", "pgm/compact.json",
                                     "--candidate-only"])
    def ambiguous(graph, tasks, out, *args):
        assert graph.plugins["context"]["chars"] == 2500
        out.mkdir()
        raise Unknown("ambiguous report")
    monkeypatch.setattr(agent, "evaluate", ambiguous)
    with pytest.raises(SystemExit) as stop:
        agent.main()
    assert stop.value.code == 2
    assert json.loads((dest / "failure.json").read_text())["status"] == "UNKNOWN"
    assert not (dest / "snapshots").exists()
