"""DeepSeek Flash, peak CNY rates. Charge in millionths of a yuan, reserve before I/O."""
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

import httpx
from dotenv import dotenv_values

from .host import Unknown

LIMIT = 5_000_000
MAX_OUTPUT = 1536
MODEL = "deepseek-flash"
URL = "https://api.deepseek.com/chat/completions"


class Budget:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.execute("CREATE TABLE IF NOT EXISTS calls (id TEXT PRIMARY KEY, cost INTEGER, usage TEXT)")

    def spent(self):
        return self.db.execute("SELECT COALESCE(SUM(cost),0) FROM calls").fetchone()[0]

    def reserve(self, messages):
        # UTF-8 bytes upper-bound text tokens. Include chat framing and rounding headroom.
        size = len(json.dumps(messages, ensure_ascii=False).encode()) + 128 * len(messages) + 1024
        amount = 2 * size + 8 * MAX_OUTPUT
        key = uuid4().hex
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.spent() + amount > LIMIT:
                raise Unknown("5 CNY budget reached; request not sent")
            self.db.execute("INSERT INTO calls VALUES (?, ?, NULL)", (key, amount))
        return key

    def settle(self, key, usage):
        prompt, answer = usage["prompt_tokens"], usage["completion_tokens"]
        hits = usage.get("prompt_cache_hit_tokens", 0)
        if any(type(n) is not int or n < 0 for n in (prompt, answer, hits)) or hits > prompt:
            raise Unknown("invalid token accounting")
        cost = 2 * (prompt - hits) + (hits + 24) // 25 + 8 * answer
        with self.db:
            self.db.execute("UPDATE calls SET cost=?, usage=? WHERE id=? AND usage IS NULL",
                            (cost, json.dumps(usage), key))
        return cost


def complete(messages, budget):
    config = dotenv_values(".env", interpolate=False)
    if (config.get("MODEL") != MODEL or not config.get("MODEL_API_KEY")
            or config.get("BASE_URL", "").rstrip("/") not in (URL.split("/chat")[0], "https://api.deepseek.com/v1")):
        raise Unknown("expected official DeepSeek Flash configuration in .env")
    request = dict(model=MODEL, messages=messages, max_tokens=MAX_OUTPUT, temperature=0,
                   thinking={"type": "disabled"}, response_format={"type": "json_object"})
    key = budget.reserve(messages)
    try:
        response = httpx.post(URL, headers={"Authorization": "Bearer " + config["MODEL_API_KEY"]},
                              json=request, timeout=55, follow_redirects=False, trust_env=False)
        response.raise_for_status()
        data = response.json()
        cost = budget.settle(key, data["usage"])
        return dict(reply=data["choices"][0]["message"]["content"], usage=data["usage"],
                    model=data["model"], call=key, micro_cny_upper=cost)
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
        code = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__
        raise Unknown(f"DeepSeek call {key} failed ({code}); see budget ledger") from None
