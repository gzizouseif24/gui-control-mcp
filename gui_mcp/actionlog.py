"""Append-only action log: one JSON object per line in logs/actions.jsonl."""
from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = ROOT / "logs"
SHOT_DIR = LOG_DIR / "shots"
LOG_FILE = LOG_DIR / "actions.jsonl"

_lock = threading.Lock()


def now_stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]


def log_action(tool: str, *, window: str | None = None, target: str | None = None,
               outcome: str = "ok", **details) -> None:
    """Record one tool call. `outcome` is ok / blocked / confirmed / error."""
    entry = {
        "time": datetime.now().isoformat(timespec="milliseconds"),
        "tool": tool,
        "window": window,
        "target": target,
        "outcome": outcome,
        **{k: v for k, v in details.items() if v is not None},
    }
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    with _lock, LOG_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
