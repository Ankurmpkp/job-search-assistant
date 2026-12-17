"""Tables for the daily prep job: per-company limits, the queue, every posting seen, and run logs."""

from datetime import date, datetime

from sqlalchemy import true as sa_true
from sqlalchemy import JSON, Date, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models import utcnow


class PrepCompany(Base):
    """One company the daily prep scans, with its application limits."""

    __tablename__ = "prep_companies"

    key: Mapped[str] = mapped_column(String(32), primary_key=True)  # amazon | microsoft | apple | meta
    name: Mapped[str] = mapped_column(String(64))
    enabled: Mapped[bool] = mapped_column(default=True)
    # Most applications allowed. window_days = 0 counts applications still open (applied, screening,
    # interview); window_days > 0 counts applications sent in that many days. 0 = no limit.
    app_limit: Mapped[int] = mapped_column(Integer, default=0)
    window_days: Mapped[int] = mapped_column(Integer, default=0)
    per_run: Mapped[int] = mapped_column(Integer, default=15)  # most NEW rows added per run
    expire_from: Mapped[str] = mapped_column(String(8), default="posted")  # posted | queued
    min_fit: Mapped[int] = mapped_column(Integer, default=75)
    # The apply bot fills the form and leaves Submit to the candidate.
    bot_pause: Mapped[bool] = mapped_column(default=True, server_default=sa_true())


class PrepItem(Base):
    """A role in the daily prep queue (or its history)."""

    __tablename__ = "prep_items"
    __table_args__ = (UniqueConstraint("company", "external_id", name="uq_prep_item"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    company: Mapped[str] = mapped_column(String(32), index=True)
    external_id: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(256))
    location: Mapped[str] = mapped_column(String(256), default="")
    url: Mapped[str] = mapped_column(String(1024))
    posted_on: Mapped[date | None] = mapped_column(Date)
    queued_on: Mapped[date] = mapped_column(Date)
    fit: Mapped[int | None] = mapped_column(Integer)
    resume: Mapped[str | None] = mapped_column(String(64))
    why: Mapped[str] = mapped_column(Text, default="")
    # Queue: new | hold | check. Apply bot: approved | applying | needs_you | failed.
    # History: applied | skipped | expired.
    status: Mapped[str] = mapped_column(String(16), default="new", index=True)
    # What the apply bot last reported (a question it couldn't answer, a CAPTCHA, an error).
    apply_note: Mapped[str] = mapped_column(Text, default="", server_default="")
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"))
    agent_run_id: Mapped[int | None] = mapped_column(ForeignKey("agent_runs.id", ondelete="SET NULL"))
    application_id: Mapped[int | None] = mapped_column(ForeignKey("applications.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class PrepSeen(Base):
    """Every posting a scan has looked at, so it is never processed twice."""

    __tablename__ = "prep_seen"

    company: Mapped[str] = mapped_column(String(32), primary_key=True)
    external_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    outcome: Mapped[str] = mapped_column(String(128), default="")  # kept, or why it was dropped
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PrepRun(Base):
    """One daily prep run: what each company scan found, kept, expired, and what it cost."""

    __tablename__ = "prep_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    trigger: Mapped[str] = mapped_column(String(16), default="manual")  # manual | schedule
    status: Mapped[str] = mapped_column(String(16), default="running")  # running | done | error
    companies: Mapped[dict] = mapped_column(JSON, default=dict)
    agent_runs: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    email: Mapped[str] = mapped_column(Text, default="")  # sent | skipped: reason | failed: reason


class PrepBot(Base):
    """The apply bot on the candidate's Mac: when it last asked for work. One row (id 1)."""

    __tablename__ = "prep_bot"

    id: Mapped[int] = mapped_column(primary_key=True)
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    host: Mapped[str] = mapped_column(String(128), default="")
    version: Mapped[str] = mapped_column(String(32), default="")
