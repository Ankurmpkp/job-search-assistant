"""Application pipeline. Pure code: stage changes, history and follow-up dates."""

from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Application, ApplicationEvent, Stage

# Days until a nudge is due after entering a stage. None = no follow-up.
FOLLOW_UP_DAYS: dict[str, int | None] = {
    Stage.saved: 3,  # still not applied
    Stage.applied: 7,
    Stage.screening: 4,
    Stage.interview: 3,  # thank-you / status check
    Stage.offer: 2,
    Stage.rejected: None,
    Stage.withdrawn: None,
}

ALLOWED: dict[str, set[str]] = {
    Stage.saved: {Stage.applied, Stage.withdrawn},
    Stage.applied: {Stage.screening, Stage.interview, Stage.rejected, Stage.withdrawn},
    Stage.screening: {Stage.interview, Stage.rejected, Stage.withdrawn},
    Stage.interview: {Stage.interview, Stage.offer, Stage.rejected, Stage.withdrawn},
    Stage.offer: {Stage.rejected, Stage.withdrawn},
    Stage.rejected: set(),
    Stage.withdrawn: set(),
}


class InvalidTransition(ValueError):
    pass


def _follow_up(stage: str, today: date) -> date | None:
    days = FOLLOW_UP_DAYS.get(stage)
    return today + timedelta(days=days) if days is not None else None


def create(db: Session, *, company: str, role: str, stage: str = Stage.saved, job_id: int | None = None,
           resume_variant: str | None = None, notes: str = "", today: date | None = None,
           source: str = "manual") -> Application:
    today = today or date.today()
    stage = Stage(stage).value
    app = Application(company=company, role=role, stage=stage, job_id=job_id, resume_variant=resume_variant,
                      notes=notes, follow_up_on=_follow_up(stage, today), source=source,
                      applied_on=today if stage != Stage.saved else None)
    app.events.append(ApplicationEvent(from_stage=None, to_stage=stage, note="created"))
    db.add(app)
    db.commit()
    db.refresh(app)
    return app


def move(db: Session, app: Application, to: str, note: str = "", today: date | None = None) -> Application:
    today = today or date.today()
    to = Stage(to).value
    if to not in ALLOWED[app.stage]:
        raise InvalidTransition(f"cannot move from {app.stage} to {to}")
    app.events.append(ApplicationEvent(from_stage=app.stage, to_stage=to, note=note))
    if app.applied_on is None and to != Stage.saved:
        app.applied_on = today
    app.stage = to
    app.follow_up_on = _follow_up(to, today)
    db.commit()
    db.refresh(app)
    return app


def snooze(db: Session, app: Application, days: int, today: date | None = None) -> Application:
    app.follow_up_on = (today or date.today()) + timedelta(days=days)
    db.commit()
    db.refresh(app)
    return app


def due(db: Session, today: date | None = None) -> list[Application]:
    today = today or date.today()
    q = select(Application).where(Application.follow_up_on.is_not(None), Application.follow_up_on <= today)
    return list(db.scalars(q.order_by(Application.follow_up_on)))


def stage_counts(db: Session) -> dict[str, int]:
    rows = db.execute(select(Application.stage, func.count()).group_by(Application.stage)).all()
    counts = {s.value: 0 for s in Stage}
    counts.update({stage: n for stage, n in rows})
    return counts


def snapshot(db: Session, today: date | None = None, limit: int = 15) -> str:
    """Compact text view of the pipeline for the chat prompt (a few hundred tokens at most)."""
    today = today or date.today()
    active = db.scalars(
        select(Application).where(Application.stage.not_in([Stage.rejected, Stage.withdrawn]))
        .order_by(Application.updated_at.desc()).limit(limit)
    )
    lines = []
    for a in active:
        fu = ""
        if a.follow_up_on:
            fu = " (follow-up overdue)" if a.follow_up_on < today else f" (follow up {a.follow_up_on.isoformat()})"
        lines.append(f"- {a.company}: {a.role} [{a.stage}]{fu}")
    counts = stage_counts(db)
    head = ", ".join(f"{k} {v}" for k, v in counts.items() if v)
    return f"Pipeline: {head or 'empty'}\n" + "\n".join(lines)
