"""Finite projection of the PGM pilot, from dispatch to tool return.

The shared environment contains only the budget class and attachment service.
Activation is acyclic here. Tool membership is a positive edge. A route without
the required input modality inhibits only the image entry.
"""
from dataclasses import asdict

import z3

from .graph import Snapshot
from .host import DOMAIN, Request, Unknown

LOW, ATTACHED = z3.Bools("low_budget attachments")
# Local interface declarations derived from ToolFs.apply and assertImageCapableRoute.
# The model information is fixed by the host, never supplied by the candidate.
ENTRIES = {"read": ("read", False, None), "read_image": ("readImage", True, "image")}
CAPABILITIES = {"vision-model": {"text", "image"}, "vision-alt": {"text", "image"},
                "text-model": {"text"}}


def compile_reach(graph: Snapshot) -> dict[str, z3.BoolRef]:
    tools, routes = graph.plugins["tool-fs"], graph.plugins["route-policy"]
    reach = {}
    for name, (flag, needs_store, modality) in ENTRIES.items():
        if not tools[flag]:
            continue
        supplied = ATTACHED if needs_store else z3.BoolVal(True)
        blocked = [LOW if tier == "low" else z3.Not(LOW)
                   for tier, model in routes.items()
                   if modality and modality not in CAPABILITIES[model]]
        reach[name] = z3.simplify(z3.And(supplied, z3.Not(z3.Or(*blocked))))
    return reach


def _sat(expr):
    solver = z3.Solver()
    solver.set(timeout=2000)
    solver.add(expr)
    status = solver.check()
    if status == z3.unknown:
        raise Unknown(solver.reason_unknown())
    return solver.model() if status == z3.sat else None


def _values(q: Request) -> dict:
    return {LOW: q.budget == "low", ATTACHED: q.attachments}


def _holds(expr, q: Request) -> bool:
    bindings = [(k, z3.BoolVal(v)) for k, v in _values(q).items()]
    return z3.is_true(z3.simplify(z3.substitute(expr, *bindings)))


def checked(graph: Snapshot, requests: tuple[Request, ...], rows: list[dict],
            audit: list | None = None) -> dict:
    """Audit predictions against independent DSH outcomes, including negative inputs."""
    if not isinstance(rows, list) or len(rows) != len(requests):
        raise Unknown("incomplete DSH batch")
    reach = compile_reach(graph)
    comparisons = []
    for q, row in zip(requests, rows):
        predicted = _holds(reach.get(q.tool, z3.BoolVal(False)), q)
        actual = None
        if isinstance(row, dict) and all(row.get(k) == v for k, v in asdict(q).items()):
            if row.get("outcome") in ("returned", "missing"):
                actual = row["outcome"] == "returned"
            elif (q.tool == "read_image" and row.get("outcome") == "error"
                  and row.get("code") == "MODEL_DOES_NOT_SUPPORT_IMAGES"):
                actual = False
        comparisons.append({**asdict(q), "predicted_return": predicted, "observed_return": actual})
    if audit is not None:
        audit.extend(comparisons)
    results = {}
    for q, row, comparison in zip(requests, rows, comparisons):
        if not isinstance(row, dict) or any(row.get(k) != v for k, v in asdict(q).items()):
            raise Unknown(f"request mismatch: {q}")
        model = graph.plugins["route-policy"][q.budget]
        if row.get("model") != model or not isinstance(row.get("registered"), list):
            raise Unknown(f"missing registry or inconsistent route: {q}")
        registered = q.tool in row["registered"]
        flag, needs_store, _ = ENTRIES[q.tool]
        if registered != (graph.plugins["tool-fs"][flag] and (q.attachments or not needs_store)):
            raise Unknown(f"registry disagreement: {q}")
        if registered and q.tool == "read_image" and row.get("resolved") != model:
            raise Unknown(f"unverified model resolution: {q}")
        actual = comparison["observed_return"]
        if (actual is None or registered != (row.get("outcome") != "missing")
                or (actual and type(row.get("correct")) is not bool)):
            raise Unknown(f"unclassified host response for {q}: {row.get('code')}")
        if actual != comparison["predicted_return"]:
            raise Unknown(f"symbolic/host disagreement: {q}")
        results[q] = row
    return results


def difference(parent: Snapshot, candidate: Snapshot) -> tuple[Request, dict] | None:
    """Find an old reachable entry lost under the same external conditions."""
    new = compile_reach(candidate)
    for name, old in compile_reach(parent).items():
        loss = z3.And(old, z3.Not(new.get(name, z3.BoolVal(False))))
        model = _sat(loss)
        if model is None:
            continue
        witness = Request(name, "low" if z3.is_true(model.eval(LOW, model_completion=True))
                          else "normal", z3.is_true(model.eval(ATTACHED, model_completion=True)))
        if witness not in DOMAIN:
            raise Unknown("could not concretize the loss")
        # As in the pilot, remove a literal only if the remaining cube implies loss.
        cube = _values(witness)
        for key in list(cube):
            rest = [k == v for k, v in cube.items() if not k.eq(key)]
            if _sat(z3.And(*rest, z3.Not(loss))) is None:
                del cube[key]
        return witness, {str(k): v for k, v in cube.items()}
    return None
