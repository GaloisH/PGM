"""Ordered configuration patches for the fixture and the repository agent."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, dataclass


@dataclass
class Snapshot:
    version: int
    plugins: dict[str, dict]


def initial_graph() -> Snapshot:
    return Snapshot(1, {
        "tool-fs": {"read": False, "readImage": True},
        "route-policy": {"normal": "vision-model", "low": "vision-model"},
    })


def coding_graph() -> Snapshot:
    graph = initial_graph()
    graph.plugins["tool-fs"].update(read=True, readLimit=120)
    graph.plugins.update({
        "search": {"limit": 40}, "context": {"chars": 5000},
        "guidance": {"instruction": "Check your fix using a focused test."},
    })
    return graph


def proposal() -> list[dict]:
    return [
        {"op": "patch", "plugin_id": "tool-fs", "config_patch": {"read": True}},
        {"op": "patch", "plugin_id": "route-policy", "config_patch": {"low": "text-model"}},
    ]


def preview(base: Snapshot, ops: list[dict]) -> Snapshot:
    if not isinstance(ops, list) or not 1 <= len(ops) <= 3:
        raise ValueError("expected one to three operations")
    nodes = deepcopy(base.plugins)
    seen = set()
    for op in ops:
        if (not isinstance(op, dict) or set(op) != {"op", "plugin_id", "config_patch"}
                or op["op"] != "patch"):
            raise ValueError("expected a configuration patch")
        pid, patch = op["plugin_id"], op["config_patch"]
        if not isinstance(pid, str) or pid not in nodes or pid in seen:
            raise ValueError(f"unknown or repeated target: {pid}")
        seen.add(pid)
        if not isinstance(patch, dict) or not patch:
            raise ValueError("empty or invalid configuration patch")
        for key, value in patch.items():
            if pid == "tool-fs" and key in ("read", "readImage") and type(value) is bool:
                nodes[pid][key] = value
            elif pid == "tool-fs" and key == "readLimit" and type(value) is int and value > 0:
                nodes[pid][key] = value
            elif ((pid, key) in (("search", "limit"), ("context", "chars"))
                  and type(value) is int and 1 <= value <= 16000):
                nodes[pid][key] = value
            elif (pid, key) == ("guidance", "instruction") and isinstance(value, str) and len(value) <= 1000:
                nodes[pid][key] = value
            elif (pid == "route-policy" and key in ("normal", "low")
                  and value in ("vision-model", "vision-alt", "text-model")):
                nodes[pid][key] = value
            else:
                raise ValueError(f"unsupported setting: {pid}.{key}")
    return Snapshot(base.version + 1, nodes)


def smoke_record(ops: list[dict]) -> dict:
    base = initial_graph()
    candidate = preview(base, ops)
    return {"status": "preview_only", "parent": asdict(base), "ops": ops,
            "candidate": asdict(candidate)}
