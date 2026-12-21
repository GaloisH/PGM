"""Batch real DSH requests. Each request owns fresh files and a new Cordis context."""
from dataclasses import asdict, dataclass
from itertools import product
import json
import subprocess
from tempfile import TemporaryDirectory

from .graph import Snapshot
from .prepare import PROBE, WORK


@dataclass(frozen=True)
class Request:
    tool: str
    budget: str
    attachments: bool


DOMAIN = tuple(Request(*args) for args in product(
    ("read", "read_image"), ("normal", "low"), (False, True),
))
VALIDATION = tuple(q for q in DOMAIN if q.budget == "normal" and q.attachments)


class Unknown(RuntimeError):
    """No trustworthy comparison can be made."""


def observe(snapshot: Snapshot, requests: tuple[Request, ...], *,
            texts: tuple[str, ...] | None = None) -> list[dict]:
    if not PROBE.is_file():
        raise Unknown("DSH probe missing. Run python -m pgm.prepare first.")
    batch = [{**asdict(q), "plugins": snapshot.plugins} for q in requests]
    if texts is not None:
        for row, text in zip(batch, texts, strict=True):
            row["inputText"] = text
    with TemporaryDirectory(dir=WORK) as tmp:
        try:
            proc = subprocess.run(
                ["node", str(PROBE.resolve())], cwd=tmp, input=json.dumps(batch),
                capture_output=True, encoding="utf-8", timeout=30, check=True,
            )
            return json.loads(proc.stdout)
        except subprocess.CalledProcessError as exc:
            raise Unknown(f"DSH process failed: {exc.stderr[-1200:]}") from exc
        except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
            raise Unknown(f"DSH probe unavailable: {exc}") from exc
