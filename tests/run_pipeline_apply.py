"""Run the full pipeline through the MCP tools and APPLY the plan (user confirmed in chat)."""
import asyncio, sys
MIMIC = sys.argv[1] if len(sys.argv) > 1 else ""   # e.g. tank_filler -> process picture
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

def text(r): return "\n".join(c.text for c in r.content if getattr(c, "type", "") == "text")

async def main():
    p = StdioServerParameters(command=sys.executable, args=["-m", "gui_mcp.server"], cwd=r"C:\GUI-Control-MCP")
    async with stdio_client(p) as (r, w), ClientSession(r, w) as s:
        await s.initialize()
        steps = [("tia_read_model", {"project_path": r"C:\seif\vame_AUDIT_COPY_20261205\Projet-vame\Projet-vame.ap18"}),
                 ("wincc_read_tags", {}), ("audit_compare", {"db_names": ["DB_HMI"]}), ("wincc_plan", {"db_name": "DB_HMI", "mimic": MIMIC})]
        for name, args in steps:
            out = text(await s.call_tool(name, args))
            print(f"===== {name}\n{out.splitlines()[0] if name == 'audit_compare' else out}", flush=True)
            if name == "wincc_plan":
                pid = out.split()[0].split("=")[1]
        print("===== wincc_apply (confirmed)\n" + text(await s.call_tool("wincc_apply", {"plan_id": pid, "confirmed": True})), flush=True)

asyncio.run(main())
