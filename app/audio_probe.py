"""Return just one native MCP audio block over stdio, without connecting to Live."""

import asyncio
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def probe(session, take, offset="0", file="range.wav"):
    entry = Path(__file__).resolve().with_name("companion.py")
    params = StdioServerParameters(
        command=sys.executable, args=["-B", str(entry), "serve"]
    )
    async with stdio_client(params) as (reader, writer):
        async with ClientSession(reader, writer) as client:
            await client.initialize()
            result = await client.call_tool(
                "hear",
                dict(session=session, take=take, offset=float(offset), file=file),
            )
            if result.content[0].type != "audio":
                raise RuntimeError("No native audio returned. Measurements only.")
            return result.content[0].data


if __name__ == "__main__":
    print(asyncio.run(probe(*sys.argv[1:])))
