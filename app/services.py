"""Business logic shared by the web app and the MCP server. No AI here: just storage and rules."""
from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote

from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import Proposal, User, utcnow
from .security import hash_token, new_slug

MAX_PACKAGES = 4
IST = timezone(timedelta(hours=5, minutes=30))


class ProposalError(Exception):
    """A rule was broken (e.g. editing an accepted proposal). Message is safe to show to users."""


def clean_packages(raw: list) -> list[dict]:
    """Validate and normalise packages: [{name, price, description, deliverables[]}]."""
    if not isinstance(raw, list):
        raise ProposalError("packages must be a list")
    out = []
    for p in raw:
        if hasattr(p, "model_dump"):
            p = p.model_dump()
        if not isinstance(p, dict):
            raise ProposalError("each package must be an object")
        name = str(p.get("name", "")).strip()
        if not name:
            continue  # blank package slots from the edit form are dropped
        try:
            price = int(round(float(str(p.get("price", 0)).replace(",", "").replace("₹", "").strip() or 0)))
        except ValueError:
            raise ProposalError(f"price for package '{name}' must be a number")
        if price < 0:
            raise ProposalError("price cannot be negative")
        deliverables = p.get("deliverables") or []
        if isinstance(deliverables, str):
            deliverables = deliverables.splitlines()
        deliverables = [str(d).strip(" -•\t") for d in deliverables if str(d).strip(" -•\t")]
        out.append({
            "name": name[:80],
            "price": price,
            "description": str(p.get("description", "")).strip()[:600],
            "deliverables": deliverables[:15],
        })
    if not out:
        raise ProposalError("a proposal needs at least one package with a name and price")
    if len(out) > MAX_PACKAGES:
        raise ProposalError(f"a proposal can have at most {MAX_PACKAGES} packages")
    return out


def clean_advance(v) -> int:
    try:
        pct = int(round(float(str(v).replace("%", "").strip() or 0)))
    except ValueError:
        raise ProposalError("advance_percent must be a number from 0 to 100")
    if not 0 <= pct <= 100:
        raise ProposalError("advance_percent must be between 0 and 100")
    return 0 if pct == 100 else pct  # 100% upfront is just a single payment


def _valid_until(days: int | None, explicit: str | None) -> str:
    if explicit:
        try:
            return date.fromisoformat(explicit.strip()).isoformat()
        except ValueError:
            raise ProposalError("valid_until must be a date like 2026-12-31")
    return (datetime.now(IST).date() + timedelta(days=days or 14)).isoformat()


def user_by_token(db: Session, token: str | None) -> User | None:
    if not token or not token.startswith("qf_"):
        return None
    return db.scalar(select(User).where(User.token_hash == hash_token(token)))


def create_proposal(db: Session, user: User, *, title: str, client_name: str, packages: list,
                    client_email: str = "", intro: str = "", scope: str = "", timeline: str = "",
                    terms: str = "", valid_days: int | None = 14, valid_until: str | None = None,
                    advance_percent: int | None = 0, created_via: str = "claude") -> Proposal:
    title, client_name = (title or "").strip(), (client_name or "").strip()
    if not title or not client_name:
        raise ProposalError("title and client_name are required")
    p = Proposal(
        user_id=user.id, slug=new_slug(), title=title[:200], client_name=client_name[:160],
        client_email=(client_email or "").strip()[:255], intro=(intro or "").strip(),
        scope=(scope or "").strip(), timeline=(timeline or "").strip(), terms=(terms or "").strip(),
        packages=clean_packages(packages), valid_until=_valid_until(valid_days, valid_until),
        advance_percent=clean_advance(advance_percent or 0), created_via=created_via,
    )
    db.add(p)
    db.commit()
    db.refresh(p)
    return p


EDITABLE = ("title", "client_name", "client_email", "intro", "scope", "timeline", "terms")


def update_proposal(db: Session, p: Proposal, **fields) -> Proposal:
    if p.locked:
        raise ProposalError("This proposal was accepted by the client and is locked. Create a new proposal for changes.")
    for key in EDITABLE:
        val = fields.get(key)
        if val is not None:
            val = str(val).strip()
            if key in ("title", "client_name") and not val:
                raise ProposalError(f"{key} cannot be empty")
            setattr(p, key, val)
    if fields.get("packages") is not None:
        p.packages = clean_packages(fields["packages"])
    if fields.get("valid_until"):
        p.valid_until = _valid_until(None, fields["valid_until"])
    if fields.get("advance_percent") is not None and str(fields["advance_percent"]).strip() != "":
        p.advance_percent = clean_advance(fields["advance_percent"])
    p.updated_at = utcnow()
    db.commit()
    db.refresh(p)
    return p


def publish(db: Session, p: Proposal, on: bool = True) -> Proposal:
    if p.locked:
        raise ProposalError("Accepted proposals cannot be unpublished.")
    p.published = on
    if on and not p.published_at:
        p.published_at = utcnow()
    db.commit()
    return p


def record_visit(db: Session, p: Proposal) -> None:
    p.visit_count = (p.visit_count or 0) + 1
    p.last_visit_at = utcnow()
    db.commit()


def is_expired(p: Proposal) -> bool:
    try:
        return datetime.now(IST).date() > date.fromisoformat(p.valid_until)
    except (TypeError, ValueError):
        return False


def accept(db: Session, p: Proposal, package_index: int, name: str) -> Proposal:
    """Client accepts exactly one package. Stores a frozen snapshot of what was agreed."""
    if p.locked:
        raise ProposalError("This proposal has already been accepted.")
    if not p.published:
        raise ProposalError("This proposal is not available.")
    if is_expired(p):
        raise ProposalError("This proposal has expired. Please ask for an updated one.")
    name = (name or "").strip()
    if len(name) < 2:
        raise ProposalError("Please type your full name to accept.")
    if not isinstance(package_index, int) or not (0 <= package_index < len(p.packages)):
        raise ProposalError("Please choose one package.")
    pkg = dict(p.packages[package_index])
    pct = p.advance_percent or 0
    advance = round(pkg["price"] * pct / 100) if pct else 0
    p.accepted_snapshot = {
        "advance_percent": pct,
        "advance_amount": advance,
        "balance_amount": pkg["price"] - advance,
        "package_index": package_index,
        "package": pkg,
        "amount": pkg["price"],
        "title": p.title,
        "client_name": p.client_name,
        "scope": p.scope,
        "timeline": p.timeline,
        "terms": p.terms,
    }
    p.accepted_name = name[:160]
    p.accepted_at = utcnow()
    p.invoice_number = f"QF-{datetime.now(IST):%Y}-{p.id:04d}"
    db.commit()
    return p


def two_stage(p: Proposal) -> bool:
    return bool(p.accepted_snapshot and p.accepted_snapshot.get("advance_percent"))


def amount_due(p: Proposal) -> tuple[str, int, str] | None:
    """(label, amount, stage) still to be paid, or None when fully paid."""
    if not p.accepted_snapshot or p.paid_at:
        return None
    s = p.accepted_snapshot
    if not two_stage(p):
        return ("Total due", s["amount"], "full")
    if not p.advance_paid_at:
        return (f"Advance due now ({s['advance_percent']}%)", s["advance_amount"], "advance")
    return ("Balance due on delivery", s["balance_amount"], "balance")


def mark_paid(db: Session, p: Proposal, paid: bool = True) -> str:
    """Record the next payment (advance first if the proposal has one, then balance), or undo the last one.
    Returns what was recorded: 'advance', 'balance', 'full', or 'undone'."""
    if not p.accepted_at:
        raise ProposalError("Only accepted proposals can be marked as paid.")
    if not paid:
        if p.paid_at:
            p.paid_at = None
        elif p.advance_paid_at:
            p.advance_paid_at = None
        db.commit()
        return "undone"
    due = amount_due(p)
    if due is None:
        raise ProposalError("This invoice is already fully paid.")
    if due[2] == "advance":
        p.advance_paid_at = utcnow()
    else:
        p.paid_at = utcnow()
    db.commit()
    return due[2]


def paid_so_far(p: Proposal) -> int:
    if not p.accepted_snapshot:
        return 0
    if p.paid_at:
        return p.accepted_snapshot["amount"]
    if p.advance_paid_at:
        return p.accepted_snapshot.get("advance_amount", 0)
    return 0


def upi_link(p: Proposal) -> str | None:
    """Standard UPI deep link (NPCI format). Generating it needs no gateway; payment is confirmed manually."""
    u = p.user
    due = amount_due(p)
    if not (u.upi_id and due):
        return None
    payee = u.business_name or u.name
    note = (p.invoice_number or "Invoice") + {"advance": " advance", "balance": " balance"}.get(due[2], "")
    return (f"upi://pay?pa={quote(u.upi_id)}&pn={quote(payee)}&am={due[1]}.00"
            f"&cu=INR&tn={quote(note)}")


def summary(p: Proposal, base_url: str) -> dict:
    """Compact, JSON-safe view used by MCP tools."""
    d = {
        "proposal_id": p.id,
        "title": p.title,
        "client_name": p.client_name,
        "status": p.status,
        "published": p.published,
        "page_visits": p.visit_count,
        "packages": [{"index": i, "name": k["name"], "price_inr": k["price"]} for i, k in enumerate(p.packages)],
        "valid_until": p.valid_until,
        "advance_percent": p.advance_percent or 0,
        "edit_url": f"{base_url}/proposals/{p.id}/edit",
        "client_url": f"{base_url}/p/{p.slug}" if p.published else None,
    }
    if p.accepted_at:
        d["accepted"] = {
            "by": p.accepted_name,
            "at_ist": p.accepted_at.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST"),
            "package": p.accepted_snapshot["package"]["name"],
            "amount_inr": p.accepted_snapshot["amount"],
            "invoice_number": p.invoice_number,
            "invoice_url": f"{base_url}/p/{p.slug}/invoice",
            "paid_so_far_inr": paid_so_far(p),
        }
        due = amount_due(p)
        if due:
            d["accepted"]["now_due"] = {"label": due[0], "amount_inr": due[1]}
        if two_stage(p):
            d["accepted"]["advance_inr"] = p.accepted_snapshot["advance_amount"]
            d["accepted"]["balance_inr"] = p.accepted_snapshot["balance_amount"]
    if p.advance_paid_at:
        d["advance_paid_at_ist"] = p.advance_paid_at.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST")
    if p.paid_at:
        d["paid_at_ist"] = p.paid_at.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST")
    return d
