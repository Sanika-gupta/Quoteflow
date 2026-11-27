"""Database models and session handling. SQLite locally, Postgres (Supabase) in production."""
import os
from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, String, Text, create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker


def _database_url() -> str:
    url = os.environ.get("DATABASE_URL", "sqlite:///./quoteflow.db")
    # Supabase / Heroku style URLs -> psycopg3 driver
    if url.startswith("postgres://"):
        url = "postgresql+psycopg://" + url[len("postgres://"):]
    elif url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


DATABASE_URL = _database_url()
_is_sqlite = DATABASE_URL.startswith("sqlite")
if _is_sqlite:
    engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
elif ":6543/" in DATABASE_URL:
    # Supabase shared pooler, transaction mode: no client-side pool, no prepared statements.
    from sqlalchemy.pool import NullPool
    engine = create_engine(DATABASE_URL, poolclass=NullPool, connect_args={"prepare_threshold": None})
else:
    # Supabase shared pooler, session mode (port 5432) - recommended for a long-running Render service.
    engine = create_engine(DATABASE_URL, pool_pre_ping=True, pool_size=3, max_overflow=2, pool_recycle=1800)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120))
    business_name: Mapped[str] = mapped_column(String(160), default="")
    upi_id: Mapped[str] = mapped_column(String(120), default="")
    pw_hash: Mapped[str] = mapped_column(String(255))
    # Only the SHA-256 hash of the MCP connector token is stored.
    token_hash: Mapped[str | None] = mapped_column(String(64), unique=True, index=True, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    proposals: Mapped[list["Proposal"]] = relationship(back_populates="user", cascade="all, delete-orphan")


class Proposal(Base):
    __tablename__ = "proposals"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    slug: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    title: Mapped[str] = mapped_column(String(200))
    client_name: Mapped[str] = mapped_column(String(160))
    client_email: Mapped[str] = mapped_column(String(255), default="")
    intro: Mapped[str] = mapped_column(Text, default="")
    scope: Mapped[str] = mapped_column(Text, default="")
    timeline: Mapped[str] = mapped_column(Text, default="")
    terms: Mapped[str] = mapped_column(Text, default="")
    packages: Mapped[list] = mapped_column(JSON, default=list)
    valid_until: Mapped[str] = mapped_column(String(20), default="")  # YYYY-MM-DD
    published: Mapped[bool] = mapped_column(Boolean, default=False)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    visit_count: Mapped[int] = mapped_column(Integer, default=0)
    last_visit_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Acceptance is frozen: a snapshot of exactly what the client agreed to.
    accepted_snapshot: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    accepted_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    invoice_number: Mapped[str | None] = mapped_column(String(40), nullable=True)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # 0 = single payment of the full amount; 1-99 = advance % now, balance on delivery.
    advance_percent: Mapped[int] = mapped_column(Integer, default=0)
    advance_paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_via: Mapped[str] = mapped_column(String(20), default="claude")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    user: Mapped[User] = relationship(back_populates="proposals")

    @property
    def status(self) -> str:
        if self.paid_at:
            return "paid"
        if self.advance_paid_at:
            return "advance_paid"
        if self.accepted_at:
            return "accepted"
        if not self.published:
            return "draft"
        if self.visit_count > 0:
            return "viewed"
        return "sent"

    @property
    def locked(self) -> bool:
        return self.accepted_at is not None


def init_db() -> None:
    Base.metadata.create_all(engine)
    _add_missing_columns()


def _add_missing_columns() -> None:
    """Tiny migration: add columns introduced after the first deploy (keeps existing data)."""
    from sqlalchemy import inspect, text
    have = {c["name"] for c in inspect(engine).get_columns("proposals")}
    ts = "TIMESTAMP WITH TIME ZONE" if not _is_sqlite else "DATETIME"
    wanted = {"advance_percent": "INTEGER NOT NULL DEFAULT 0", "advance_paid_at": f"{ts} NULL"}
    with engine.begin() as conn:
        for name, ddl in wanted.items():
            if name not in have:
                conn.execute(text(f"ALTER TABLE proposals ADD COLUMN {name} {ddl}"))
