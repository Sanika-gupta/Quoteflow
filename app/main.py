"""QuoteFlow web app + MCP endpoint in one process. No AI keys, no AI calls."""
import contextlib
import io
import logging
import os
import re
import secrets

import qrcode
import qrcode.image.svg
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup, escape
from sqlalchemy import select
from starlette.middleware.sessions import SessionMiddleware

from . import services as svc
from .db import Proposal, SessionLocal, User, init_db
from .mcp_server import TokenPathApp, mcp
from .security import hash_password, hash_token, new_token, verify_password

HERE = os.path.dirname(__file__)
log = logging.getLogger("quoteflow")


# ---------- never write connector tokens to access logs ----------
class _RedactTokens(logging.Filter):
    _pat = re.compile(r"qf_[A-Za-z0-9_\-]+")

    def filter(self, record):
        if isinstance(record.args, tuple):
            record.args = tuple(self._pat.sub("qf_[redacted]", a) if isinstance(a, str) else a for a in record.args)
        if isinstance(record.msg, str):
            record.msg = self._pat.sub("qf_[redacted]", record.msg)
        return True


logging.getLogger("uvicorn.access").addFilter(_RedactTokens())


# ---------- demo account (for evaluators) ----------
SAMPLE = dict(
    title="Website redesign for Chai Point Cafe",
    client_name="Chai Point Cafe",
    client_email="owner@example.com",
    intro="Thanks for the call today. Below is my proposal to redesign your website so customers can see the menu, "
          "find your outlets and order on WhatsApp in two taps. Pick the package that suits you and accept online.",
    scope="- Mobile-first redesign of 5 pages (Home, Menu, Outlets, About, Contact)\n- WhatsApp ordering button on every page\n"
          "- Google Maps for both outlets\n- Basic SEO setup and Google Business profile check",
    timeline="- Week 1: wireframes and content\n- Week 2: design and build\n- Week 3: review, fixes and launch",
    terms="50% advance on acceptance, 50% on launch. Two rounds of revisions included. Hosting billed separately.",
    packages=[
        {"name": "Basic", "price": 40000, "description": "A clean, fast site for a single outlet.",
         "deliverables": ["5 pages", "WhatsApp button", "1 revision round"]},
        {"name": "Standard", "price": 75000, "description": "Best for growing cafes with 2+ outlets.",
         "deliverables": ["Everything in Basic", "Outlet maps", "Menu you can edit yourself", "2 revision rounds"]},
        {"name": "Premium", "price": 120000, "description": "Full launch support for a new outlet.",
         "deliverables": ["Everything in Standard", "Photo shoot coordination", "Launch-week social posts", "1 month support"]},
    ],
)


def seed_demo() -> None:
    email = os.environ.get("DEMO_EMAIL")
    password = os.environ.get("DEMO_PASSWORD")
    if not (email and password):
        return
    with SessionLocal() as db:
        u = db.scalar(select(User).where(User.email == email.lower()))
        if u is None:
            u = User(email=email.lower(), name="Demo Freelancer", business_name="Demo Studio",
                     upi_id=os.environ.get("DEMO_UPI_ID", ""), pw_hash=hash_password(password))
            db.add(u)
            db.commit()
        upi = os.environ.get("DEMO_UPI_ID", "")
        if upi and u.upi_id != upi:
            u.upi_id = upi
            db.commit()
        token = os.environ.get("DEMO_MCP_TOKEN")
        if token and token.startswith("qf_") and u.token_hash != hash_token(token):
            u.token_hash = hash_token(token)
            db.commit()
        if not u.proposals:
            p = svc.create_proposal(db, u, created_via="sample", **SAMPLE)
            svc.publish(db, p)


@contextlib.asynccontextmanager
async def lifespan(_app):
    init_db()
    seed_demo()
    async with mcp.session_manager.run():
        yield


web = FastAPI(title="QuoteFlow", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
_secret = os.environ.get("SECRET_KEY") or secrets.token_urlsafe(32)
web.add_middleware(SessionMiddleware, secret_key=_secret, same_site="lax",
                   https_only=os.environ.get("COOKIE_SECURE", "0") == "1", max_age=60 * 60 * 24 * 14)
web.mount("/static", StaticFiles(directory=os.path.join(HERE, "static")), name="static")
templates = Jinja2Templates(directory=os.path.join(HERE, "templates"))


# ---------- template helpers ----------
def inr(n) -> str:
    """Indian digit grouping: 120000 -> ₹1,20,000"""
    try:
        n = int(n)
    except (TypeError, ValueError):
        return str(n)
    s = str(abs(n))
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        groups = []
        while head:
            groups.insert(0, head[-2:])
            head = head[:-2]
        s = ",".join(groups) + "," + tail
    return ("-" if n < 0 else "") + "₹" + s


def ist(dt, fmt="%d %b %Y, %I:%M %p") -> str:
    return dt.astimezone(svc.IST).strftime(fmt) if dt else ""


def nicedate(iso: str) -> str:
    try:
        from datetime import date
        return date.fromisoformat(iso).strftime("%d %b %Y")
    except (TypeError, ValueError):
        return iso or ""


def lines(text: str) -> Markup:
    """Plain text with '- ' bullets -> safe HTML."""
    if not text:
        return Markup("")
    out, items = [], []
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith(("- ", "* ", "• ")):
            items.append(f"<li>{escape(line[2:].strip())}</li>")
            continue
        if items:
            out.append("<ul>" + "".join(items) + "</ul>")
            items = []
        if line:
            out.append(f"<p>{escape(line)}</p>")
    if items:
        out.append("<ul>" + "".join(items) + "</ul>")
    return Markup("".join(out))


STATUS_LABELS = {"advance_paid": "Advance paid"}


def status_label(s: str) -> str:
    return STATUS_LABELS.get(s, s.capitalize())


templates.env.filters.update(inr=inr, ist=ist, lines=lines, nicedate=nicedate, status_label=status_label)
templates.env.globals.update(amount_due=svc.amount_due, two_stage=svc.two_stage, paid_so_far=svc.paid_so_far)


def page(request: Request, name: str, status_code: int = 200, **ctx):
    ctx.setdefault("user", current_user(request))
    ctx["flash"] = request.session.pop("flash", None)
    return templates.TemplateResponse(request, name, ctx, status_code=status_code)


def base_url(request: Request) -> str:
    env = os.environ.get("PUBLIC_BASE_URL")
    if env:
        return env.rstrip("/")
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    return f"{proto}://{request.headers.get('host', request.url.netloc)}"


def current_user(request: Request) -> User | None:
    uid = request.session.get("uid")
    if not uid:
        return None
    with SessionLocal() as db:
        return db.get(User, uid)


def require_user(request: Request) -> User:
    u = current_user(request)
    if u is None:
        raise HTTPException(status_code=303, headers={"Location": "/login"})
    return u


def redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def own_proposal(db, user: User, pid: int) -> Proposal:
    p = db.scalar(select(Proposal).where(Proposal.id == pid, Proposal.user_id == user.id))
    if p is None:
        raise HTTPException(404)
    return p


# ---------- public pages ----------
@web.get("/healthz")
def healthz():
    with SessionLocal() as db:
        db.execute(select(1))
    return {"ok": True}


@web.get("/", response_class=HTMLResponse)
def home(request: Request):
    return page(request, "home.html")


@web.get("/signup", response_class=HTMLResponse)
def signup_form(request: Request):
    return page(request, "auth.html", mode="signup")


@web.post("/signup")
def signup(request: Request, name: str = Form(...), email: str = Form(...), password: str = Form(...),
           business_name: str = Form(""), upi_id: str = Form("")):
    email = email.strip().lower()
    if len(password) < 8 or "@" not in email or not name.strip():
        return page(request, "auth.html", 400, mode="signup", error="Enter your name, a valid email and a password of 8+ characters.")
    with SessionLocal() as db:
        if db.scalar(select(User).where(User.email == email)):
            return page(request, "auth.html", 400, mode="signup", error="An account with that email already exists. Log in instead.")
        u = User(email=email, name=name.strip()[:120], business_name=business_name.strip()[:160],
                 upi_id=upi_id.strip()[:120], pw_hash=hash_password(password))
        db.add(u)
        db.commit()
        request.session["uid"] = u.id
    return redirect("/connect?new=1")


@web.get("/login", response_class=HTMLResponse)
def login_form(request: Request):
    return page(request, "auth.html", mode="login")


@web.post("/login")
def login(request: Request, email: str = Form(...), password: str = Form(...)):
    with SessionLocal() as db:
        u = db.scalar(select(User).where(User.email == email.strip().lower()))
    if u is None or not verify_password(password, u.pw_hash):
        return page(request, "auth.html", 400, mode="login", error="Wrong email or password.")
    request.session["uid"] = u.id
    return redirect("/dashboard")


@web.post("/logout")
def logout(request: Request):
    request.session.clear()
    return redirect("/")


# ---------- freelancer pages ----------
@web.get("/dashboard", response_class=HTMLResponse)
def dashboard(request: Request):
    user = require_user(request)
    with SessionLocal() as db:
        rows = db.scalars(select(Proposal).where(Proposal.user_id == user.id).order_by(Proposal.created_at.desc())).all()
    counts = {s: sum(1 for p in rows if p.status == s) for s in ("draft", "sent", "viewed", "accepted", "advance_paid", "paid")}
    won = sum(p.accepted_snapshot["amount"] for p in rows if p.accepted_snapshot)
    paid = sum(svc.paid_so_far(p) for p in rows)
    return page(request, "dashboard.html", user=user, rows=rows, counts=counts, won=won, paid=paid,
                base=base_url(request))


@web.get("/connect", response_class=HTMLResponse)
def connect(request: Request, new: int = 0):
    user = require_user(request)
    return page(request, "connect.html", user=user, token=None, base=base_url(request), new=new)


@web.post("/connect/regenerate", response_class=HTMLResponse)
def regenerate(request: Request):
    user = require_user(request)
    token = new_token()
    with SessionLocal() as db:
        u = db.get(User, user.id)
        u.token_hash = hash_token(token)  # old token stops working immediately
        db.commit()
    resp = page(request, "connect.html", user=user, token=token, base=base_url(request), new=0)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@web.get("/settings", response_class=HTMLResponse)
def settings_form(request: Request):
    return page(request, "settings.html", user=require_user(request))


@web.post("/settings")
def settings_save(request: Request, name: str = Form(...), business_name: str = Form(""), upi_id: str = Form("")):
    user = require_user(request)
    upi_id = upi_id.strip()
    if upi_id and not re.fullmatch(r"[A-Za-z0-9.\-_]{2,256}@[A-Za-z]{2,64}", upi_id):
        return page(request, "settings.html", 400, user=user, error="That doesn't look like a UPI ID (e.g. name@okhdfcbank).")
    with SessionLocal() as db:
        u = db.get(User, user.id)
        u.name, u.business_name, u.upi_id = name.strip()[:120] or u.name, business_name.strip()[:160], upi_id[:120]
        db.commit()
    request.session["flash"] = "Settings saved."
    return redirect("/dashboard")


@web.get("/proposals/new")
def new_proposal(request: Request):
    """Manual start (without Claude): creates a blank 3-package draft and opens the editor."""
    user = require_user(request)
    with SessionLocal() as db:
        p = svc.create_proposal(db, db.get(User, user.id), title="New proposal", client_name="Client name",
                                created_via="manual",
                                packages=[{"name": "Basic", "price": 0}, {"name": "Standard", "price": 0},
                                          {"name": "Premium", "price": 0}])
    return redirect(f"/proposals/{p.id}/edit")


@web.get("/proposals/{pid}/edit", response_class=HTMLResponse)
def edit_form(request: Request, pid: int):
    user = require_user(request)
    with SessionLocal() as db:
        p = own_proposal(db, user, pid)
        _ = p.user
    pkgs = list(p.packages) + [{"name": "", "price": "", "description": "", "deliverables": []}] * (svc.MAX_PACKAGES - len(p.packages))
    return page(request, "edit.html", user=user, p=p, pkgs=pkgs, base=base_url(request))


@web.post("/proposals/{pid}/edit")
async def edit_save(request: Request, pid: int):
    user = require_user(request)
    form = await request.form()
    action = form.get("action", "save")
    packages = [{
        "name": form.get(f"pkg{i}_name", ""),
        "price": form.get(f"pkg{i}_price", "0") or "0",
        "description": form.get(f"pkg{i}_description", ""),
        "deliverables": form.get(f"pkg{i}_deliverables", ""),
    } for i in range(svc.MAX_PACKAGES)]
    with SessionLocal() as db:
        p = own_proposal(db, user, pid)
        try:
            svc.update_proposal(db, p, title=form.get("title"), client_name=form.get("client_name"),
                                client_email=form.get("client_email"), intro=form.get("intro"),
                                scope=form.get("scope"), timeline=form.get("timeline"), terms=form.get("terms"),
                                packages=packages, valid_until=form.get("valid_until") or None,
                                advance_percent=form.get("advance_percent", ""))
            if action == "publish":
                svc.publish(db, p, True)
                request.session["flash"] = "Published. Copy the client link and send it to your client."
            elif action == "unpublish":
                svc.publish(db, p, False)
                request.session["flash"] = "Unpublished. The client link no longer works."
            else:
                request.session["flash"] = "Saved."
        except svc.ProposalError as e:
            _ = p.user
            pkgs = list(p.packages) + [{"name": "", "price": "", "description": "", "deliverables": []}] * (svc.MAX_PACKAGES - len(p.packages))
            return page(request, "edit.html", 400, user=user, p=p, pkgs=pkgs, base=base_url(request), error=str(e))
    return redirect(f"/proposals/{pid}/edit")


@web.post("/proposals/{pid}/paid")
def paid(request: Request, pid: int, paid: int = Form(1)):
    user = require_user(request)
    with SessionLocal() as db:
        p = own_proposal(db, user, pid)
        try:
            stage = svc.mark_paid(db, p, bool(paid))
            request.session["flash"] = {"advance": "Advance marked as received. The invoice now asks for the balance.",
                                        "balance": "Balance received. Fully paid.", "full": "Marked as paid.",
                                        "undone": "Last payment undone."}[stage]
        except svc.ProposalError as e:
            request.session["flash"] = str(e)
    return redirect(f"/proposals/{pid}/edit")


@web.post("/proposals/{pid}/delete")
def delete(request: Request, pid: int):
    user = require_user(request)
    with SessionLocal() as db:
        p = own_proposal(db, user, pid)
        db.delete(p)
        db.commit()
    request.session["flash"] = "Proposal deleted."
    return redirect("/dashboard")


# ---------- client-facing pages ----------
def _public(db, slug: str) -> Proposal:
    p = db.scalar(select(Proposal).where(Proposal.slug == slug))
    if p is None or not (p.published or p.locked):
        raise HTTPException(404)
    _ = p.user
    return p


@web.get("/p/{slug}", response_class=HTMLResponse)
def client_view(request: Request, slug: str):
    with SessionLocal() as db:
        p = _public(db, slug)
        viewer = request.session.get("uid")
        if viewer != p.user_id and not p.locked:  # don't count the freelancer's own previews
            svc.record_visit(db, p)
    return page(request, "client.html", p=p, expired=svc.is_expired(p), owner_preview=viewer == p.user_id)


@web.post("/p/{slug}/accept")
def client_accept(request: Request, slug: str, package_index: int = Form(-1), name: str = Form(""),
                  agree: str = Form("")):
    with SessionLocal() as db:
        p = _public(db, slug)
        try:
            if not agree:
                raise svc.ProposalError("Please tick the box to confirm you accept.")
            svc.accept(db, p, package_index, name)
        except svc.ProposalError as e:
            return page(request, "client.html", 400, p=p, expired=svc.is_expired(p), error=str(e),
                        owner_preview=False, chosen=package_index, typed_name=name)
    return redirect(f"/p/{slug}/invoice")


def _qr_svg(data: str) -> Markup:
    img = qrcode.make(data, image_factory=qrcode.image.svg.SvgPathImage, box_size=8, border=2)
    buf = io.BytesIO()
    img.save(buf)
    svg = buf.getvalue().decode()
    svg = svg[svg.find("<svg"):]
    return Markup(svg)


@web.get("/p/{slug}/invoice", response_class=HTMLResponse)
def invoice(request: Request, slug: str):
    with SessionLocal() as db:
        p = _public(db, slug)
    if not p.locked:
        return redirect(f"/p/{slug}")
    link = svc.upi_link(p)
    return page(request, "invoice.html", p=p, upi=link, qr=_qr_svg(link) if link else None,
                due=svc.amount_due(p), two_stage=svc.two_stage(p),
                owner=request.session.get("uid") == p.user_id)


@web.exception_handler(404)
async def not_found(request: Request, exc):
    return page(request, "message.html", 404, heading="Not found",
                text="This link doesn't exist or the proposal is no longer shared.")


# ---------- one ASGI app: /mcp -> MCP server, everything else -> web ----------
_mcp_asgi = TokenPathApp(mcp.streamable_http_app())


class App:
    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            path = scope.get("path", "")
            if path == "/mcp" or path.startswith("/mcp/"):
                sub = dict(scope)
                sub["path"] = path[len("/mcp"):] or "/"
                sub["raw_path"] = sub["path"].encode()
                await _mcp_asgi(sub, receive, send)
                return
        await web(scope, receive, send)


app = App()
