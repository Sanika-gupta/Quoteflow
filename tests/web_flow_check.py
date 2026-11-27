"""End-to-end web flow against a running QuoteFlow: login, edit, publish, client accept, invoice, paid, lock.

Usage: python tests/web_flow_check.py <base_url> <email> <password> <proposal_id> <token>
"""
import asyncio
import json
import re
import sys

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

base, email, pw, pid, token = sys.argv[1].rstrip("/"), sys.argv[2], sys.argv[3], int(sys.argv[4]), sys.argv[5]
fl = httpx.Client(base_url=base, follow_redirects=True, timeout=90)
r = fl.post("/login", data={"email": email, "password": "wrong"}); assert r.status_code == 400, r.status_code
r = fl.post("/login", data={"email": email, "password": pw}); assert "Proposals" in r.text, r.text[:300]
print("login ok; dashboard shows Acme:", "Acme website v2" in r.text)
r = fl.get(f"/proposals/{pid}/edit"); assert r.status_code == 200 and "Drafted by your Claude" in r.text
form = {"title": "Acme website v2", "client_name": "Acme Corp", "client_email": "", "intro": "Hello Acme",
        "scope": "- New homepage\n- Blog", "timeline": "- Week 1", "terms": "50% advance", "valid_until": "",
        "pkg0_name": "Basic", "pkg0_price": "45000", "pkg0_description": "Starter", "pkg0_deliverables": "3 pages\n1 revision",
        "pkg1_name": "Standard", "pkg1_price": "80000", "pkg1_description": "", "pkg1_deliverables": "5 pages",
        "pkg2_name": "", "pkg2_price": "", "pkg2_description": "", "pkg2_deliverables": "",
        "pkg3_name": "", "pkg3_price": "", "pkg3_description": "", "pkg3_deliverables": "", "action": "publish"}
r = fl.post(f"/proposals/{pid}/edit", data=form); assert "Published" in r.text, r.text[:500]
slug = re.search(r"/p/([A-Za-z0-9_\-]+)\"", r.text).group(1)
print("edited + published; 2 packages now; slug", slug)
# bad edit -> validation error
bad = dict(form, pkg0_name="", pkg1_name="", action="save")
r = fl.post(f"/proposals/{pid}/edit", data=bad); print("empty packages rejected:", r.status_code == 400)

cl = httpx.Client(base_url=base, follow_redirects=True, timeout=90)  # the client, not logged in
r = cl.get(f"/p/{slug}"); assert "₹45,000" in r.text and "₹80,000" in r.text
cl.get(f"/p/{slug}")
r = fl.get(f"/p/{slug}"); assert "previewing your own" in r.text
r = fl.get("/dashboard"); print("visits shown:", "2 page visits" in r.text)
r = cl.post(f"/p/{slug}/accept", data={"package_index": "1", "name": "Priya", "agree": ""}); print("no-agree rejected:", r.status_code == 400)
r = cl.post(f"/p/{slug}/accept", data={"package_index": "7", "name": "Priya", "agree": "1"}); print("bad package rejected:", r.status_code == 400)
r = cl.post(f"/p/{slug}/accept", data={"package_index": "1", "name": "Priya Sharma", "agree": "1"})
assert "Invoice" in r.text and "₹80,000" in r.text and "<svg" in r.text, r.text[:400]
print("accepted -> invoice with UPI QR:", re.search(r"QF-\d{4}-\d{4}", r.text).group(0))
r = cl.post(f"/p/{slug}/accept", data={"package_index": "0", "name": "Someone", "agree": "1"}); print("second accept rejected:", r.status_code == 400)
# freelancer edits after acceptance must fail (web + MCP)
r = fl.post(f"/proposals/{pid}/edit", data=dict(form, pkg1_price="1", action="save")); print("web edit after accept blocked:", r.status_code == 400)
r = fl.get(f"/proposals/{pid}/edit"); assert "Accepted ✓" in r.text and "₹80,000" in r.text


async def mcp_checks():
    async with streamablehttp_client(f"{base}/mcp", headers={"Authorization": f"Bearer {token}"}) as (rd, wr, _):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            res = await s.call_tool("update_proposal", {"proposal_id": pid, "title": "hack"})
            print("MCP edit after accept blocked:", res.isError)
            res = await s.call_tool("get_proposal", {"proposal_id": pid})
            d = json.loads(res.content[0].text)
            print("MCP sees acceptance:", d["status"], d["accepted"]["package"], d["accepted"]["amount_inr"], d["accepted"]["by"])
            res = await s.call_tool("mark_paid", {"proposal_id": pid})
            print("MCP mark_paid:", json.loads(res.content[0].text)["status"])
asyncio.run(mcp_checks())
r = cl.get(f"/p/{slug}/invoice"); print("invoice shows paid:", "Payment received" in r.text)
r = fl.get("/dashboard"); print("dashboard won/paid:", "₹80,000" in r.text)
# token regenerate revokes old token
r = fl.post("/connect/regenerate"); new = re.search(r"Bearer (qf_[A-Za-z0-9_\-]+)", r.text).group(1)


async def old_dead():
    async with streamablehttp_client(f"{base}/mcp", headers={"Authorization": f"Bearer {token}"}) as (rd, wr, _):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            print("old token revoked:", (await s.call_tool("list_proposals", {})).isError)
    async with streamablehttp_client(f"{base}/mcp", headers={"Authorization": f"Bearer {new}"}) as (rd, wr, _):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            print("new token works:", not (await s.call_tool("list_proposals", {})).isError)
asyncio.run(old_dead())
r = fl.get("/connect"); print("token not shown again:", new not in r.text)
# second user can't see first user's proposals
other = httpx.Client(base_url=base, follow_redirects=True, timeout=90)
import secrets
other.post("/signup", data={"name": "Other", "email": f"o{secrets.token_hex(3)}@x.com", "password": "password123"})
print("other user blocked from edit page:", other.get(f"/proposals/{pid}/edit").status_code == 404)
print("ALL WEB CHECKS DONE")
