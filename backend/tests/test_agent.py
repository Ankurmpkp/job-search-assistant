"""Application agent: the model picks actions; code enforces caps and refuses repeats."""

from app.services import agent


def _load(client, sample):
    client.put("/api/resumes", json={"name": "backend", "text": sample["resume_backend"]})
    client.put("/api/resumes", json={"name": "fullstack", "text": sample["resume_fullstack"]})


def _script(fake, decisions):
    seen = []

    def responder(req):
        seen.append(req.prompt)
        d = decisions[min(len(seen) - 1, len(decisions) - 1)]
        return {"thought": "", "resume": "", "verdict": "", "summary": "", **d}

    fake.responders["agent_step"] = responder
    return seen


def test_agent_tailors_tracks_and_finishes(client, sample, fake):
    _load(client, sample)
    prompts = _script(fake, [
        {"action": "tailor_bullets", "resume": "backend"},
        {"action": "add_to_tracker"},
        {"action": "finish", "verdict": "apply", "summary": "Strong backend fit."},
    ])
    r = client.post("/api/agent/run", json={"text": sample["job_backend"], "allow_cover_letter": False})
    assert r.status_code == 200, r.text
    run = r.json()
    assert run["status"] == "done" and run["verdict"] == "apply"
    assert [s["action"] for s in run["steps"]] == ["tailor_bullets", "add_to_tracker", "finish"]
    assert "bullets" in run["generations"] and run["application_id"]
    # Each decision sees what happened before it.
    assert "tailor_bullets(backend) -> ok" in prompts[1]
    # Decisions use the small model; only tailoring uses the larger one.
    models = {c.feature: c.model for c in fake.calls}
    assert models["agent_step"] == "claude-haiku-5-5" and models["tailor"] == "claude-sonnet-5-5"
    apps = client.get("/api/applications").json()
    assert len(apps) == 1 and apps[0]["resume_variant"] == "backend"
    assert client.get("/api/agent/runs").json()[0]["id"] == run["id"]


def test_agent_refuses_repeats_and_disallowed_letters_and_stops_early(client, sample, fake):
    _load(client, sample)
    _script(fake, [
        {"action": "write_cover_letter", "resume": "backend"},
        {"action": "add_to_tracker"},
        {"action": "add_to_tracker"},
    ])
    run = client.post("/api/agent/run", json={"text": sample["job_backend"], "allow_cover_letter": False}).json()
    obs = [s["observation"] for s in run["steps"]]
    assert obs[0].startswith("refused: cover letters are not allowed")
    assert obs[1].startswith("ok: saved to tracker")
    assert obs[2].startswith("refused: add_to_tracker already done")
    # Two refusals in a row (steps 1 and 3 are not consecutive, so this is the 2nd in a row at step 4).
    assert run["status"] == "stopped" and len(run["steps"]) == 4 and "not allowed" in run["summary"]
    assert not any(c.feature == "cover_letter" for c in fake.calls)


def test_agent_respects_run_budget(client, sample, fake, monkeypatch):
    _load(client, sample)
    monkeypatch.setitem(agent.TAILOR_COST_ESTIMATE, "tailor_bullets", 10.0)
    _script(fake, [{"action": "tailor_bullets"}, {"action": "finish", "verdict": "maybe", "summary": "x"}])
    run = client.post("/api/agent/run", json={"text": sample["job_backend"]}).json()
    assert run["steps"][0]["observation"].startswith("refused: not enough run budget")
    assert not any(c.feature == "tailor" for c in fake.calls)


def test_agent_needs_input(client):
    assert client.post("/api/agent/run", json={"text": "too short"}).status_code == 422


def test_agent_stops_at_step_cap(client, sample, fake, monkeypatch):
    from app.config import get_settings

    _load(client, sample)
    monkeypatch.setattr(get_settings(), "agent_max_steps", 2)
    _script(fake, [{"action": "add_to_tracker"}, {"action": "tailor_bullets"}, {"action": "finish"}])
    run = client.post("/api/agent/run", json={"text": sample["job_backend"]}).json()
    assert run["status"] == "stopped" and len(run["steps"]) == 2 and "2 steps" in run["summary"]


def test_agent_from_link_fetches_then_decides(db, llm, fake, sample):
    import httpx

    from app.services import job_fetch
    from app.services.resume import upsert_resume

    upsert_resume(db, "backend", sample["resume_backend"])
    posting = sample["job_backend"]
    gh = {"title": "Senior Backend Engineer", "company_name": "Acme", "location": {"name": "Remote"},
          "content": "<p>" + posting.replace("\n", "</p><p>") + "</p>", "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/9"}
    f = job_fetch.Fetcher(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=gh)), check_ips=False)
    prompts = _script(fake, [{"action": "add_to_tracker"}, {"action": "finish", "verdict": "apply", "summary": "ok"}])
    run = agent.run(db, llm, url="https://job-boards.greenhouse.io/acme/jobs/9", fetcher=f)
    assert run.status == "done"
    assert run.steps[0]["action"] == "fetch_job" and "from greenhouse" in run.steps[0]["observation"]
    from app.models import Job

    job = db.get(Job, run.job_id)
    assert (job.title, job.company, job.url) == ("Senior Backend Engineer", "Acme", gh["absolute_url"])
    assert "fetch_job -> ok" in prompts[0]


def test_agent_link_failure_is_reported(client):
    r = client.post("/api/agent/run", json={"url": "https://www.linkedin.com/jobs/view/1"})
    assert r.status_code == 200
    run = r.json()
    assert run["status"] == "error" and "LinkedIn blocks" in run["summary"]
