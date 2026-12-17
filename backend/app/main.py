import secrets
from contextlib import asynccontextmanager
from urllib.parse import quote

import httpx
from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import schemas
from app.config import get_settings
from app.db import Base, engine, get_db
from app.llm import LLM, BudgetExceeded, LLMError, get_llm
from app.mcp_server import mcp
from app.routers import prep as prep_router
from app.models import AgentRun, Application, Generation, Job, Resume
from app.services import chat as chat_svc
from app.services import tailor as tailor_svc
from app.services import agent as agent_svc
from app.services import workspace
from app.services import resume_file, resume_pdf, tracker, triage, tsenta, tsenta_sync, usage
from app.services.resume import upsert_resume


MCP_TOKEN = get_settings().mcp_token.strip()
if MCP_TOKEN and len(MCP_TOKEN) < 24:
    raise RuntimeError("MCP_TOKEN must be at least 24 characters")


@asynccontextmanager
async def lifespan(_: FastAPI):
    # Alembic owns the schema in Docker; this keeps a bare `uvicorn` run working too.
    Base.metadata.create_all(engine)
    if MCP_TOKEN:
        async with mcp.session_manager.run():
            yield
    else:
        yield


app = FastAPI(title="Job Search Assistant", version="0.1.0", lifespan=lifespan)

if MCP_TOKEN:
    # Reachable through a tunnel under any hostname, so DNS-rebinding host checks are off;
    # the unguessable token in the path is what protects it.
    app.mount(f"/mcp/{MCP_TOKEN}", mcp.streamable_http_app(streamable_http_path="/", stateless_http=True,
                                                           json_response=True, host="0.0.0.0"))
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in get_settings().cors_origins.split(",") if o.strip()],
    allow_methods=["*"],
    allow_headers=["*"],
)


API_TOKEN = get_settings().api_token.strip()


@app.middleware("http")
async def require_api_token(request: Request, call_next):
    path = request.url.path
    if MCP_TOKEN and path == f"/mcp/{MCP_TOKEN}":
        request.scope["path"] = path + "/"  # accept the connector URL with or without the trailing slash
    open_paths = ("/api/health", "/api/tsenta/callback")  # the OAuth callback is a browser redirect, checked by state
    if API_TOKEN and path.startswith("/api/") and path not in open_paths and request.method != "OPTIONS":
        given = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        if not secrets.compare_digest(given.encode(), API_TOKEN.encode()):
            return JSONResponse(status_code=401, content={"detail": "missing or wrong API token"})
    return await call_next(request)


@app.exception_handler(BudgetExceeded)
async def _budget(_, exc: BudgetExceeded):
    return JSONResponse(status_code=429, content={"detail": str(exc), "reason": "budget"})


@app.exception_handler(LLMError)
async def _llm(_, exc: LLMError):
    return JSONResponse(status_code=502, content={"detail": str(exc), "reason": "llm"})


@app.get("/api/health")
def health():
    s = get_settings()
    return {"status": "ok", "backend": s.llm_backend, "mcp": bool(s.mcp_token), "auth": bool(s.api_token)}


app.include_router(prep_router.router)


# ---- resumes -------------------------------------------------------------

@app.get("/api/resumes", response_model=list[schemas.ResumeOut])
def list_resumes(db: Session = Depends(get_db)):
    return list(db.scalars(select(Resume).order_by(Resume.name)))


@app.put("/api/resumes", response_model=schemas.ResumeOut)
def put_resume(body: schemas.ResumeIn, db: Session = Depends(get_db)):
    return upsert_resume(db, body.name.strip().lower(), body.text)


@app.post("/api/resumes/upload", response_model=schemas.ResumeOut)
async def upload_resume(name: str = Form(...), file: UploadFile = File(...), db: Session = Depends(get_db)):
    data = await file.read(resume_file.MAX_BYTES + 1)
    try:
        text = resume_file.file_to_text(file.filename or "", data)
    except resume_file.ResumeFileError as e:
        raise HTTPException(422, str(e)) from e
    clean = name.strip().lower()
    if not clean:
        raise HTTPException(422, "name is required")
    return upsert_resume(db, clean[:64], text)


@app.delete("/api/resumes/{name}", status_code=204)
def delete_resume(name: str, db: Session = Depends(get_db)):
    r = db.scalar(select(Resume).where(Resume.name == name))
    if r is None:
        raise HTTPException(404, "resume not found")
    db.delete(r)
    db.commit()


# ---- jobs ----------------------------------------------------------------

@app.post("/api/jobs/triage", response_model=schemas.TriageOut)
def triage_job(body: schemas.TriageIn, db: Session = Depends(get_db), llm: LLM = Depends(get_llm)):
    job, cached, notes = triage.triage(db, llm, body.text, body.url, body.use_llm)
    return {"job": job, "cached": cached, "notes": notes, "fit": triage.score_job(db, job)}


@app.get("/api/jobs", response_model=list[schemas.JobOut])
def list_jobs(db: Session = Depends(get_db)):
    return list(db.scalars(select(Job).order_by(Job.created_at.desc()).limit(200)))


def _job(db: Session, job_id: int) -> Job:
    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(404, "job not found")
    return job


@app.get("/api/jobs/{job_id}", response_model=schemas.TriageOut)
def get_job(job_id: int, db: Session = Depends(get_db)):
    job = _job(db, job_id)
    return {"job": job, "cached": True, "notes": [], "fit": triage.score_job(db, job)}


@app.post("/api/jobs/{job_id}/tailor", response_model=schemas.TailorOut)
def tailor_job(job_id: int, body: schemas.TailorIn, db: Session = Depends(get_db), llm: LLM = Depends(get_llm)):
    job = _job(db, job_id)
    name = body.resume or triage.score_job(db, job)["recommended_resume"]
    resume = db.scalar(select(Resume).where(Resume.name == name)) if name else None
    if resume is None:
        raise HTTPException(400, "add a resume first")
    gen, cost, hit, down = tailor_svc.tailor(db, llm, job, resume, body.kind, body.regenerate)
    return {"generation": gen, "resume": resume.name, "cost_usd": cost, "cache_hit": hit, "downgraded": down}


@app.get("/api/generations/{gen_id}/pdf")
def generation_pdf(gen_id: int, db: Session = Depends(get_db)):
    """The tailored resume (bullets swapped in) or the cover letter, as a one-page PDF."""
    gen = db.get(Generation, gen_id)
    if gen is None:
        raise HTTPException(404, "generation not found")
    pdf, fname, swapped = resume_pdf.generation_pdf(db, gen)
    headers = {"Content-Disposition": f'attachment; filename="{fname}"'}
    if swapped is not None:
        headers["X-Bullets-Swapped"] = str(swapped)
    return Response(content=pdf, media_type="application/pdf", headers=headers)


@app.post("/api/agent/run", response_model=schemas.AgentRunOut)
def agent_run(body: schemas.AgentRunIn, db: Session = Depends(get_db), llm: LLM = Depends(get_llm)):
    """Let the application agent decide what to prepare for one posting, under step and cost caps."""
    try:
        rec = agent_svc.run(db, llm, url=body.url, text=body.text, job_id=body.job_id,
                            allow_cover_letter=body.allow_cover_letter, auto_apply=body.auto_apply)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    out = schemas.AgentRunOut.model_validate(rec).model_dump()
    out.update(job=db.get(Job, rec.job_id) if rec.job_id else None, fit=rec.fit,
               generations=rec.generations, application_id=rec.application_id, approval_url=rec.approval_url)
    return out


# ---- Tsenta (apply service) ---------------------------------------------------

def _redirect_uri(request: Request) -> str:
    base = get_settings().public_url.rstrip("/") or str(request.base_url).rstrip("/")
    return f"{base}/api/tsenta/callback"


@app.get("/api/tsenta/status")
def tsenta_status(db: Session = Depends(get_db)):
    return tsenta.status(db)


@app.post("/api/tsenta/connect")
def tsenta_connect(request: Request, db: Session = Depends(get_db)):
    try:
        return {"authorize_url": tsenta.start_connect(db, _redirect_uri(request))}
    except (tsenta.TsentaError, httpx.HTTPError) as e:
        raise HTTPException(502, f"could not start the Tsenta connection: {e}") from e


@app.get("/api/tsenta/callback", include_in_schema=False)
def tsenta_callback(code: str = "", state: str = "", error: str = "", db: Session = Depends(get_db)):
    if error or not code:
        return RedirectResponse(f"/settings?tsenta=error&reason={quote(error or 'cancelled')}")
    try:
        tsenta.finish_connect(db, code, state)
    except (tsenta.TsentaError, httpx.HTTPError, KeyError) as e:
        return RedirectResponse(f"/settings?tsenta=error&reason={quote(str(e)[:200])}")
    return RedirectResponse("/settings?tsenta=connected")


@app.post("/api/tsenta/disconnect", status_code=204)
def tsenta_disconnect(db: Session = Depends(get_db)):
    tsenta.disconnect(db)


@app.post("/api/tsenta/sync")
def tsenta_sync_all(db: Session = Depends(get_db)):
    """Pull status for every application linked to Tsenta and move stages forward to match."""
    try:
        return tsenta_sync.sync_all(db)
    except tsenta.NotConnected as e:
        raise HTTPException(409, str(e)) from e


@app.get("/api/agent/runs", response_model=list[schemas.AgentRunOut])
def agent_runs(limit: int = Query(20, ge=1, le=100), db: Session = Depends(get_db)):
    runs = list(db.scalars(select(AgentRun).order_by(AgentRun.id.desc()).limit(limit)))
    jobs = {j.id: j for j in db.scalars(select(Job).where(Job.id.in_({r.job_id for r in runs if r.job_id})))}
    return [{**schemas.AgentRunOut.model_validate(r).model_dump(exclude={"job"}), "job": jobs.get(r.job_id)} for r in runs]


def _run(db: Session, run_id: int):
    try:
        return workspace.get_run(db, run_id)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except workspace.WorkspaceError as e:
        raise HTTPException(409, str(e)) from e


def _detail(db: Session, run) -> dict:
    return workspace.detail(db, run)


@app.get("/api/agent/runs/{run_id}", response_model=schemas.RunDetailOut)
def agent_run_detail(run_id: int, db: Session = Depends(get_db)):
    """Everything about one run for the review page: job, fit, current documents, tracker row, conversation."""
    return _detail(db, _run(db, run_id))


@app.post("/api/agent/runs/{run_id}/messages", response_model=schemas.RunDetailOut)
def agent_run_message(run_id: int, body: schemas.ReviewMessageIn, db: Session = Depends(get_db),
                      llm: LLM = Depends(get_llm)):
    """Talk the application through; edits the bullets or letter when asked."""
    run = _run(db, run_id)
    try:
        workspace.converse(db, llm, run, body.message)
    except workspace.WorkspaceError as e:
        raise HTTPException(422, str(e)) from e
    except BudgetExceeded as e:
        raise HTTPException(429, str(e)) from e
    except LLMError as e:
        raise HTTPException(502, str(e)) from e
    return _detail(db, run)


@app.put("/api/agent/runs/{run_id}/bullets", response_model=schemas.RunDetailOut)
def agent_run_bullets(run_id: int, body: schemas.BulletsIn, db: Session = Depends(get_db)):
    run = _run(db, run_id)
    try:
        workspace.save_bullets(db, run, [b.model_dump() for b in body.bullets])
    except workspace.WorkspaceError as e:
        raise HTTPException(422, str(e)) from e
    return _detail(db, run)


@app.put("/api/agent/runs/{run_id}/letter", response_model=schemas.RunDetailOut)
def agent_run_letter(run_id: int, body: schemas.LetterIn, db: Session = Depends(get_db)):
    run = _run(db, run_id)
    try:
        workspace.save_letter(db, run, body.letter)
    except workspace.WorkspaceError as e:
        raise HTTPException(422, str(e)) from e
    return _detail(db, run)


@app.post("/api/agent/runs/{run_id}/retailor", response_model=schemas.RunDetailOut)
def agent_run_retailor(run_id: int, body: schemas.RetailorIn, db: Session = Depends(get_db),
                       llm: LLM = Depends(get_llm)):
    """Fresh draft of the bullets or letter, optionally from another resume."""
    run = _run(db, run_id)
    try:
        workspace.retailor(db, llm, run, body.kind, body.resume)
    except workspace.WorkspaceError as e:
        raise HTTPException(422, str(e)) from e
    except BudgetExceeded as e:
        raise HTTPException(429, str(e)) from e
    except LLMError as e:
        raise HTTPException(502, str(e)) from e
    return _detail(db, run)


@app.post("/api/agent/runs/{run_id}/decision")
def agent_run_decision(run_id: int, body: schemas.DecisionIn, db: Session = Depends(get_db)):
    """Your call: apply (send to Tsenta with the current documents, whatever the fit) or skip."""
    run = _run(db, run_id)
    try:
        return workspace.decide(db, run, body.decision, include_letter=body.include_letter)
    except workspace.WorkspaceError as e:
        raise HTTPException(422, str(e)) from e


@app.get("/api/jobs/{job_id}/generations", response_model=list[schemas.GenerationOut])
def list_generations(job_id: int, db: Session = Depends(get_db)):
    return list(db.scalars(select(Generation).where(Generation.job_id == job_id).order_by(Generation.id.desc())))


# ---- applications --------------------------------------------------------

def _app(db: Session, app_id: int) -> Application:
    a = db.get(Application, app_id)
    if a is None:
        raise HTTPException(404, "application not found")
    return a


@app.get("/api/applications", response_model=list[schemas.ApplicationOut])
def list_applications(stage: str | None = None, source: str | None = Query(None, pattern="^(manual|agent)$"),
                      db: Session = Depends(get_db)):
    q = select(Application).order_by(Application.updated_at.desc())
    if stage:
        q = q.where(Application.stage == stage)
    if source:
        q = q.where(Application.source == source)
    return list(db.scalars(q))


@app.patch("/api/applications/{app_id}", response_model=schemas.ApplicationOut)
def update_application(app_id: int, body: schemas.ApplicationPatch, db: Session = Depends(get_db)):
    a = _app(db, app_id)
    try:
        if body.stage:
            a = tracker.move(db, a, body.stage, body.note)
    except ValueError as e:
        raise HTTPException(409, str(e))
    if body.stage:
        tsenta_sync.push_stage(db, a)  # mirror onto Tsenta's tracker; never blocks the change here
    if body.snooze_days:
        a = tracker.snooze(db, a, body.snooze_days)
    if body.notes is not None:
        a.notes = body.notes
        db.commit()
        db.refresh(a)
    return a


@app.delete("/api/applications/{app_id}", status_code=204)
def delete_application(app_id: int, db: Session = Depends(get_db)):
    db.delete(_app(db, app_id))
    db.commit()


@app.get("/api/applications/due", response_model=list[schemas.ApplicationOut])
def due_applications(db: Session = Depends(get_db)):
    return tracker.due(db)


# ---- chat & usage --------------------------------------------------------

@app.post("/api/chat", response_model=schemas.ChatOut)
def chat(body: schemas.ChatIn, db: Session = Depends(get_db), llm: LLM = Depends(get_llm)):
    r = chat_svc.chat(db, llm, body.message, [t.model_dump() for t in body.history])
    return {"reply": r.reply, "route": r.route, "gate": r.gate, "cost_usd": r.cost_usd, "model": r.model}


@app.get("/api/usage")
def get_usage(days: int = Query(7, ge=1, le=90), db: Session = Depends(get_db)):
    return usage.summary(db, days)


# ---- single-container mode: serve the built UI ------------------------------

_static = get_settings().static_dir
if _static:
    from pathlib import Path

    _root = Path(_static).resolve()

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        # Never answer API, connector or discovery paths with the web app: MCP clients probe
        # /.well-known/oauth-* first, and an HTML 200 there makes them give up on the server.
        if path.startswith(("api/", "mcp/", ".well-known/")) or path in ("api", "mcp", ".well-known"):
            raise HTTPException(404)
        f = (_root / path).resolve()
        if path and f.is_file() and f.is_relative_to(_root):
            return FileResponse(f)
        return FileResponse(_root / "index.html")
