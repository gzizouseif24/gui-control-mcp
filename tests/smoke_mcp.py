"""End-to-end smoke test over MCP stdio, against a throw-away Notepad window.

    .venv\\Scripts\\python.exe tests\\smoke_mcp.py

Checks: list_windows, focus_window, get_ui_tree (uia + win32), screenshot,
type_text, press_keys, click, and that the guard blocks Delete / Alt+F4.
Notepad is opened by the test and killed at the end (nothing is saved).
"""
import asyncio
import subprocess
import sys
import time
from pathlib import Path

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

ROOT = Path(__file__).resolve().parent.parent


def text_of(result) -> str:
    return "\n".join(c.text for c in result.content if getattr(c, "type", "") == "text")


async def main() -> int:
    before = {int(l.split(",")[1].strip('"')) for l in subprocess.run(
        ["tasklist", "/FI", "IMAGENAME eq notepad.exe", "/FO", "CSV", "/NH"],
        capture_output=True, text=True).stdout.splitlines() if l.startswith('"')}
    subprocess.Popen(["notepad.exe"])
    time.sleep(2.5)

    params = StdioServerParameters(command=sys.executable, args=["-m", "gui_mcp.server"], cwd=str(ROOT))
    failures = []

    def check(cond, label):
        print(("PASS " if cond else "FAIL ") + label)
        if not cond:
            failures.append(label)

    async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
        await s.initialize()
        tools = {t.name for t in (await s.list_tools()).tools}
        check({"list_windows", "focus_window", "screenshot", "get_ui_tree", "click", "type_text",
               "press_keys"} <= tools, f"tools exposed: {sorted(tools)}")

        res = await s.call_tool("list_windows", {"title_contains": "notepad"})
        wins = (getattr(res, "structured_content", None) or {}).get("result", [])
        if not wins:
            res = await s.call_tool("list_windows", {"title_contains": "bloc-notes"})
            wins = (getattr(res, "structured_content", None) or {}).get("result", [])
        check(bool(wins), f"list_windows finds Notepad: {[w['title'] for w in wins]}")
        if not wins:
            return 1
        h = wins[0]["handle"]

        check("Focused" in text_of(await s.call_tool("focus_window", {"handle": h})), "focus_window")

        tree = text_of(await s.call_tool("get_ui_tree", {"handle": h, "max_depth": 8}))
        print("\n".join(tree.splitlines()[:12]))
        check("nodes=" in tree and ("Document" in tree or "Edit" in tree), "get_ui_tree (uia) lists the text area")
        t32 = text_of(await s.call_tool("get_ui_tree", {"handle": h, "backend": "win32"}))
        check("backend=win32" in t32, "get_ui_tree (win32)")

        shot = await s.call_tool("screenshot", {"handle": h, "max_width": 800})
        check(any(getattr(c, "type", "") == "image" for c in shot.content) and "shot_id=" in text_of(shot),
              "screenshot returns image + shot_id")

        out = text_of(await s.call_tool("type_text", {"text": "Hello {WinCC} 50% + (test)"}))
        check(out.startswith("Typed 26"), f"type_text: {out}")

        out = text_of(await s.call_tool("press_keys", {"keys": ["ctrl+a"]}))
        check(out.startswith("Pressed"), "press_keys ctrl+a")
        out = text_of(await s.call_tool("press_keys", {"keys": ["delete"]}))
        check(out.startswith("BLOCKED (destructive)"), f"guard blocks Delete: {out[:60]}")
        out = text_of(await s.call_tool("press_keys", {"keys": ["alt+f4"]}))
        check(out.startswith("BLOCKED (close)"), f"guard blocks Alt+F4: {out[:60]}")

        bad = await s.call_tool("click", {"x": 200, "y": 200, "shot_id": "s999"})
        check(bad.isError and "Unknown shot_id" in text_of(bad), "click rejects unknown shot_id")
        # Click inside the text area (centre of the window screenshot).
        sid = text_of(shot).split()[0].split("=")[1]
        out = text_of(await s.call_tool("click", {"x": 400, "y": 300, "shot_id": sid}))
        check(out.startswith("Clicked"), f"click by shot coords: {out[:90]}")

    # Clean up: kill only the Notepad we started, without saving.
    after = {int(l.split(",")[1].strip('"')) for l in subprocess.run(
        ["tasklist", "/FI", "IMAGENAME eq notepad.exe", "/FO", "CSV", "/NH"],
        capture_output=True, text=True).stdout.splitlines() if l.startswith('"')}
    for pid in after - before:
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)

    print(f"\n{'ALL PASSED' if not failures else f'{len(failures)} FAILED'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
