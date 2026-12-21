"""A per-day log of what the agent did with the arm (one JSON object per line).

It exists so that agents which did not take the actions themselves (a verifier, a replanner
after a failure) can read what happened, and so you can audit a session afterwards.
Reading never moves the arm. Logging failures are swallowed: the journal must never be the
reason a tool call fails.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime

from . import config

_lock = threading.Lock()
_MAX_TEXT = 600


def _path():
    return config.home() / "sessions" / f"{datetime.now():%Y-%m-%d}.jsonl"


def _short(value, limit: int = _MAX_TEXT):
    text = json.dumps(value, default=str, separators=(",", ":"))
    return value if len(text) <= limit else text[:limit] + "...(truncated)"


def record(tool: str, args: dict, ok: bool, summary) -> None:
    entry = {"time": datetime.now().isoformat(timespec="seconds"), "unix": round(time.time(), 2),
             "tool": tool, "ok": ok, "args": _short(args), "summary": _short(summary)}
    try:
        path = _path()
        with _lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a") as fh:
                fh.write(json.dumps(entry, default=str) + "\n")
    except OSError:
        pass


def recent(n: int = 15, tools: set[str] | None = None) -> list[dict]:
    """The last n entries, oldest first. Reads today's file, then yesterday's if needed."""
    out: list[dict] = []
    files = sorted((config.home() / "sessions").glob("*.jsonl"), reverse=True)[:2]
    for path in files:
        try:
            lines = path.read_text().splitlines()
        except OSError:
            continue
        for line in reversed(lines):
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if tools is None or entry.get("tool") in tools:
                out.append(entry)
            if len(out) >= n:
                return out[::-1]
    return out[::-1]
