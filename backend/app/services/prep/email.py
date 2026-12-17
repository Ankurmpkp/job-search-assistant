"""The daily list by email: one table per company, links to the postings and to the prep page."""

from __future__ import annotations

import html
import smtplib
import ssl
from email.message import EmailMessage

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models_prep import PrepCompany, PrepItem, PrepRun
from app.services.prep.run import queue_order


def build(db: Session, rec: PrepRun) -> tuple[str, str, str]:
    """Return (subject, plain text, html)."""
    s = get_settings()
    base = s.public_url.rstrip("/")
    page = f"{base}/prep" if base else "/prep"
    comps = list(db.scalars(select(PrepCompany)))
    total_new = 0
    text, rows_html = [], []
    for comp in comps:
        st = (rec.companies or {}).get(comp.key)
        if st is None:
            continue
        items = queue_order(db.scalars(select(PrepItem).where(PrepItem.company == comp.key,
                                                              PrepItem.status.in_(("new", "hold", "check")))))
        sl = st.get("slots") or {}
        slot_line = (f"Applications: {sl.get('sent', 0)} of {sl['limit']}"
                     f"{' in ' + str(sl['window_days']) + ' days' if sl.get('window_days') else ' open'}, {sl.get('open')} slots left."
                     if sl.get("limit") else f"Applications open: {sl.get('sent', 0)} (no limit set).")
        head = f"{comp.name}: checked {st.get('checked', 0)} new postings, kept {st.get('kept', 0)}"
        if st.get("expired"):
            head += f", expired {st['expired']}"
        if st.get("error"):
            head += f". Scan problem: {st['error']}"
        text.append(head + ". " + slot_line)
        rows_html.append(f"<h3>{html.escape(comp.name)}</h3><p>{html.escape(head)}. {html.escape(slot_line)}</p>")
        if not items:
            msg = f"No new matching {comp.name} roles (checked {st.get('checked', 0)})."
            text.append("  " + msg)
            rows_html.append(f"<p>{html.escape(msg)}</p>")
            continue
        rows_html.append('<table cellpadding="6" style="border-collapse:collapse;font-size:14px">'
                         "<tr><th align=left>#</th><th align=left>Fit</th><th align=left>Role</th>"
                         "<th align=left>Location</th><th align=left>Why / gap</th><th align=left>Status</th></tr>")
        for i, it in enumerate(items, 1):
            total_new += it.status == "new"
            fit = "" if it.fit is None else str(it.fit)
            ready = " (resume ready)" if it.agent_run_id else ""
            text.append(f"  {i}. [{it.status.upper()}] {fit} {it.title} - {it.location} - {it.why}{ready}\n     {it.url}")
            rows_html.append(
                f"<tr style='border-top:1px solid #ddd'><td>{i}</td><td>{fit}</td>"
                f"<td><a href='{html.escape(it.url)}'>{html.escape(it.title)}</a> <small>{html.escape(it.external_id)}</small></td>"
                f"<td>{html.escape(it.location)}</td><td>{html.escape(it.why)}{ready}</td><td>{it.status.upper()}</td></tr>")
        rows_html.append("</table>")
    subject = f"Daily FAANG prep: {total_new} role{'s' if total_new != 1 else ''} to review"
    foot = f"Review, download resumes and mark what you applied to: {page}"
    body_text = "\n".join(text + ["", foot, "Nothing has been submitted."])
    body_html = ("<div style='font-family:system-ui,sans-serif'>" + "".join(rows_html)
                 + f"<p><a href='{html.escape(page)}'>Open the daily prep page</a> to review, download resumes and "
                   "mark what you applied to. Nothing has been submitted.</p></div>")
    return subject, body_text, body_html


def send_run(db: Session, rec: PrepRun) -> str:
    s = get_settings()
    to = (s.prep_email_to or s.smtp_user).strip()
    if not (s.smtp_user and s.smtp_password and to):
        return "skipped: email is not set up (SMTP_USER, SMTP_PASSWORD)"
    subject, text, body_html = build(db, rec)
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, s.smtp_user, to
    msg.set_content(text)
    msg.add_alternative(body_html, subtype="html")
    try:
        with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=20) as smtp:
            smtp.starttls(context=ssl.create_default_context())
            smtp.login(s.smtp_user, s.smtp_password)
            smtp.send_message(msg)
    except (smtplib.SMTPException, OSError) as e:
        return f"failed: {e}"[:300]
    return "sent"
