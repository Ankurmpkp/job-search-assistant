# Job Search Assistant

A personal assistant for a job search: it triages job postings against your resumes, tailors bullets and cover letters, tracks applications and follow-ups, and answers job-search questions. It runs on the Claude API, with **cost as a first-class design goal**: every model call goes through one layer that caches, routes by difficulty, enforces a daily budget and records what each feature costs.

**Stack:** Python 3.13 · FastAPI · SQLAlchemy 2 · Alembic · PostgreSQL · Angular 22 (standalone, signals, zoneless) · Docker Compose · GitHub Actions

![Triage](docs/screenshots/triage.png)

## Features

| Feature | What it does | Model use |
|---|---|---|
| **Job triage** | Paste a posting; get title, company, level, years, must-have and nice-to-have skills, then a fit score for each resume variant with matched skills and gaps, and a recommended variant (backend vs fullstack). | Rules extract skills, years, level and remote for free. One small-model call extracts title, company and the must-have split. A posting seen before is free. |
| **Resume upload** | Upload each resume variant as a PDF (or paste text). Bullets, sections, skills and months of experience are parsed out; education dates are ignored. | None: text extraction with pypdf and rules. |
| **Tailoring** | Rewrites the most relevant resume bullets for a role, or drafts a cover letter, using only facts from your resume. | Larger model, cached resume prefix, capped JSON output. |
| **PDF download** | One click builds a one-page PDF of the chosen resume with the tailored bullets swapped in (or the cover letter), named for the company. | None: fpdf2, shrinks the font until it fits one page. |
| **Fabrication check** | Flags any tailored bullet or letter that adds a number or a skill not on your resume, or points at a bullet that does not exist. | None (plain code). |
| **Application agent** | Paste a job link (Greenhouse, Lever, Ashby and Workday are read from their public APIs; other career pages from schema.org data or page text; LinkedIn and Indeed are refused, paste text instead) and the agent decides what to prepare: tailored bullets, a cover letter, a tracker entry, or skip, and explains each step. The model only picks from a fixed action list; code runs the action, refuses repeats and disallowed actions, and stops at 6 steps or $0.05 per run. Every step, its reasoning and its cost is logged. | Small model for each decision (JSON action against a schema); larger model only for tailoring. |
| **Run review** | Every agent run has a review page: talk the application through (fit, gaps, positioning), ask for edits ("lead with Python", "optimize for ATS") or edit bullets and the cover letter by hand, draft again from the other resume, then apply via Tsenta or skip, whatever the fit score. Each edit is stored as a new version and re-checked for invented numbers or skills. | Larger model only when you send a message or ask for a fresh draft; hand edits cost nothing. |
| **Tsenta auto-apply and sync** | Connect a Tsenta account once (OAuth 2.1 with PKCE and dynamic client registration; tokens encrypted at rest). For strong matches (fit 70+, no fabrication warnings) the agent uploads the tailored PDF to Tsenta over MCP and creates the application; you approve it on Tsenta. Sync works both ways: Tsenta's send status and its Tracker board (interviews, rejections it detects) move stages forward here, and stage changes made here update the Tsenta Tracker row. | None (Tsenta does the submitting). |
| **Daily prep** | Every weekday evening (Cloud Scheduler, or Run now) the app reads Amazon, Microsoft, Apple and Meta's own careers sites for new US roles, drops them by title, level, years required (more than 4) and clearance, skips anything seen before or already tracked, scores the rest against each resume, and queues strong matches within each company's limit (for example Meta 3 per 90 days; extra matches wait as HOLD). Queue rows expire after 2 days. The agent prepares a tailored resume for the top 5, and an email lists the queue. Click Approve on a role and the [apply bot](apply_bot/README.md) on your Mac fills the company's form, uploads the tailored resume and submits it, pausing for CAPTCHAs, sign-ins and questions it can't answer. Nothing is submitted without your Approve. | Scanning, filters, scoring and limits are code. One small-model extraction per posting that passes the filters; agent runs only for the top rows. |
| **Tracker** | Applications the agent created (there is no manual add), with a stage machine (saved → applied → screening → interview → offer / rejected / withdrawn), full history, and automatic follow-up dates per stage. | None. |
| **Assistant chat** | Job-search questions with your pipeline as context. Declines anything off-topic. | "What's due" and "pipeline status" are answered by code. Off-topic gate is keyword rules first, a tiny classifier only when unclear. Answers use the small model. |
| **claude.ai connector** | An MCP server inside the API exposes triage, fit, relevant bullets, the fabrication check and the tracker as tools, so Claude in claude.ai (or any MCP client) can use the app directly. | None: the tools return data and Claude in the client does the reading and writing on your plan, so connector use costs no API credits. |
| **Cost dashboard** | Today's spend against the cap, 7-day history, spend and cache hits per feature and per model, money saved by caching. | None. |

![Tracker](docs/screenshots/tracker.png)

## How it keeps model cost low

All model calls go through [`app/llm/client.py`](backend/app/llm/client.py):

1. **Deterministic code first.** Skill extraction (a vocabulary of ~60 skills with aliases), years, seniority, fit scoring, bullet selection, the tracker and follow-ups are plain Python and SQL.
2. **Result cache.** Each request is hashed (feature, prompt, schema, history). An identical request is answered from Postgres at $0, even when the budget is exhausted. Postings are also de-duplicated by content hash.
3. **Routing by difficulty.** `cheap` tier (Claude Haiku 5.5) for extraction, classification and chat; `smart` tier (Claude Sonnet 5.5, low effort) only for writing. Haiku runs with thinking off.
4. **Prompt caching.** Each feature has a fixed system prompt marked as a cache breakpoint. For tailoring that prefix includes the whole resume, so later requests for other jobs read it at the cache price.
5. **Small inputs.** Legal boilerplate is stripped from postings; tailoring sends the extracted job facts, not the posting; code picks the 6 most relevant bullets; chat keeps only the last 6 turns and a compact pipeline snapshot.
6. **Capped, structured output.** Every call has a per-task `max_tokens` and a JSON schema.
7. **Daily budget guard.** Before a call, its worst-case cost is checked against what is left today. Above 80% of the cap, `smart` work is downgraded to the cheap model; at the cap, model calls stop and triage falls back to rules-only extraction instead of failing.
8. **Usage log.** Every call records tokens (input, cache read, cache write, output), dollars, and what it would have cost uncached.

### Estimated cost

Prices per million tokens (Dec 2026): Haiku 5.5 $0.10 in / $0.50 out; Sonnet 5.5 $2 in / $10 out / $0.10 cache read. The per-call figures below are estimates from typical token counts, not measurements. The dashboard shows real numbers once you run it with a key.

| Call | Typical tokens | Est. cost |
|---|---|---|
| Triage extraction (Haiku) | 1.2K in, 0.3K out | $0.0003 |
| Off-topic classifier (Haiku) | 0.15K in, 10 out | $0.00002 |
| Chat answer (Haiku) | 0.8K in, 0.3K out | $0.0002 |
| Tailor bullets (Sonnet) | 1.5K cached + 0.6K in, 0.9K out | $0.010 |
| Cover letter (Sonnet) | 1.5K cached + 0.3K in, 0.45K out | $0.005 |

A busy day (15 postings, 5 tailorings, 3 letters, 20 chats) is about **$0.08**, roughly $2 to $3 a month. The default cap is $0.25 a day.

## Run it

```bash
cp .env.example .env          # set ANTHROPIC_API_KEY, or LLM_BACKEND=fake for an offline demo
docker compose up -d --build
docker compose exec api python -m app.seed   # optional: loads two sample resumes
```

UI: http://localhost:8080 · API docs: http://localhost:8000/docs

### LLM backends

Set `LLM_BACKEND` in `.env`:

- `api` — Anthropic API key. Claude Max, Ultra and Team plans include monthly API credits that can be used here: claude.ai **Settings → Billing → API credits**, link a Claude Console organization, then create a key in the Console.
- `cli` — the local `claude` CLI in print mode, signed in with your Claude plan, so usage counts against plan limits instead of an API key. Needs the CLI installed and logged in, so run the backend on your machine rather than in Docker:
  ```bash
  cd backend && pip install -e . && LLM_BACKEND=cli uvicorn app.main:app --reload
  cd frontend && npm ci && npx ng serve     # http://localhost:4200, proxies /api
  ```
- `fake` — deterministic offline responses with estimated token counts. Used by the tests.

## Use it from claude.ai (MCP connector)

The backend serves an MCP endpoint at `/mcp/<MCP_TOKEN>/` (streamable HTTP) when `MCP_TOKEN` is set. Its 14 tools never call a model, so when you use the app through claude.ai, the thinking runs on your Claude plan instead of API credits.

1. Put a long random `MCP_TOKEN` and `API_TOKEN` in `.env` (see `.env.example`). The tunnel makes the whole app public: `API_TOKEN` locks the web UI and REST API (the UI asks for it once), and the token in the MCP URL protects the connector, so keep that URL private.
2. Start the stack with a Cloudflare quick tunnel:
   ```bash
   docker compose --profile connector up -d --build
   docker compose logs tunnel | grep -o 'https://[a-z0-9-]*\.trycloudflare\.com'
   ```
3. In claude.ai: **Settings → Connectors → Add custom connector**, URL `https://<tunnel-host>/mcp/<MCP_TOKEN>/`. The same tunnel host also serves the web UI.
4. Ask things like "triage this posting", "which resume fits better?", "tailor my bullets for job 3 and check them", "what follow-ups are due?", "move Globex to interview".

The connector works while the stack and tunnel are running, and a quick-tunnel URL changes on each restart. For an always-available URL, deploy the single-container image: see [docs/DEPLOY.md](docs/DEPLOY.md) (Google Cloud Run + Neon, which fits their free tiers, or Railway).

Tools: `list_resumes`, `get_resume`, `triage_job`, `save_job_details`, `get_fit`, `list_jobs`, `get_relevant_bullets`, `check_tailored_text`, `list_applications`, `pipeline_summary`, `due_followups`, `add_application`, `move_application`, `snooze_followup`.

## Layout

```
backend/
  app/llm/        client.py (cache, routing, budget, logging) · backends.py (api, cli, fake) · pricing.py
  app/services/   triage · tailor · tracker · chat · usage · resume parsing · skills vocabulary
  app/main.py     REST API
  app/mcp_server.py  MCP tools for the claude.ai connector
  alembic/        migrations
  tests/          pytest (SQLite locally, SQLite + Postgres in CI)
frontend/src/app/ Angular pages: triage, tracker, assistant, cost, resumes
```

## Tests

```bash
cd backend && pip install -e ".[dev]" && pytest
cd frontend && npm ci && npx ng test --watch=false
```

CI runs the backend tests on SQLite and Postgres, checks that migrations match the models, runs the Angular tests and build, then brings up the full Compose stack and smoke-tests triage through nginx.

## Roadmap (v2)

- Inbox helper: sort recruiter email into interview / rejection / action needed and draft replies for approval.
- Interview prep: likely questions and STAR stories built from resume bullets.
- Daily brief through the Message Batches API (50% cheaper, runs overnight).
