"""Keep applications that went through Tsenta in step with Tsenta, both ways.

Pull (sync_all):
  1. the application Tsenta sent: waiting for approval -> submitted (we move saved -> applied) or failed;
  2. once submitted, Tsenta adds a row to its Tracker board. We link that row by its `applicationId`
     and follow its status (INTERVIEWING, REJECTED, OFFER, GHOSTED), moving our stage forward to match.
Push (push_stage):
  when the user changes the stage here, the linked Tsenta Tracker row gets the matching status.

Tsenta errors never block a change in this app; they are recorded on the application instead.
"""

from __future__ import annotations

from collections import deque

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Application
from app.services import tracker, tsenta

TO_TSENTA = {"applied": "APPLIED", "screening": "INTERVIEWING", "interview": "INTERVIEWING",
             "offer": "OFFER", "rejected": "REJECTED"}
FROM_TSENTA = {"APPLIED": "applied", "INTERVIEWING": "interview", "OFFER": "offer", "REJECTED": "rejected"}
ORDER = ["saved", "applied", "screening", "interview", "offer", "rejected", "withdrawn"]


def linked(a: Application) -> bool:
    return bool(a.external and a.external.get("service") == "tsenta")


def _path(frm: str, to: str) -> list[str]:
    """Shortest list of allowed stage moves from `frm` to `to` (empty if none or already there)."""
    if frm == to:
        return []
    seen, q = {frm}, deque([(frm, [])])
    while q:
        cur, path = q.popleft()
        for nxt in sorted(tracker.ALLOWED[cur], key=ORDER.index):
            if nxt in seen:
                continue
            if nxt == to:
                return path + [nxt]
            seen.add(nxt)
            q.append((nxt, path + [nxt]))
    return []


def follow(db: Session, a: Application, target: str, note: str) -> bool:
    """Move `a` forward to `target` through allowed stages. Never moves backwards."""
    if ORDER.index(target) <= ORDER.index(a.stage):
        return False
    steps = _path(a.stage, target)
    for s in steps:
        tracker.move(db, a, s, note)
    return bool(steps)


def _rows(db: Session, company: str) -> list[dict]:
    out = tsenta.call(db, "list-tracked-applications", {"query": company[:120], "limit": 10})
    if isinstance(out, dict):
        out = out.get("rows") or out.get("items") or out.get("applications") or out.get("data") or []
    return [r for r in (out or []) if isinstance(r, dict)]


def _find_tracker_row(db: Session, a: Application) -> dict | None:
    app_id = a.external.get("application_id")
    for r in _rows(db, a.company):
        if isinstance(r, dict) and app_id and r.get("applicationId") == app_id:
            return r
    return None


def sync_one(db: Session, a: Application) -> dict:
    ext = dict(a.external)
    moved: list[str] = []
    before = a.stage
    # 1) The application Tsenta is sending.
    if ext.get("application_id") and not ext.get("final"):
        st = tsenta.application_status(db, ext["application_id"])
        ext.update(status=st["label"] or st["status"], needs_action=st["needs_action"])
        if st.get("approval_url"):
            ext["approval_url"] = st["approval_url"]
        if tsenta.is_sent(st):
            ext["final"] = True
            follow(db, a, "applied", "Submitted by Tsenta")
        elif tsenta.is_failed(st):
            ext["final"] = True
            ext["failed"] = True
            msg = st["message"] if isinstance(st["message"], str) else str(st["message"])
            a.notes = (a.notes + "\n" if a.notes else "") + f"Tsenta: {ext['status']}. {msg}".strip()
    # 2) Its row on Tsenta's Tracker board, once there is one.
    if ext.get("final") and not ext.get("failed"):
        row = None
        if not ext.get("tracked_id"):
            row = _find_tracker_row(db, a)
            if row:
                ext["tracked_id"] = row["id"]
        if ext.get("tracked_id"):
            if row is None:
                row = next((r for r in _rows(db, a.company) if r.get("id") == ext["tracked_id"]), None)
            if row:
                ext["tracker_status"] = row.get("status")
                target = FROM_TSENTA.get(str(row.get("status", "")).upper())
                if target:
                    follow(db, a, target, "Updated from Tsenta")
                elif str(row.get("status", "")).upper() == "GHOSTED" and "no response" not in (a.notes or ""):
                    a.notes = (a.notes + "\n" if a.notes else "") + "Tsenta marked this as no response (ghosted)."
    ext.pop("sync_error", None)
    a.external = ext
    db.commit()
    if a.stage != before:
        moved.append(f"{before} -> {a.stage}")
    return {"id": a.id, "status": ext.get("status"), "tracker_status": ext.get("tracker_status"),
            "moved": moved, "moved_to_applied": before == "saved" and a.stage == "applied"}


def sync_all(db: Session) -> dict:
    apps = [a for a in db.scalars(select(Application)) if linked(a) and a.stage not in ("rejected", "withdrawn")]
    results = []
    for a in apps:
        try:
            results.append(sync_one(db, a))
        except tsenta.NotConnected:
            raise
        except tsenta.TsentaError as e:
            a.external = dict(a.external, sync_error=str(e)[:300])
            db.commit()
            results.append({"id": a.id, "error": str(e)})
    return {"checked": len(apps), "results": results}


def push_stage(db: Session, a: Application) -> None:
    """Mirror a stage change made here onto the linked Tsenta Tracker row (best effort)."""
    if not linked(a) or not a.external.get("tracked_id"):
        return
    status = TO_TSENTA.get(a.stage)
    if status is None or a.external.get("tracker_status") == status:
        return
    try:
        tsenta.call(db, "update-tracked-application", {"trackedApplicationId": a.external["tracked_id"], "status": status})
        a.external = dict(a.external, tracker_status=status)
        a.external.pop("sync_error", None)
    except tsenta.TsentaError as e:
        a.external = dict(a.external, sync_error=f"could not update Tsenta: {e}"[:300])
    db.commit()
