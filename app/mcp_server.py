"""MCP server: the plug between the customer's own Claude and QuoteFlow.

Each user has a personal connector URL:  https://<host>/mcp/<token>
The token is resolved to a user (only its SHA-256 hash is stored), and every tool
only ever sees that user's proposals. There is no AI in this file: Claude does the
writing, these tools only store, read and update records.
"""
import os

from mcp.server.fastmcp import Context, FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, Field
from sqlalchemy import select

from . import services as svc
from .db import Proposal, SessionLocal

INSTRUCTIONS = """QuoteFlow stores client proposals for freelancers and small agencies in India.
Workflow: when the user describes a client job, write a clear proposal yourself and call
create_proposal with 2-3 packages (e.g. Basic / Standard / Premium) priced in whole rupees (INR).
If the terms include an upfront advance (e.g. 50%), also pass advance_percent so the invoice matches.
The proposal is saved as a DRAFT: tell the user to open the edit_url to review, edit and publish it.
Once published, the client opens client_url, picks one package and accepts; an invoice with a
UPI QR is generated. Use get_proposal / list_proposals to report status, page visits and acceptance.
Accepted proposals are locked and cannot be edited."""

mcp = FastMCP(
    "QuoteFlow",
    instructions=INSTRUCTIONS,
    stateless_http=True,
    json_response=True,
    streamable_http_path="/",
    # Public deployment behind Render's proxy: host checks are handled by the token, not DNS-rebinding rules.
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)


class Package(BaseModel):
    name: str = Field(description="Package name, e.g. 'Basic', 'Standard', 'Premium'")
    price: int = Field(description="Price in whole Indian rupees, e.g. 45000")
    description: str = Field(default="", description="One or two sentences on who this package suits")
    deliverables: list[str] = Field(default_factory=list, description="What is included, one item per entry")


def _base_url(ctx: Context) -> str:
    env = os.environ.get("PUBLIC_BASE_URL")
    if env:
        return env.rstrip("/")
    req = ctx.request_context.request
    if req is not None:
        proto = req.headers.get("x-forwarded-proto", req.url.scheme)
        return f"{proto}://{req.headers.get('host', req.url.netloc)}"
    return ""


def _user(db, ctx: Context):
    req = ctx.request_context.request
    token = req.scope.get("qf_token") if req is not None else None
    user = svc.user_by_token(db, token)
    if user is None:
        raise ValueError("Invalid or revoked QuoteFlow connector link. Generate a new one from your QuoteFlow dashboard.")
    return user


def _own(db, user, proposal_id: int) -> Proposal:
    p = db.scalar(select(Proposal).where(Proposal.id == proposal_id, Proposal.user_id == user.id))
    if p is None:
        raise ValueError(f"No proposal {proposal_id} in your account.")
    return p


@mcp.tool()
def create_proposal(
    ctx: Context,
    title: str,
    client_name: str,
    packages: list[Package],
    intro: str = "",
    scope: str = "",
    timeline: str = "",
    terms: str = "",
    client_email: str = "",
    valid_days: int = 14,
    advance_percent: int = 0,
) -> dict:
    """Save a new client proposal as a draft in the user's QuoteFlow account.

    title: short proposal title, e.g. 'Website redesign for Acme'.
    intro: 2-4 sentence opening addressed to the client.
    scope: what will be done (plain text; use '- ' bullet lines).
    timeline: milestones and dates (plain text; '- ' bullet lines).
    terms: payment terms, revisions, etc. (plain text).
    packages: 1-4 packages; clients choose exactly one. Prices are whole rupees.
    valid_days: how many days the client has to accept (default 14).
    advance_percent: if the terms ask for an advance (e.g. "50% advance"), set it (e.g. 50) so the invoice
      asks for the advance first and the balance later. 0 = one payment of the full amount.
    Returns edit_url (for the user to review/publish) and the proposal_id.
    """
    with SessionLocal() as db:
        user = _user(db, ctx)
        try:
            p = svc.create_proposal(db, user, title=title, client_name=client_name, packages=packages,
                                    intro=intro, scope=scope, timeline=timeline, terms=terms,
                                    client_email=client_email, valid_days=valid_days,
                                    advance_percent=advance_percent)
        except svc.ProposalError as e:
            raise ValueError(str(e))
        out = svc.summary(p, _base_url(ctx))
        out["next_step"] = "Saved as draft. Open edit_url to review, edit and publish, then share client_url with the client."
        return out


@mcp.tool()
def update_proposal(
    ctx: Context,
    proposal_id: int,
    title: str | None = None,
    client_name: str | None = None,
    intro: str | None = None,
    scope: str | None = None,
    timeline: str | None = None,
    terms: str | None = None,
    client_email: str | None = None,
    packages: list[Package] | None = None,
    valid_until: str | None = None,
    advance_percent: int | None = None,
) -> dict:
    """Change an existing proposal. Only pass the fields you want to change.
    If packages is given, it replaces the whole package list. valid_until is YYYY-MM-DD.
    advance_percent: 0-100, the share the client pays upfront (0 = full amount in one payment).
    Accepted proposals are locked and cannot be changed."""
    with SessionLocal() as db:
        user = _user(db, ctx)
        p = _own(db, user, proposal_id)
        try:
            svc.update_proposal(db, p, title=title, client_name=client_name, intro=intro, scope=scope,
                                timeline=timeline, terms=terms, client_email=client_email,
                                packages=packages, valid_until=valid_until,
                                advance_percent=advance_percent)
        except svc.ProposalError as e:
            raise ValueError(str(e))
        return svc.summary(p, _base_url(ctx))


@mcp.tool()
def list_proposals(ctx: Context, status: str | None = None) -> dict:
    """List the user's proposals, newest first, with status (draft, sent, viewed, accepted, advance_paid, paid)
    and page visits. Optionally filter by one status."""
    with SessionLocal() as db:
        user = _user(db, ctx)
        rows = db.scalars(select(Proposal).where(Proposal.user_id == user.id).order_by(Proposal.created_at.desc())).all()
        base = _base_url(ctx)
        out = [svc.summary(p, base) for p in rows]
        if status:
            out = [d for d in out if d["status"] == status.lower().strip()]
        return {"count": len(out), "proposals": out}


@mcp.tool()
def get_proposal(ctx: Context, proposal_id: int) -> dict:
    """Full details of one proposal: content, packages, status, page visits, and acceptance/invoice info."""
    with SessionLocal() as db:
        user = _user(db, ctx)
        p = _own(db, user, proposal_id)
        d = svc.summary(p, _base_url(ctx))
        d.update({"intro": p.intro, "scope": p.scope, "timeline": p.timeline, "terms": p.terms,
                  "client_email": p.client_email, "packages_full": p.packages})
        return d


@mcp.tool()
def mark_paid(ctx: Context, proposal_id: int) -> dict:
    """Record the next payment on an accepted proposal, after the user confirms the UPI money arrived.
    If the proposal has an advance, the first call records the advance and the second the balance;
    otherwise one call marks it fully paid."""
    with SessionLocal() as db:
        user = _user(db, ctx)
        p = _own(db, user, proposal_id)
        try:
            stage = svc.mark_paid(db, p, True)
        except svc.ProposalError as e:
            raise ValueError(str(e))
        out = svc.summary(p, _base_url(ctx))
        out["recorded"] = {"advance": "advance received", "balance": "balance received - fully paid",
                           "full": "fully paid"}[stage]
        return out


class TokenPathApp:
    """ASGI wrapper in front of the MCP app (mounted at /mcp).

    Token sources, in order:
      1. Header  Authorization: Bearer qf_...   (connector URL: https://<host>/mcp)
      2. Path    /mcp/qf_...                      (fallback secret URL)
    The token is put in the ASGI scope for the tools and is never echoed or logged.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            token = None
            for k, v in scope.get("headers", []):
                if k == b"authorization":
                    val = v.decode("latin-1").strip()
                    if val.lower().startswith("bearer "):
                        token = val[7:].strip()
                    break
            path = scope.get("path", "") or "/"
            parts = path.lstrip("/").split("/", 1)
            if parts and parts[0].startswith("qf_"):
                token = token or parts[0]
                path = "/" + (parts[1] if len(parts) > 1 else "")
            if not token:
                body = (b'{"error":"Missing QuoteFlow token. Use your personal connector URL or an '
                        b'Authorization: Bearer header from the QuoteFlow dashboard."}')
                await send({"type": "http.response.start", "status": 401,
                            "headers": [(b"content-type", b"application/json")]})
                await send({"type": "http.response.body", "body": body})
                return
            scope = dict(scope)
            scope["qf_token"] = token
            scope["path"] = path
            scope["raw_path"] = path.encode()
            scope["root_path"] = ""
        await self.app(scope, receive, send)
