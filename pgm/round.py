"""One task-layer round. Every attempted edit is relative to the accepted parent."""
from dataclasses import asdict
from itertools import combinations
import json
from pathlib import Path
from time import perf_counter

from .graph import Snapshot, preview
from .host import DOMAIN, VALIDATION, Request, Unknown, observe
from .verify import checked, difference


def _score(rows: dict) -> dict[str, int]:
    return {q.tool: int(rows[q].get("correct", False)) for q in VALIDATION}


def _cause(base: Snapshot, ops: list[dict], witness: Request, failure: dict,
           trials: list, probe) -> tuple[int, ...]:
    # All subsequences of legal, disjoint config patches are executable.
    for size in range(1, len(ops) + 1):
        for indices in combinations(range(len(ops)), size):
            subset = preview(base, [ops[i] for i in indices])
            if size == len(ops):
                return indices  # already observed the whole patch at this witness
            rows = probe(subset, (witness,))
            trials.append({"indices": indices, "observations": rows})
            result = checked(subset, (witness,), rows)[witness]
            if (result["outcome"], result.get("code")) == (failure["outcome"], failure.get("code")):
                return indices
    raise Unknown("could not reproduce the loss")


def run_round(base: Snapshot, ops: list[dict], run_dir: Path, *, probe=observe, evaluator=None) -> Snapshot:
    run_dir.mkdir(parents=True, exist_ok=True)
    ledger = run_dir / "ledger.jsonl"
    if any((run_dir / name).exists() for name in ("summary.json", "snapshots", "ledger.jsonl")):
        raise FileExistsError("choose a fresh PGM run directory")
    snapshots = run_dir / "snapshots"
    snapshots.mkdir()
    (snapshots / f"v{base.version}.json").write_text(json.dumps(asdict(base), indent=2), encoding="utf-8")
    start = perf_counter()
    parent_rows = None
    before = None
    accepted = base
    requests = 0

    def measure(graph, domain):
        nonlocal requests
        requests += len(domain)
        return probe(graph, domain)

    with ledger.open("x", encoding="utf-8") as log:
        for attempt in range(1, 4):
            record = {"attempt": attempt, "parent_version": base.version, "ops": ops}
            retry = False
            try:
                try:
                    candidate = preview(base, ops)
                except ValueError as exc:
                    record.update(status="INVALID", reason=str(exc))
                    break
                record["candidate"] = asdict(candidate)
                loss = difference(base, candidate)
                if parent_rows is None:
                    record["parent_observations"] = measure(base, DOMAIN)
                    parent_rows = checked(base, DOMAIN, record["parent_observations"],
                                          record.setdefault("parent_audit", []))
                record["observations"] = measure(candidate, DOMAIN)
                rows = checked(candidate, DOMAIN, record["observations"], record.setdefault("audit", []))
                # This small-domain audit also runs the two validation requests on
                # rejected candidates. Only a structural PASS can use them to commit.
                if evaluator is None:
                    before, after = _score(parent_rows), _score(rows)
                else:
                    if before is None:
                        before = evaluator(base, run_dir / "parent")
                    after = evaluator(candidate, run_dir / f"attempt-{attempt}")
                    if (not isinstance(before, dict) or not isinstance(after, dict) or not before
                            or before.keys() != after.keys()
                            or any(type(v) is not int or v not in (0, 1)
                                   for result in (before, after) for v in result.values())):
                        raise Unknown("inconsistent validation tasks")
                record["changes"] = {
                    name: sorted(k for k in before if (before[k], after[k]) == pair)
                    for name, pair in (("gained", (0, 1)), ("lost", (1, 0)),
                                       ("kept", (1, 1)), ("unsolved", (0, 0)))
                }
                record.update(before=before, after=after)
                if loss is None:
                    gain = (sum(after.values()) - sum(before.values())) / len(before)
                    record.update(status="PASS", gain=gain)
                    if gain > 0:
                        accepted = candidate
                        record["reason"] = "positive_gain"
                    else:
                        record["reason"] = "no_gain"
                    break

                witness, cube = loss
                failure = rows[witness]
                if parent_rows[witness]["outcome"] != "returned" or failure["outcome"] == "returned":
                    raise Unknown("loss was not reproduced")
                record.update(witness=asdict(witness), cube=cube, trials=[])
                cause = _cause(base, ops, witness, failure, record["trials"], measure)
                record.update(status="LOSS", cause_indices=cause, reason="confirmed_loss")
                remaining = [op for i, op in enumerate(ops) if i not in cause]
                if not remaining or attempt == 3:
                    break
                ops, retry = remaining, True
            except (Unknown, OSError, TimeoutError) as exc:
                record.update(status="UNKNOWN", reason=str(exc))
                break
            finally:
                record["decision"] = "repair" if retry else "commit" if accepted is not base else "reject"
                log.write(json.dumps(record) + "\n")
                log.flush()

    if accepted is not base:
        (snapshots / f"v{accepted.version}.json").write_text(
            json.dumps(asdict(accepted), indent=2), encoding="utf-8")
    summary = {
        "parent_version": base.version, "final_version": accepted.version,
        "attempts": attempt, "status": record["status"], "decision": record["decision"],
        "reason": record["reason"], "gain": record.get("gain"),
        "domain_size": len(DOMAIN), "validation_size": len(before or {}) if evaluator else len(VALIDATION),
        "evaluation": "swebench" if evaluator else "fixture",
        "requested_observations": requests, "seconds": round(perf_counter() - start, 3),
    }
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return accepted
