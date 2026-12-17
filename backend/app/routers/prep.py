"""Daily prep API: the queue per company, runs (manual or from a scheduler), and row actions."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.llm import LLM, get_llm
from app.models import utcnow
from app.models_prep import PrepBot, PrepCompany, PrepItem, PrepRun
from app.services.prep import run as prep

router = APIRouter(prefix="/api/prep", tags=["daily prep"])


class ItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    company: str
    external_id: str
    title: str
    location: str
    url: str
    posted_on: date | None
    queued_on: date
    fit: int | None
    resume: str | None
    why: str
    status: str
    job_id: int | None
    agent_run_id: int | None
    application_id: int | None
    apply_note: str = ""
    updated_at: datetime


class RunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    started_at: datetime
    finished_at: datetime | None
    trigger: str
    status: str
    companies: dict
    agent_runs: int
    cost_usd: float
    email: str


class CompanyPatch(BaseModel):
    enabled: bool | None = None
    app_limit: int | None = Field(None, ge=0, le=100)
    window_days: int | None = Field(None, ge=0, le=365)
    per_run: int | None = Field(None, ge=0, le=50)
    min_fit: int | None = Field(None, ge=0, le=100)
    bot_pause: bool | None = None


def _item(db: Session, item_id: int) -> PrepItem:
    it = db.get(PrepItem, item_id)
    if it is None:
        raise HTTPException(404, "queue row not found")
    return it


@router.get("")
def overview(db: Session = Depends(get_db)):
    today = prep.today_local()
    comps = prep.ensure_companies(db)
    out = []
    for c in comps:
        items = prep.queue_order(db.scalars(select(PrepItem).where(PrepItem.company == c.key,
                                                                    PrepItem.status.in_(prep.VISIBLE))))
        out.append({"key": c.key, "name": c.name, "enabled": c.enabled, "app_limit": c.app_limit,
                    "window_days": c.window_days, "per_run": c.per_run, "min_fit": c.min_fit,
                    "bot_pause": c.bot_pause, "slots": prep.slots(db, c, today),
                    "items": [ItemOut.model_validate(i).model_dump(mode="json") for i in items]})
    last = db.scalar(select(PrepRun).order_by(PrepRun.id.desc()))
    s = get_settings()
    return {"companies": out, "last_run": RunOut.model_validate(last).model_dump(mode="json") if last else None,
            "email_configured": bool(s.smtp_user and s.smtp_password), "agent_runs_per_day": s.prep_agent_runs,
            "bot": _bot(db)}


BOT_ONLINE = timedelta(minutes=3)  # the bot asks for work every 30 seconds


def _bot(db: Session) -> dict:
    b = db.get(PrepBot, 1)
    if b is None:
        return {"online": False, "last_seen": None, "host": ""}
    seen = b.last_seen if b.last_seen.tzinfo else b.last_seen.replace(tzinfo=utcnow().tzinfo)
    return {"online": utcnow() - seen < BOT_ONLINE, "last_seen": seen.isoformat(), "host": b.host}


@router.get("/history", response_model=list[ItemOut])
def history(company: str | None = None, limit: int = Query(100, ge=1, le=500), db: Session = Depends(get_db)):
    q = select(PrepItem).where(PrepItem.status.not_in(prep.VISIBLE)).order_by(PrepItem.updated_at.desc()).limit(limit)
    if company:
        q = q.where(PrepItem.company == company)
    return list(db.scalars(q))


@router.get("/runs", response_model=list[RunOut])
def runs(limit: int = Query(20, ge=1, le=100), db: Session = Depends(get_db)):
    return list(db.scalars(select(PrepRun).order_by(PrepRun.id.desc()).limit(limit)))


@router.post("/run", response_model=RunOut)
def start_run(trigger: str = Query("manual", pattern="^(manual|schedule)$"), email: bool = True,
              db: Session = Depends(get_db), llm: LLM = Depends(get_llm)):
    """Scan, queue and prepare. Cloud Scheduler calls this with ?trigger=schedule and the API token."""
    return prep.run(db, llm, trigger=trigger, send_email=email)


@router.post("/items/{item_id}/prepare", response_model=ItemOut)
def prepare(item_id: int, db: Session = Depends(get_db), llm: LLM = Depends(get_llm)):
    try:
        return prep.prepare(db, llm, _item(db, item_id))
    except ValueError as e:
        raise HTTPException(422, str(e)) from e


class ReportIn(BaseModel):
    outcome: str = Field(pattern="^(applied|needs_you|failed)$")
    note: str = Field("", max_length=2000)


@router.post("/items/{item_id}/approve", response_model=ItemOut)
def approve(item_id: int, db: Session = Depends(get_db), llm: LLM = Depends(get_llm)):
    """Approve a role for the apply bot (prepares the tailored resume first if needed)."""
    try:
        return prep.approve(db, llm, _item(db, item_id))
    except prep.ApplyError as e:
        raise HTTPException(409, str(e)) from e


@router.post("/items/{item_id}/unapprove", response_model=ItemOut)
def unapprove(item_id: int, db: Session = Depends(get_db)):
    try:
        return prep.unapprove(db, _item(db, item_id))
    except prep.ApplyError as e:
        raise HTTPException(409, str(e)) from e


@router.post("/apply-queue/claim")
def claim(limit: int = Query(5, ge=1, le=20), host: str = Query("", max_length=128),
          version: str = Query("", max_length=32), db: Session = Depends(get_db)):
    """For the apply bot: approved roles to apply to now, with where to download each tailored PDF.

    Each call also tells the page the bot is running."""
    b = db.get(PrepBot, 1) or PrepBot(id=1)
    b.last_seen, b.host, b.version = utcnow(), host, version
    db.add(b)
    db.commit()
    out = []
    for it, gid in prep.claim(db, limit):
        c = db.get(PrepCompany, it.company)
        out.append({**ItemOut.model_validate(it).model_dump(mode="json"), "company_name": c.name if c else it.company,
                    "pause_before_submit": c.bot_pause if c else True, "resume_pdf": f"/api/generations/{gid}/pdf"})
    return out


@router.post("/items/{item_id}/report", response_model=ItemOut)
def report(item_id: int, body: ReportIn, db: Session = Depends(get_db)):
    """For the apply bot: applied, needs_you (paused, with what it needs) or failed."""
    try:
        return prep.report(db, _item(db, item_id), body.outcome, body.note)
    except prep.ApplyError as e:
        raise HTTPException(409, str(e)) from e


@router.post("/items/{item_id}/applied", response_model=ItemOut)
def applied(item_id: int, db: Session = Depends(get_db)):
    return prep.mark_applied(db, _item(db, item_id))


@router.post("/items/{item_id}/skip", response_model=ItemOut)
def skip(item_id: int, db: Session = Depends(get_db)):
    return prep.skip(db, _item(db, item_id))


@router.patch("/companies/{key}")
def update_company(key: str, body: CompanyPatch, db: Session = Depends(get_db)):
    prep.ensure_companies(db)
    c = db.get(PrepCompany, key)
    if c is None:
        raise HTTPException(404, "company not found")
    for k, v in body.model_dump(exclude_none=True).items():
        setattr(c, k, v)
    db.commit()
    return {"key": c.key, "enabled": c.enabled, "app_limit": c.app_limit, "window_days": c.window_days,
            "per_run": c.per_run, "min_fit": c.min_fit, "bot_pause": c.bot_pause}
