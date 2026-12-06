# GUI-Control MCP: TIA Portal V18 → WinCC Classic 7.4

MCP server that reads a TIA project through **Openness**, reads/writes a WinCC Classic project
through its **COM interfaces**, and keeps GUI tools (background screenshots/clicks) for
verification and fallback. Work only on copies of projects.

## Pieces
| Path | What |
|---|---|
| `gui_mcp/server.py`, `background.py`, `guard.py` | GUI tools: windows, UI tree, background screenshots/clicks, safety guard |
| `tia_reader/TiaReader.cs` (`build.ps1`) | Read-only Openness exporter: blocks, memory layout, PLC IPs, DB/UDT SimaticML |
| `gui_mcp/tia_model.py` | Runs TiaReader, parses SimaticML into the model |
| `gui_mcp/model.py` | Member model, S7 standard-access offsets, WinCC type/address mapping |
| `gui_mcp/wincc_tags.py` | WinCC tags: live via Configuration Studio COM, or from a CS export file |
| `gui_mcp/audit.py` | PLC vs WinCC comparison table |
| `app_quirks.json` | Per-app GUI quirks (TIA tree takes physical click coordinates) |

## Verified facts (spikes, 2026-12-06)
- **Openness** needs the user in *Siemens TIA Openness* **and a fresh Windows sign-in**.
  Headless open of the project takes ~100 s; no access prompt appeared.
- **SimaticML has no offsets** → `model.layout()` computes them (checked against the TIA editor).
  `PlcBlock.MemoryLayout` gives Standard/Optimized directly.
- **Configuration Studio COM** (`ConfigStudio.Application`): every `Dispatch` is a new hidden
  instance; `NavigationTree`/`DataGrid` fail (E_FAIL) until `Visible = True`. Grid columns are
  UI-language captions (English expected).
- **WinCC S7 address syntax**: Bool `DB1,D10.1`, Int/Word `DB1,DBW12`, Real `DB1,DD6`.
- **Graphics Designer COM** (`Grafexe.Application`): `AddHMIObject` fails (E_FAIL) unless the
  application is `Visible = True`. Then `Documents.Add`, `AddHMIObject(name, "HMIIOField")`,
  `Properties("OutputValue").CreateDynamic(0, tag)`, `SaveAs(<project>\GraCS\X.pdl)` work.
  Valid type names: `app.DefaultHMIObjects` (36, e.g. HMIIOField, HMICircle, HMIBarGraph, HMIButton).
- WinCC opens projects through a share (`\\HOST\WinCC_Project_<name>[_n]`); the window title alone
  does not tell a copy from the original → resolve the share path (`Get-SmbShare`) before writing.

## Tests
```
set PYTHONPATH=C:\GUI-Control-MCP
.venv\Scripts\python.exe -m unittest tests.test_model tests.test_guard
.venv\Scripts\python.exe tests\smoke_background.py
.venv\Scripts\python.exe tests\smoke_errors.py
```

## Setup on another machine / account

Requirements: Windows, Python 3.12+ (64-bit), git. For the TIA side: TIA Portal V18 with Openness,
and the Windows user in the group "Siemens TIA Openness" (sign out and in after adding). For the
WinCC side: WinCC Classic 7.4 on the same machine.

```powershell
git clone <repo-url> C:\GUI-Control-MCP
cd C:\GUI-Control-MCP
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
powershell -ExecutionPolicy Bypass -File tia_reader\build.ps1     # builds tia_reader\bin\TiaReader.exe
claude mcp add --scope user gui-control -- C:\GUI-Control-MCP\.venv\Scripts\python.exe -m gui_mcp.server
```

Then restart Claude Code (or `/mcp` → reconnect) and check `/mcp` lists **gui-control**.
Not in git (machine-local): `.venv/`, `logs/`, `backups/`, `tia_reader/bin/`.
Safety rules live in `guard_rules.json` (generator writes only to `*_AUDIT_COPY_*` / `*_WORK_*` project folders).
