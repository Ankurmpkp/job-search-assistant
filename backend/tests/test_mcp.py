import asyncio
import json

from mcp import Client

from app.mcp_server import mcp
from app.services import tracker
from app.services.resume import upsert_resume


def _run(coro):
    return asyncio.run(coro)


def _data(result):
    if result.structured_content is not None:
        sc = result.structured_content
        return sc.get("result", sc) if isinstance(sc, dict) and set(sc) == {"result"} else sc
    return json.loads(result.content[0].text)


def test_tools_listed():
    async def go():
        async with Client(mcp) as c:
            return {t.name for t in (await c.list_tools()).tools}
    names = _run(go())
    assert {"triage_job", "save_job_details", "get_fit", "get_relevant_bullets", "check_tailored_text",
            "list_applications", "move_application", "due_followups", "run_application_agent"} <= names
    assert "add_application" not in names


def test_connector_flow_makes_no_model_calls(db, sample, fake):
    upsert_resume(db, "backend", sample["resume_backend"])
    upsert_resume(db, "fullstack", sample["resume_fullstack"])

    async def go():
        async with Client(mcp) as c:
            t = _data(await c.call_tool("triage_job", {"text": sample["job_backend"]}))
            job_id = t["job"]["id"]
            saved = _data(await c.call_tool("save_job_details", {
                "job_id": job_id, "title": "Senior Backend Engineer", "company": "Globex Payments",
                "must_have": ["Python", "Django or FastAPI", "PostgreSQL", "Kafka", "Kubernetes", "on-call"],
                "nice_to_have": ["Go", "Terraform"],
            }))
            bullets = _data(await c.call_tool("get_relevant_bullets", {"job_id": job_id}))
            bad = _data(await c.call_tool("check_tailored_text", {"text": "Cut latency 95% using Terraform", "resume": "backend"}))
            good = _data(await c.call_tool("check_tailored_text", {"text": "Built Django REST APIs for 40 clinics", "resume": "backend"}))
            app = {"id": tracker.create(db, company="Globex Payments", role="Senior Backend Engineer", job_id=job_id,
                                        stage="applied", source="agent").id}
            moved = _data(await c.call_tool("move_application", {"application_id": app["id"], "stage": "interview", "note": "phone screen booked"}))
            summary = _data(await c.call_tool("pipeline_summary", {}))
            return saved, bullets, bad, good, moved, summary

    saved, bullets, bad, good, moved, summary = _run(go())
    assert saved["job"]["company"] == "Globex Payments"
    assert saved["fit"]["recommended_resume"] == "backend"
    assert "on-call" in saved["unmatched_requirements"]
    assert bullets["resume"] == "backend" and len(bullets["bullets"]) == 6
    assert not bad["ok"] and any("95%" in w for w in bad["warnings"]) and any("Terraform" in w for w in bad["warnings"])
    assert good["ok"]
    assert moved["stage"] == "interview"
    assert "Globex Payments" in summary
    assert fake.calls == []  # Claude in the client does the thinking; the server never calls a model


def test_agent_and_pdf_tools_for_apply_handoff(db, sample):
    import base64

    upsert_resume(db, "backend", sample["resume_backend"])

    async def go():
        async with Client(mcp) as c:
            run = _data(await c.call_tool("run_application_agent", {"text": sample["job_backend"], "allow_cover_letter": False}))
            pdf = _data(await c.call_tool("get_document_pdf", {"generation_id": run["generations"]["bullets"]}))
            return run, pdf

    run, pdf = _run(go())
    assert run["steps"][0]["action"] == "tailor_bullets" and "bullets" in run["generations"]
    raw = base64.b64decode(pdf["pdf_base64"])
    assert raw[:5] == b"%PDF-" and pdf["bytes"] == len(raw) and pdf["filename"].endswith(".pdf")
