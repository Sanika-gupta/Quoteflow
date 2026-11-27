"""Advance-payment flow: MCP create with advance_percent -> publish -> accept -> advance QR -> balance QR -> paid.

Usage: python tests/advance_check.py <base_url> <email> <password> <token>
"""
import asyncio
import json
import re
import sys

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

base, email, pw, token = sys.argv[1].rstrip("/"), sys.argv[2], sys.argv[3], sys.argv[4]
H = {"Authorization": f"Bearer {token}"}


async def call(name, args):
    async with streamablehttp_client(f"{base}/mcp", headers=H) as (r, w, _):
        async with ClientSession(r, w) as s:
            await s.initialize()
            res = await s.call_tool(name, args)
            return res.isError, (json.loads(res.content[0].text) if not res.isError else res.content[0].text)

err, d = asyncio.run(call("create_proposal", {
    "title": "ADV TEST", "client_name": "Zed", "terms": "- 50% advance to start\n- 50% on delivery",
    "advance_percent": 50, "packages": [{"name": "Basic", "price": 40000}, {"name": "Standard", "price": 75000}]}))
assert not err, d
pid = d["proposal_id"]; print("created with advance_percent:", d["advance_percent"])
err, msg = asyncio.run(call("update_proposal", {"proposal_id": pid, "advance_percent": 130}))
print("advance 130 rejected:", err)
fl = httpx.Client(base_url=base, follow_redirects=True, timeout=90)
fl.post("/login", data={"email": email, "password": pw})
r = fl.get(f"/proposals/{pid}/edit"); assert 'name="advance_percent"' in r.text and 'value="50"' in r.text
form = {"title": "ADV TEST", "client_name": "Zed", "client_email": "", "intro": "", "scope": "", "timeline": "",
        "terms": "- 50% advance to start\n- 50% on delivery", "valid_until": "", "advance_percent": "50",
        "pkg0_name": "Basic", "pkg0_price": "40000", "pkg1_name": "Standard", "pkg1_price": "75000", "action": "publish"}
r = fl.post(f"/proposals/{pid}/edit", data=form); slug = re.search(r"/p/([A-Za-z0-9_\-]+)\"", r.text).group(1)
cl = httpx.Client(base_url=base, follow_redirects=True, timeout=90)
r = cl.get(f"/p/{slug}"); print("client page shows payment note:", "50% advance" in r.text)
r = cl.post(f"/p/{slug}/accept", data={"package_index": "1", "name": "Zed Kumar", "agree": "1"})
print("invoice: total 75k, advance due 37.5k:", "₹75,000" in r.text and "Pay ₹37,500 by UPI" in r.text,
      "| bullets:", "<li>50% advance to start</li>" in r.text, "| QR am=37500:", "Advance due now (50%)" in r.text)
err, d = asyncio.run(call("get_proposal", {"proposal_id": pid}))
print("MCP now_due:", d["accepted"]["now_due"], "advance/balance:", d["accepted"]["advance_inr"], d["accepted"]["balance_inr"])
err, d = asyncio.run(call("mark_paid", {"proposal_id": pid})); print("mark_paid #1:", d["recorded"], d["status"])
r = cl.get(f"/p/{slug}/invoice"); print("invoice now asks balance:", "Pay ₹37,500 by UPI" in r.text and "Balance due on delivery" in r.text)
r = fl.get("/dashboard"); print("dashboard shows Advance paid:", "Advance paid" in r.text)
err, d = asyncio.run(call("mark_paid", {"proposal_id": pid})); print("mark_paid #2:", d["recorded"], d["status"])
err, msg = asyncio.run(call("mark_paid", {"proposal_id": pid})); print("mark_paid #3 rejected:", err)
r = fl.post(f"/proposals/{pid}/paid", data={"paid": "0"}); print("undo -> advance_paid:", "Advance paid" in r.text)
r = cl.get(f"/p/{slug}/invoice"); print("invoice back to balance:", "Balance due on delivery" in r.text)
r = fl.post(f"/proposals/{pid}/delete"); print("accepted proposal deleted:", fl.get(f"/proposals/{pid}/edit").status_code == 404)
print("ADVANCE CHECKS DONE")
