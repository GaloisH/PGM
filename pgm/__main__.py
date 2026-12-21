"""Run the PGM task fixture without importing the legacy evolution engine."""
import argparse
import json
from pathlib import Path
import sys

from .graph import proposal, smoke_record


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--smoke", action="store_true", help="Preview only, without DSH or Z3")
    parser.add_argument("--proposal", type=Path, help="JSON object containing an ops list")
    parser.set_defaults(func=run)


def run(args: argparse.Namespace) -> int:
    ops = proposal()
    if args.proposal:
        try:
            data = json.loads(args.proposal.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            print(f"Cannot load proposal: {exc}", file=sys.stderr)
            data = None
        # Accept raw patches or the F0 envelope. Always regenerate both snapshots.
        allowed = {"ops", "status", "parent", "candidate", "proposer"}
        ops = data.get("ops") if isinstance(data, dict) and data.keys() <= allowed else None
    if not args.smoke:
        from .graph import initial_graph
        from .round import run_round

        run_round(initial_graph(), ops, args.run_dir)
        summary = (args.run_dir / "summary.json").read_text(encoding="utf-8")
        print(summary)
        return 2 if json.loads(summary)["status"] in {"UNKNOWN", "INVALID"} else 0

    try:
        record = smoke_record(ops)
    except ValueError as exc:
        print(f"Invalid preview: {exc}")
        return 2
    args.run_dir.mkdir(parents=True, exist_ok=True)
    path = args.run_dir / "preview_smoke.json"
    path.write_text(json.dumps(record, indent=2), encoding="utf-8")
    print(path)
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    configure(parser)
    raise SystemExit(run(parser.parse_args()))
