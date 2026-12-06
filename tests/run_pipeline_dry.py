import asyncio, sys
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
def text(r): return "\n".join(c.text for c in r.content if getattr(c, "type", "") == "text")
async def main():
    p = StdioServerParameters(command=sys.executable, args=["-m", "gui_mcp.server"], cwd=r"C:\GUI-Control-MCP")
    async with stdio_client(p) as (r, w), ClientSession(r, w) as s:
        await s.initialize()
        for name, args in [("tia_read_model", {"project_path": r"C:\seif\vame_AUDIT_COPY_20261205\Projet-vame\Projet-vame.ap18"}),
                           ("wincc_read_tags", {}), ("audit_compare", {"db_names": ["DB_HMI"]}),
                           ("wincc_plan", {"db_name": "DB_HMI"})]:
            res = await s.call_tool(name, args)
            out = text(res)
            print(f"===== {name}\n" + (out if name != "audit_compare" else out.splitlines()[0]))
            if name == "wincc_plan":
                pid = out.split()[0].split("=")[1]
        res = await s.call_tool("wincc_apply", {"plan_id": pid})
        print("===== wincc_apply (unconfirmed)\n" + text(res))
asyncio.run(main())
