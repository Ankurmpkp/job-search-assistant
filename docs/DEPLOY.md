# Deploying

The root `Dockerfile` builds one container with the API, the web UI and the MCP connector. It reads `PORT`, runs migrations on start, and accepts any Postgres URL (`postgres://`, `postgresql://` or `postgresql+psycopg://`).

Set these variables on any host:

| Variable | Value |
|---|---|
| `DATABASE_URL` | Postgres connection string |
| `API_TOKEN` | long random string; the web UI asks for it once |
| `MCP_TOKEN` | long random string; part of the connector URL |
| `LLM_BACKEND` | `api` (or `fake` for a demo) |
| `ANTHROPIC_API_KEY` | only with `LLM_BACKEND=api` |
| `DAILY_BUDGET_USD` | optional, default `0.25` |

Generate tokens with `python -c "import secrets; print(secrets.token_urlsafe(32))"`.

Connector URL after deploy: `https://<your-host>/mcp/<MCP_TOKEN>/`

## Option A: Google Cloud Run + Neon (pay per use, fits the free tiers)

1. Create a free Neon project at neon.com and copy its connection string.
2. Install the gcloud CLI, then:
   ```bash
   gcloud auth login
   gcloud config set project <your-project-id>
   gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com
   gcloud run deploy job-search-assistant --source . --region us-central1 \
     --allow-unauthenticated --min-instances 0 --max-instances 1 --memory 512Mi \
     --set-env-vars "DATABASE_URL=<neon-url>,API_TOKEN=<token>,MCP_TOKEN=<token>,LLM_BACKEND=api,ANTHROPIC_API_KEY=<key>"
   ```
   `--allow-unauthenticated` lets claude.ai reach the connector; the app's own tokens protect it.
3. The command prints the service URL. Redeploy after changes with the same command.

The container sleeps when idle, so the first request after a pause takes a few seconds.

## Option B: Railway (always on, about $5/month)

1. railway.com → New Project → Deploy from GitHub repo → pick this repo. `railway.json` tells it to use the root Dockerfile.
2. In the project, add **Database → PostgreSQL**.
3. On the app service → Variables: add `DATABASE_URL` = `${{Postgres.DATABASE_URL}}`, plus the tokens and backend settings above.
4. Settings → Networking → Generate Domain. Every push to `main` redeploys.
