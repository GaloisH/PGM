"""SWE-bench Verified. Stage only issue text and DSH observations for the agent."""
import argparse
from itertools import combinations
import difflib
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
from uuid import uuid4

from .graph import initial_graph, preview
from .host import Request, Unknown, observe
from .round import run_round
from .verify import checked


def dump(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def scores(report, patches):
    """A missing or broken evaluation never earns a zero on behalf of the parent."""
    keys = ("resolved_ids", "unresolved_ids", "empty_patch_ids")
    try:
        groups = [report[k] for k in keys]
        ids = [i for group in groups for i in group]
        if (not all(isinstance(g, list) for g in groups)
                or len(ids) != len(patches) or set(ids) != set(patches)
                or set(report["submitted_ids"]) != set(patches)
                or set(report["completed_ids"]) != set(groups[0] + groups[1])
                or set(groups[2]) != {k for k, v in patches.items() if not v}
                or any(report[k] for k in ("error_ids", "incomplete_ids", "infra_failure_ids",
                                           "ambiguous_failure_ids"))):
            raise Unknown("incomplete or unreliable SWE-bench evaluation")
    except (KeyError, TypeError) as exc:
        raise Unknown("invalid SWE-bench report") from exc
    return {i: int(i in groups[0]) for i in patches}


def execution_evidence(task, detail, log):
    """Resolve collection warnings only from explicit, complete test outcomes."""
    if (detail["patch_successfully_applied"] is not True or detail["infra_failure"] is not False
            or detail["resolved"] is not False):
        raise Unknown("unconfirmed patch or execution")
    start, end = ">>>>> Start Test Output", ">>>>> End Test Output"
    if log.count(start) != 1 or log.count(end) != 1:
        raise Unknown("missing or repeated test boundaries")
    # Docker can interleave the stdout exit line before the stderr end marker.
    output = log.split(start)[1]
    body, marker, _ = output.partition(end)
    if not marker or re.findall(r"^>>>>> Test Exit Code: (\d+)\s*$", output, re.M) != ["1"]:
        raise Unknown("no confirmed test failure exit")
    evidence = {}
    for group in ("FAIL_TO_PASS", "PASS_TO_PASS"):
        expected = task[group]
        if isinstance(expected, str):
            expected = json.loads(expected)
        results = detail["tests_status"][group]
        passed, failed = results["success"], results["failure"]
        if (not all(isinstance(x, list) for x in (expected, passed, failed))
                or sorted(expected) != sorted(passed + failed)
                or len(set(expected)) != len(expected) or set(expected) & evidence.keys()):
            raise Unknown("test identity mismatch")
        for test in expected:
            status = "PASSED" if test in passed else "FAILED"
            pattern = (r"^(PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS) " + re.escape(test)
                       + r"(?: - [^\n]*)?\r?$")
            if re.findall(pattern, body, re.M) != [status]:
                raise Unknown(f"missing, repeated or conflicting execution: {test}")
            evidence[test] = status
    if "FAILED" not in evidence.values():
        raise Unknown("unresolved without explicit test failure")
    return evidence


def reviewed_scores(report, patches, dataset, log_dir, audit_path):
    """Retain the official verdict and original warning. Only review collection ambiguity."""
    warnings = report.get("ambiguous_failure_ids")
    if not warnings:
        return scores(report, patches)
    audit = {}
    try:
        tasks = {t["instance_id"]: t for t in dataset}
        if len(tasks) != len(dataset) or tasks.keys() != patches.keys():
            raise Unknown("wrong review dataset")
        for key in warnings:
            reason = report["failure_reasons"][key]
            if (key not in report["unresolved_ids"] or reason != "no_tests_collected"
                    or not re.fullmatch(r"[\w-]+", key)):
                raise Unknown("unverified ambiguity")
            directory = log_dir / key
            detail = json.loads((directory / "report.json").read_text(encoding="utf-8"))[key]
            log = (directory / "test_output.txt").read_text(encoding="utf-8")
            audit[key] = {"warning": reason, "evidence": execution_evidence(tasks[key], detail, log),
                          "resolved": detail["resolved"]}
    except (ValueError, TypeError, KeyError, OSError) as exc:
        raise Unknown("missing or invalid test evidence") from exc
    result = scores(dict(report, ambiguous_failure_ids=[]), patches)
    dump(audit_path, audit)
    return result


def grade(dataset, patches, out, command):
    run = "pgm-" + uuid4().hex
    predictions = [{"instance_id": i, "model_name_or_path": "pgm", "model_patch": patch}
                   for i, patch in patches.items()]
    dump(out / "predictions.json", predictions)
    # The harness needs the test script and test IDs, never the reference solution.
    dump(out / "instances.json", [{k: v for k, v in row.items() if k not in ("patch", "hints_text")}
                                  for row in dataset])
    args = [*command, "-m", "swebench.harness.run_evaluation", "--dataset_name", "instances.json",
            "--predictions_path", "predictions.json", "--max_workers", "1", "--run_id", run]
    try:
        with (out / "harness.log").open("w") as log:
            subprocess.run(args, cwd=out, check=True, stdout=log, stderr=subprocess.STDOUT,
                           timeout=1200)
        report = json.loads((out / f"pgm.{run}.json").read_text(encoding="utf-8"))
    except (subprocess.SubprocessError, OSError, ValueError) as exc:
        raise Unknown(f"check {out}/harness.log: {exc}") from exc
    return reviewed_scores(report, patches, dataset, out / "logs/run_evaluation" / run / "pgm",
                           out / "review.json")


def read_source(task, name, docker):
    path = PurePosixPath(name)
    if (not re.fullmatch(r"[\w./-]+\.py", name) or path.is_absolute()
            or ".." in path.parts or str(path) != name or name.startswith("-")):
        raise ValueError("expected a relative Python source path")
    image, commit = task["image"], task["base_commit"]
    if not re.fullmatch("swebench/sweb[.]eval[.]x86_64[.][a-z0-9_.-]+:latest", image):
        raise ValueError("expected official SWE-bench image")
    if not re.fullmatch("[a-f0-9]{40}", commit):
        raise ValueError("invalid base commit")
    return subprocess.check_output([*docker, "run", "--rm", "--network", "none",
                                    "--entrypoint", "git", "-w", "/testbed", image,
                                    "show", f"{commit}:{name}"], timeout=180).decode("utf-8")


def view(graph, task, files, probe=observe):
    """The editable context contains only the actual lines returned by DSH."""
    public = {k: task[k] for k in ("instance_id", "base_commit", "problem_statement")}
    request = Request("read", "normal", True)
    visible, evidence = {}, {}
    for name, text in files.items():
        rows = probe(graph, (request,), texts=(text,))
        result = checked(graph, (request,), rows)[request]
        evidence[name] = result
        if result["outcome"] == "returned":
            lines = result.get("lines")
            if not isinstance(lines, list) or not all(isinstance(s, str) for s in lines):
                raise Unknown("invalid read response")
            visible[name] = "\n".join(lines) + ("\n" if text.endswith("\n") else "")
    payload = json.dumps([public, visible], sort_keys=True).encode()
    return public, visible, evidence, hashlib.sha256(payload).hexdigest()


def stage(root, graph, tasks, sources):
    for task in tasks:
        key = task["instance_id"]
        public, visible, evidence, digest = view(graph, task, sources[key])
        folder = root / key / digest
        folder.mkdir(parents=True, exist_ok=True)
        dump(folder / "issue.json", public)
        dump(folder / "read.json", evidence)
        for name, text in visible.items():
            path = folder / "repo" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists():
                path.write_bytes(text.encode())
        print(folder, list(visible))


def collect(root, graph, tasks, sources, out):
    patches, evidence = {}, {}
    for task in tasks:
        key = task["instance_id"]
        _, visible, reads, digest = view(graph, task, sources[key])
        folder = root / key / digest
        if not (folder / "ready").is_file():
            raise Unknown(f"no agent submission for {folder}")
        patch = []
        for name, text in visible.items():
            edited = (folder / "repo" / name).read_text(encoding="utf-8")
            for line in difflib.unified_diff(text.splitlines(True), edited.splitlines(True),
                                             "a/" + name, "b/" + name):
                patch.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
        patches[key] = "".join(patch)
        evidence[key] = {"context": digest, "reads": reads}
    dump(out / "evidence.json", evidence)
    return patches


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("stage", "run"))
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--run-dir", type=Path)
    parser.add_argument("--wsl")
    parser.add_argument("--python", default=sys.executable)
    args = parser.parse_args()
    if args.action == "run" and not args.run_dir:
        parser.error("run requires --run-dir")
    import pyarrow.parquet as pq

    prefix = ["wsl.exe", "-d", args.wsl, "--exec"] if args.wsl else []
    plan = json.loads(args.plan.read_text(encoding="utf-8-sig"))
    files, ops = plan["files"], plan["ops"]
    base = initial_graph()
    preview(base, ops)
    if not files or any(not re.fullmatch(r"[\w-]+", k) or not isinstance(v, list)
                        or not v or len(v) != len(set(v)) for k, v in files.items()):
        parser.error("expected instance IDs with unique source paths")
    columns = ["instance_id", "base_commit", "problem_statement", "image"]
    if args.action == "run":
        columns += ["repo", "version", "FAIL_TO_PASS", "PASS_TO_PASS", "eval_script",
                    "eval_type", "log_parser", "test_patch"]
    table = pq.read_table(args.dataset, columns=columns, filters=[("instance_id", "in", list(files))])
    tasks = table.select(["instance_id", "base_commit", "problem_statement", "image"]).to_pylist()
    if sorted(t["instance_id"] for t in tasks) != sorted(files):
        parser.error("missing or duplicate instance")
    sources = {t["instance_id"]: {name: read_source(t, name, [*prefix, "docker"])
                                  for name in files[t["instance_id"]]} for t in tasks}
    if args.action == "stage":
        stage(args.workspace, base, tasks, sources)
        for size in range(1, len(ops) + 1):
            for subset in combinations(ops, size):
                stage(args.workspace, preview(base, list(subset)), tasks, sources)
        return 0

    def evaluate(graph, out):
        out.mkdir()
        patches = collect(args.workspace, graph, tasks, sources, out)
        return grade(table.to_pylist(), patches, out, [*prefix, args.python])

    run_round(base, ops, args.run_dir, evaluator=evaluate)
    summary = json.loads((args.run_dir / "summary.json").read_text())
    print(summary)
    return 2 if summary["status"] in ("INVALID", "UNKNOWN") else 0


if __name__ == "__main__":
    raise SystemExit(main())
