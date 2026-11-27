"""Real MCP client check against a running QuoteFlow (local or deployed).

Usage: python tests/mcp_client_check.py <base_url> <token>
Exercises: header auth, path auth, bad token, create -> list -> update -> get.
"""
import asyncio
import json
import sys

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client


async def run(url, headers=None, label=""):
    async with streamablehttp_client(url, headers=headers or {}) as (r, w, _):
        async with ClientSession(r, w) as s:
            init = await s.initialize()
            tools = await s.list_tools()
            print(f"[{label}] server={init.serverInfo.name} tools={[t.name for t in tools.tools]}")
            return s, init


async def main(base, token):
    # 1) header auth: full flow
    async with streamablehttp_client(f"{base}/mcp", headers={"Authorization": f"Bearer {token}"}) as (r, w, _):
        async with ClientSession(r, w) as s:
            init = await s.initialize()
            names = [t.name for t in (await s.list_tools()).tools]
            print("[header] server:", init.serverInfo.name, "| tools:", names)
            res = await s.call_tool("create_proposal", {
                "title": "Website redesign for Acme Corp", "client_name": "Acme Corp",
                "intro": "Thanks for the call.", "scope": "- New homepage\n- Blog",
                "timeline": "- Week 1: design\n- Week 2: build", "terms": "50% advance",
                "packages": [
                    {"name": "Basic", "price": 40000, "description": "Starter", "deliverables": ["3 pages"]},
                    {"name": "Standard", "price": 75000, "deliverables": ["5 pages", "Blog"]},
                    {"name": "Premium", "price": 120000, "deliverables": ["Everything", "SEO"]},
                ]})
            assert not res.isError, res.content
            created = json.loads(res.content[0].text)
            print("[header] created:", created["proposal_id"], created["status"], created["edit_url"])
            pid = created["proposal_id"]
            res = await s.call_tool("update_proposal", {"proposal_id": pid, "title": "Acme website v2"})
            assert not res.isError and json.loads(res.content[0].text)["title"] == "Acme website v2"
            res = await s.call_tool("list_proposals", {})
            print("[header] list count:", json.loads(res.content[0].text)["count"])
            res = await s.call_tool("get_proposal", {"proposal_id": pid})
            assert json.loads(res.content[0].text)["scope"].startswith("- New homepage")
            res = await s.call_tool("get_proposal", {"proposal_id": 999999})
            print("[header] other/missing proposal -> isError:", res.isError)
            res = await s.call_tool("mark_paid", {"proposal_id": pid})
            print("[header] mark_paid on unaccepted -> isError:", res.isError, res.content[0].text[:80])
    # 2) path auth
    async with streamablehttp_client(f"{base}/mcp/{token}") as (r, w, _):
        async with ClientSession(r, w) as s:
            await s.initialize()
            res = await s.call_tool("list_proposals", {})
            print("[path] list ok, isError:", res.isError)
    # 3) bad token -> tool error
    async with streamablehttp_client(f"{base}/mcp", headers={"Authorization": "Bearer qf_wrong"}) as (r, w, _):
        async with ClientSession(r, w) as s:
            await s.initialize()
            res = await s.call_tool("list_proposals", {})
            print("[bad token] isError:", res.isError, "|", res.content[0].text[:70])
    # 4) no token -> 401
    code = httpx.post(f"{base}/mcp", json={}).status_code
    print("[no token] HTTP", code)
    return pid


if __name__ == "__main__":
    print("PID", asyncio.run(main(sys.argv[1].rstrip("/"), sys.argv[2])))
