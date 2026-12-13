from datetime import date, timedelta

from app.services import chat as chat_svc
from app.services import tracker
from app.services.resume import upsert_resume
from app.services.tailor import check_bullets, check_letter


def _load(client, sample):
    client.put("/api/resumes", json={"name": "backend", "text": sample["resume_backend"]})
    client.put("/api/resumes", json={"name": "fullstack", "text": sample["resume_fullstack"]})


def test_triage_scores_and_caches(client, sample, fake):
    _load(client, sample)
    fake.responders["triage"] = lambda req: {
        "title": "Senior Backend Engineer", "company": "Globex Payments", "location": "New York, NY",
        "must_have": ["Python", "Django or FastAPI", "PostgreSQL", "Kafka", "Docker", "Kubernetes", "REST APIs", "on-call experience"],
        "nice_to_have": ["Go", "Terraform", "AWS"], "summary": ["Build payment APIs."],
    }
    r = client.post("/api/jobs/triage", json={"text": sample["job_backend"]}).json()
    job = r["job"]
    assert job["company"] == "Globex Payments" and job["extracted_by"] == "model"
    assert job["min_years"] == 5 and job["seniority"] == "senior"
    assert "Terraform" in job["nice_to_have"]
    assert r["fit"]["recommended_resume"] == "backend"
    best = next(f for f in r["fit"]["fits"] if f["resume"] == "backend")
    assert best["gaps"] == [] and best["verdict"] == "strong"
    assert any("on-call" in n for n in r["notes"])
    # equal-opportunity boilerplate is stripped before the model sees the posting
    assert "equal opportunity" not in fake.calls[0].prompt.lower()

    again = client.post("/api/jobs/triage", json={"text": sample["job_backend"]}).json()
    assert again["cached"] and len(fake.calls) == 1


def test_triage_falls_back_to_rules_when_over_budget(client, sample, settings, db):
    from app.models import LLMCall
    db.add(LLMCall(feature="x", tier="smart", model="m", backend="fake", cost_usd=1.0))
    db.commit()
    r = client.post("/api/jobs/triage", json={"text": sample["job_backend"]}).json()
    assert r["job"]["extracted_by"] == "rules"
    assert "Kafka" in r["job"]["must_have"]
    assert any("budget" in n for n in r["notes"])


def test_tailor_flags_invented_facts(db, sample):
    resume = upsert_resume(db, "backend", sample["resume_backend"])
    b = resume.bullets[1]  # "Cut p95 latency ... 900 ms to 210 ms ..."
    out = {"bullets": [
        {"source_id": b.id, "text": "Cut p95 latency from 900 ms to 210 ms using Redis and PostgreSQL"},
        {"source_id": b.id, "text": "Cut latency by 80% with Redis and Terraform"},
        {"source_id": 99999, "text": "Led a team"},
    ]}
    w = check_bullets(out, {b.id: b}, resume)
    assert len(w) == 3
    assert "80%" in w[0] and "Terraform" in w[1] and "real resume bullet" in w[2]
    assert check_letter("I built Django APIs for 40 clinics.", resume) == []


def test_tailor_endpoint_uses_smart_model_and_cached_resume_prefix(client, sample, fake):
    _load(client, sample)
    job = client.post("/api/jobs/triage", json={"text": sample["job_backend"]}).json()["job"]
    r1 = client.post(f"/api/jobs/{job['id']}/tailor", json={"kind": "bullets"}).json()
    r2 = client.post(f"/api/jobs/{job['id']}/tailor", json={"kind": "cover_letter"}).json()
    assert r1["resume"] == "backend"
    tailor_calls = [c for c in fake.calls if c.feature in ("tailor", "cover_letter")]
    assert all(c.model == "claude-sonnet-5-5" for c in tailor_calls)
    assert tailor_calls[0].system == tailor_calls[1].system  # same cacheable prefix
    assert "Must have:" in tailor_calls[0].prompt and "equal opportunity" not in tailor_calls[0].prompt.lower()
    assert r2["generation"]["kind"] == "cover_letter"


def test_tracker_flow(db):
    today = date(2026, 12, 1)
    a = tracker.create(db, company="Globex", role="Backend Engineer", today=today)
    assert a.follow_up_on == today + timedelta(days=3)
    a = tracker.move(db, a, "applied", today=today)
    assert a.applied_on == today and a.follow_up_on == today + timedelta(days=7)
    assert tracker.due(db, today + timedelta(days=6)) == []
    assert [x.id for x in tracker.due(db, today + timedelta(days=7))] == [a.id]
    a = tracker.move(db, a, "rejected", today=today)
    assert a.follow_up_on is None and len(a.events) == 3
    try:
        tracker.move(db, a, "offer")
        raise AssertionError("expected InvalidTransition")
    except tracker.InvalidTransition:
        pass


def test_applications_api(client, db):
    assert client.post("/api/applications", json={"company": "X", "role": "Y"}).status_code == 405  # agent-only
    app_id = tracker.create(db, company="Initech", role="SWE", stage="applied", source="agent").id
    assert client.patch(f"/api/applications/{app_id}", json={"stage": "offer"}).status_code == 409
    r = client.patch(f"/api/applications/{app_id}", json={"stage": "interview", "note": "onsite"})
    assert r.json()["stage"] == "interview"


def test_gate_rules():
    assert chat_svc.gate_rules("Can you help me prep for a system design interview?") is True
    assert chat_svc.gate_rules("Give me a pasta recipe") is False
    assert chat_svc.gate_rules("hmm what do you think") is None


def test_chat_routes(client, fake, db):
    tracker.create(db, company="Initech", role="SWE", stage="applied", source="agent")
    r = client.post("/api/chat", json={"message": "pipeline status"}).json()
    assert r["route"] == "command" and "Initech" in r["reply"] and fake.calls == []

    r = client.post("/api/chat", json={"message": "Tell me a joke about cats"}).json()
    assert r["route"] == "refused" and r["gate"] == "rules" and fake.calls == []

    fake.responders["gate"] = lambda req: {"on_topic": False}
    r = client.post("/api/chat", json={"message": "what do you think about this?"}).json()
    assert r["route"] == "refused" and r["gate"] == "model"
    assert fake.calls[-1].model == "claude-haiku-5-5" and fake.calls[-1].max_tokens <= 60

    r = client.post("/api/chat", json={"message": "How should I follow up with Initech?",
                                       "history": [{"role": "user", "content": f"old {i}"} for i in range(20)]}).json()
    assert r["route"] == "model"
    last = fake.calls[-1]
    assert last.feature == "chat" and len(last.history) == 6 and "Initech" in last.prompt


def test_usage_dashboard(client, sample, fake):
    _load(client, sample)
    client.post("/api/jobs/triage", json={"text": sample["job_backend"]})
    job_id = client.get("/api/jobs").json()[0]["id"]
    client.post(f"/api/jobs/{job_id}/tailor", json={"kind": "bullets"})
    client.post(f"/api/jobs/{job_id}/tailor", json={"kind": "bullets"})  # result cache hit
    u = client.get("/api/usage").json()
    feats = {f["key"]: f for f in u["by_feature"]}
    assert feats["tailor"]["calls"] == 2 and feats["tailor"]["cache_hits"] == 1
    assert u["budget"]["mode"] == "normal" and u["total_usd"] > 0
    assert u["saved_usd"] > 0
    assert len(u["per_day"]) == 7


def test_generation_pdf_swaps_tailored_bullets(client, sample, db):
    import io

    from pypdf import PdfReader

    from app.models import Generation

    _load(client, sample)
    job = client.post("/api/jobs/triage", json={"text": sample["job_backend"]}).json()["job"]
    gen_id = client.post(f"/api/jobs/{job['id']}/tailor", json={"kind": "bullets"}).json()["generation"]["id"]
    resume = client.get("/api/resumes").json()
    backend = next(r for r in resume if r["name"] == "backend")
    original = backend["bullets"][0]["text"]
    g = db.get(Generation, gen_id)
    g.output = {"bullets": [{"source_id": backend["bullets"][0]["id"], "original": original,
                             "text": "Tailored first bullet about Django REST APIs"}]}
    db.commit()

    r = client.get(f"/api/generations/{gen_id}/pdf")
    assert r.status_code == 200 and r.content[:5] == b"%PDF-"
    assert r.headers["x-bullets-swapped"] == "1"
    assert r.headers["content-disposition"].endswith('.pdf"')
    text = PdfReader(io.BytesIO(r.content)).pages[0].extract_text()
    assert "Tailored first bullet" in text and original[:30] not in text

    letter = client.post(f"/api/jobs/{job['id']}/tailor", json={"kind": "cover_letter"}).json()["generation"]["id"]
    r = client.get(f"/api/generations/{letter}/pdf")
    assert r.status_code == 200 and "Cover_Letter" in r.headers["content-disposition"]
    assert client.get("/api/generations/99999/pdf").status_code == 404
