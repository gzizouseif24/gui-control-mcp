"""Safety guard: decides whether a click / key press needs the user's explicit yes.

Rules live in guard_rules.json (reloaded on every check, so edits apply at once).
The guard fails safe: a match anywhere (element, its named parent, window title)
blocks the action.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

RULES_FILE = Path(__file__).resolve().parent.parent / "guard_rules.json"

REASONS = {
    "plc_write": "may write to a PLC / go online / activate runtime",
    "destructive": "may delete or overwrite project data",
    "close": "closes a window, which may hold unsaved work",
}

_MODIFIERS = ("ctrl", "alt", "shift", "win")


@dataclass
class Verdict:
    allowed: bool
    category: str | None = None
    matched: str | None = None
    text: str | None = None

    def message(self) -> str:
        return (f"BLOCKED ({self.category}): {REASONS[self.category]}. Matched {self.matched!r} in "
                f"{self.text!r}. Ask the user; only after they say yes, repeat the call with confirmed=true.")


def _rules() -> dict:
    return json.loads(RULES_FILE.read_text(encoding="utf-8-sig"))


def normalize_combo(combo: str) -> str:
    """'Shift+Ctrl+S' -> 'ctrl+shift+s' (modifiers in fixed order)."""
    parts = [p.strip().lower() for p in combo.split("+") if p.strip()]
    mods = [m for m in _MODIFIERS if m in parts]
    keys = [p for p in parts if p not in _MODIFIERS]
    aliases = {"del": "delete", "escape": "esc", "return": "enter", "control": "ctrl"}
    keys = [aliases.get(k, k) for k in keys]
    return "+".join(mods + keys)


def check_texts(texts: list[str | None]) -> Verdict:
    """Check element names / window titles against the regex categories."""
    rules = _rules()["categories"]
    for text in filter(None, texts):
        for category, patterns in rules.items():
            for pat in patterns:
                if re.search(pat, text, re.IGNORECASE):
                    return Verdict(False, category, pat, text)
    return Verdict(True)


def project_writable(project_dir: str) -> tuple[bool, str]:
    """May generator tools write to this project folder? Only copies (see write_project_patterns)."""
    patterns = _rules().get("write_project_patterns", {}).get("allow", [])
    path = str(project_dir).rstrip("\\") + "\\"
    for pat in patterns:
        if re.search(pat, path, re.IGNORECASE):
            return True, pat
    return False, (f"{project_dir} is not a working copy (allowed folder patterns: {patterns}). "
                   "Copy the project into a *_AUDIT_COPY_* or *_WORK_* folder and open the copy.")


def check_combo(combo: str) -> Verdict:
    norm = normalize_combo(combo)
    for category, combos in _rules()["keys"].items():
        if norm in {normalize_combo(c) for c in combos}:
            return Verdict(False, category, norm, f"key {norm}")
    return Verdict(True)
