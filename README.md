# QuoteFlow

**Your Claude writes the proposal. QuoteFlow gets it accepted and paid.**

QuoteFlow is a proposal-to-payment app for freelancers and small agencies in India. The freelancer's own
Claude (connected through MCP) writes the proposal; QuoteFlow stores it, lets the freelancer edit it, hosts
a client page where the client picks one package and accepts, and generates a UPI invoice.

There is **no AI inside this app** and no AI API keys anywhere. Claude does the thinking on the customer's
own Claude plan; QuoteFlow only stores, edits, serves and tracks.

## Flow
1. Freelancer asks Claude: "Use QuoteFlow to make a proposal for Acme's website, 3 packages, ₹40k-₹1.2L".
2. Claude calls `create_proposal` → a draft appears on the QuoteFlow dashboard.
3. Freelancer edits text/prices and publishes → gets a client link.
4. Client opens the link (page visits are counted), picks exactly one package, types their name, accepts.
   The accepted package, price, name and time are frozen; the proposal is locked.
5. An invoice with a UPI QR (`upi://pay` string, no gateway) is generated. Freelancer marks it paid manually.

## MCP tools
| Tool | What it does |
|---|---|
| `create_proposal` | Save a new draft proposal with 1-4 packages (prices in whole rupees) |
| `update_proposal` | Change fields of a proposal (blocked once accepted) |
| `list_proposals` | List proposals with status and page visits |
| `get_proposal` | Full details, status, acceptance and invoice info |
| `mark_paid` | Mark an accepted proposal's invoice as paid |

Endpoint: `https://<host>/mcp` with header `Authorization: Bearer qf_...`, or the private link
`https://<host>/mcp/qf_...` (Streamable HTTP, stateless). Each user's key is shown once and stored only as a
SHA-256 hash; regenerating it revokes the old one. Keys are redacted from access logs.

## Stack
One FastAPI process serves the web pages (Jinja templates) and the MCP server (official `mcp` Python SDK).
SQLAlchemy with Postgres (Supabase) in production, SQLite locally.

## Run locally
```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
DEMO_EMAIL=demo@quoteflow.app DEMO_PASSWORD=demo12345 DEMO_MCP_TOKEN=qf_localtest_123456789012345 \
  uvicorn app.main:app --reload
# in another terminal: real MCP client + full web flow checks
python tests/mcp_client_check.py http://localhost:8000 qf_localtest_123456789012345
python tests/web_flow_check.py http://localhost:8000 demo@quoteflow.app demo12345 <proposal_id printed above> qf_localtest_123456789012345
```

See `DEPLOY.md` for Supabase + Render.
