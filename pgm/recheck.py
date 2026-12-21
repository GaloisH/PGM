"""Re-evaluate a recorded pair offline without modifying either source run."""
import argparse
from dataclasses import asdict
import json
from pathlib import Path

from .graph import Snapshot, preview
from .host import DOMAIN, Unknown
from .round import run_round
from .swe import dump, reviewed_scores


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def recheck(pair, variant, out):
    attempts = (pair / "ledger.jsonl").read_text(encoding="utf-8").splitlines()
    if len(attempts) != 1 or read(pair / "summary.json")["status"] != "UNKNOWN":
        raise ValueError("expected one interrupted comparison")
    attempt = json.loads(attempts[0])
    parent = pair / "parent"
    base = Snapshot(**read(parent / "graph.json"))
    ops = attempt["ops"]
    candidate = preview(base, ops)
    if (read(pair / f"snapshots/v{base.version}.json") != asdict(base)
            or attempt["candidate"] != asdict(candidate)
            or read(variant / "graph.json") != asdict(candidate)):
        raise ValueError("recorded graphs do not match the proposal")
    dataset = read(parent / "instances.json")
    if dataset != read(variant / "instances.json"):
        raise ValueError("different evaluation inputs")

    def replay(graph, requests):
        if requests != DOMAIN or graph not in (base, candidate):
            raise Unknown("no independent observations for another attempt")
        return attempt["parent_observations" if graph == base else "observations"]

    def evaluate(graph, dest):
        source = parent if graph == base else variant
        dest.mkdir()
        reports = list(source.glob("pgm.*.json"))
        if len(reports) != 1:
            raise Unknown("expected a unique official report")
        report = reports[0]
        log_dir = source / "logs/run_evaluation" / report.stem[4:] / "pgm"
        predictions = read(source / "predictions.json")
        patches = {p["instance_id"]: p["model_patch"] for p in predictions}
        if len(patches) != len(predictions) or set(patches) != {t["instance_id"] for t in dataset}:
            raise Unknown("different prediction sets")
        for key, patch in patches.items():
            if (source / f"{key}.diff").read_bytes() != patch.encode():
                raise Unknown("patch mismatch")
            if patch and (log_dir / key / "patch.diff").read_bytes().rstrip() != patch.encode().rstrip():
                raise Unknown("harness patch mismatch")
        result = reviewed_scores(read(report), patches, dataset, log_dir, dest / "review.json")
        dump(dest / "source.json", {"report": str(report), "scores": result})
        return result

    return run_round(base, ops, out, probe=replay, evaluator=evaluate)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("pair", type=Path)
    parser.add_argument("variant", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    recheck(args.pair, args.variant, args.out)
    summary = read(args.out / "summary.json")
    print(summary)
    raise SystemExit(2 if summary["status"] in {"UNKNOWN", "INVALID"} else 0)
