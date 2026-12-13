"""Review workspace: talk a run through, edit its documents, then decide regardless of fit."""

import re

from app.services import agent, tsenta


def _tailor_from_prompt(req):
    ids = [int(m) for m in re.findall(r"^\[(\d+)\]", req.prompt, re.M)]
    return {"bullets": [{"source_id": i, "text": f"Tailored bullet {i}"} for i in ids],
            "skills_to_emphasize": ["python"], "missing_requirements": ["gcp"]}


def _run(client, sample, fake, fit_score=67):
    client.put("/api/resumes", json={"name": "backend", "text": sample["resume_backend"]})
    client.put("/api/resumes", json={"name": "fullstack", "text": sample["resume_fullstack"]})
    fake.responders["tailor"] = _tailor_from_prompt
    steps = iter([{"action": "tailor_bullets", "resume": "backend"}, {"action": "add_to_tracker"},
                  {"action": "finish", "verdict": "maybe", "summary": "Moderate fit."}])
    fake.responders["agent_step"] = lambda req: {"thought": "", "resume": "", "verdict": "", "summary": "", **next(steps)}
    run = client.post("/api/agent/run", json={"text": sample["job_backend"], "allow_cover_letter": False}).json()
    assert run["status"] == "done", run
    return run


def test_detail_shows_documents_and_tracker_row(client, sample, fake):
    run = _run(client, sample, fake)
    d = client.get(f"/api/agent/runs/{run['id']}").json()
    assert d["run"]["id"] == run["id"] and d["job"]["id"] == run["job_id"]
    assert d["bullets"]["id"] == run["generations"]["bullets"] and d["bullets"]["output"]["bullets"]
    assert d["cover_letter"] is None and d["application"]["source"] == "agent"
    assert d["messages"] == [] and set(d["resumes"]) == {"backend", "fullstack"}
    assert client.get("/api/agent/runs/9999").status_code == 404


def test_hand_edit_creates_new_version_and_flags_fabrication(client, sample, fake):
    run = _run(client, sample, fake)
    d = client.get(f"/api/agent/runs/{run['id']}").json()
    first = d["bullets"]
    items = [{"source_id": b["source_id"], "text": b["text"]} for b in first["output"]["bullets"]]
    items[0]["text"] = "Cut latency by 97% using Kubernetes"  # number and skill not on the resume
    items = items[:-1]  # dropping a bullet keeps the original line in the PDF
    d2 = client.put(f"/api/agent/runs/{run['id']}/bullets", json={"bullets": items}).json()
    assert d2["bullets"]["id"] != first["id"]
    assert len(d2["bullets"]["output"]["bullets"]) == len(items)
    assert d2["bullets"]["output"]["bullets"][0]["original"] == first["output"]["bullets"][0]["original"]
    assert any("97%" in w for w in d2["bullets"]["warnings"])
    # The PDF follows the current version.
    pdf = client.get(f"/api/generations/{d2['bullets']['id']}/pdf")
    assert pdf.status_code == 200 and pdf.content[:5] == b"%PDF-"
    bad = client.put(f"/api/agent/runs/{run['id']}/bullets", json={"bullets": [{"source_id": 123456, "text": "x"}]})
    assert bad.status_code == 422


def test_conversation_can_edit_bullets_and_letter_with_history(client, sample, fake):
    run = _run(client, sample, fake)
    d = client.get(f"/api/agent/runs/{run['id']}").json()
    sid = d["bullets"]["output"]["bullets"][0]["source_id"]
    seen = []

    def review(req):
        seen.append(req)
        if len(seen) == 1:
            return {"reply": "The main gap is GCP; your AWS work is the closest match.", "edit_bullets": False,
                    "bullets": [], "edit_letter": False, "letter": ""}
        return {"reply": "Led with Python and added a short letter.", "edit_bullets": True,
                "bullets": [{"source_id": sid, "text": "Python services on AWS"}],
                "edit_letter": True, "letter": "I build backend services in Python on AWS."}

    fake.responders["review"] = review
    r1 = client.post(f"/api/agent/runs/{run['id']}/messages", json={"message": "What's the biggest gap?"})
    assert r1.status_code == 200, r1.text
    assert r1.json()["bullets"]["id"] == d["bullets"]["id"]  # no edit asked, no new version
    assert "<application>" in seen[0].prompt and "Current bullets" in seen[0].prompt
    assert seen[0].model == "claude-sonnet-5-5"

    r2 = client.post(f"/api/agent/runs/{run['id']}/messages", json={"message": "Lead with Python and write a letter"}).json()
    assert [m["role"] for m in r2["messages"]] == ["user", "assistant", "user", "assistant"]
    assert r2["messages"][-1]["changed"] == ["bullets", "cover letter"]
    assert r2["bullets"]["output"]["bullets"] == [{"source_id": sid, "text": "Python services on AWS",
                                                   "original": d["bullets"]["output"]["bullets"][0]["original"]}]
    assert r2["cover_letter"]["output"]["letter"].startswith("I build backend")
    # The second turn saw the first one.
    assert [m["role"] for m in seen[1].history] == ["user", "assistant"]
    assert r2["run"]["cost_usd"] >= run["cost_usd"]


def test_retailor_with_other_resume(client, sample, fake):
    run = _run(client, sample, fake)
    d = client.post(f"/api/agent/runs/{run['id']}/retailor", json={"kind": "bullets", "resume": "fullstack"}).json()
    from_db = client.get(f"/api/agent/runs/{run['id']}").json()
    assert from_db["bullets"]["id"] == d["bullets"]["id"] != run["generations"]["bullets"]
    assert client.post(f"/api/agent/runs/{run['id']}/retailor", json={"kind": "bullets", "resume": "nope"}).status_code == 422


def test_apply_regardless_of_fit_and_skip(client, sample, fake, db, monkeypatch):
    run = _run(client, sample, fake)
    rid = run["id"]
    # Not connected -> clear message, nothing sent.
    r = client.post(f"/api/agent/runs/{rid}/decision", json={"decision": "apply"})
    assert r.status_code == 422 and ("link" in r.json()["detail"] or "Tsenta" in r.json()["detail"])

    from app.models import Job
    job = db.get(Job, run["job_id"])
    job.url = "https://jobs.lever.co/globex/1"
    db.commit()
    monkeypatch.setattr(tsenta, "status", lambda _db: {"connected": True})
    sent = []

    def fake_apply(_db, **kw):
        sent.append(kw)
        return tsenta.ApplyResult("app-9", "https://tsenta.example/approve/app-9", "Waiting", "", "Backend")

    monkeypatch.setattr(tsenta, "apply", fake_apply)
    out = client.post(f"/api/agent/runs/{rid}/decision", json={"decision": "apply"}).json()
    assert out["decision"] == "applied" and out["approval_url"].endswith("app-9")
    assert len(sent) == 1 and sent[0]["pdf"][:5] == b"%PDF-" and sent[0]["resume_variant"] == "backend"
    # Second click does not send twice.
    again = client.post(f"/api/agent/runs/{rid}/decision", json={"decision": "apply"}).json()
    assert again["already_sent"] and len(sent) == 1
    d = client.get(f"/api/agent/runs/{rid}").json()
    assert d["run"]["decision"] == "applied" and d["application"]["external"]["application_id"] == "app-9"


def test_skip_withdraws_tracker_row(client, sample, fake):
    run = _run(client, sample, fake)
    out = client.post(f"/api/agent/runs/{run['id']}/decision", json={"decision": "skip"}).json()
    assert out["decision"] == "skipped"
    d = client.get(f"/api/agent/runs/{run['id']}").json()
    assert d["application"]["stage"] == "withdrawn" and d["run"]["decision"] == "skipped"
