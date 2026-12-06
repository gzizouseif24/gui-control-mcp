import asyncio, sys
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
async def main():
    p = StdioServerParameters(command=sys.executable, args=["-m", "gui_mcp.server"], cwd=r"C:\GUI-Control-MCP")
    async with stdio_client(p) as (r, w), ClientSession(r, w) as s:
        await s.initialize()
        res = await s.call_tool("click", {"element_id": "1:999"})
        txt = " ".join(c.text for c in res.content if getattr(c, "type", "") == "text")
        print("is_error:", getattr(res, "is_error", getattr(res, "isError", None)), "|", txt)
        print("PASS" if "Unknown element id" in txt else "FAIL")
asyncio.run(main())
