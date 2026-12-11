# Setup

## Requirements

| Tool | Version | Why |
|---|---|---|
| Node.js | 20 or newer | Agent CLI and Playwright |
| Spendwise backend + frontend | running | The system under test (see the main README) |
| PostgreSQL access | optional | Deletes the QA agent's own test users after a run |
| Java | 8 or newer | Optional, only to build the Allure HTML report |

## Install

```bash
cd spendwise-qa-agent
npm install
npx playwright install chromium firefox webkit   # browsers (once per machine)
```

## Start the application (local)

```bash
# terminal 1
cd backend && .venv-mac/bin/uvicorn app.main:app --reload --port 8000   # or your venv
# terminal 2
cd frontend && npm run dev
```

Check: `http://localhost:8000/api/health` shows `{"status":"ok","database":"ok"}` and `http://localhost:5173` opens.

## Environments

Environment files live in `config/environments/`. Choose one with `--env <name>` or `QA_ENV`.

| File | Use |
|---|---|
| `local.json` | Developer machine (default) |
| `ci.json` | GitHub Actions (services started by the workflow) |

Override URLs without editing files: `QA_BASE_URL`, `QA_API_URL`, `QA_HEALTH_URL`.

Safety rules built in:

- An environment with `"isProduction": true` is refused.
- Tests create their own throwaway users (`qa_agent_*@qa-agent.example.com`) with random passwords, so they never touch real users' data.
- Cleanup deletes only those users. It runs only when `allowDataCleanup` is true and a database URL is available: `QA_DATABASE_URL`, or locally the `DATABASE_URL` from `backend/.env`. Set `QA_KEEP_DATA=1` to keep the data for debugging.
- No credentials are stored in this folder. Logs and reports pass through a redaction step (passwords in URLs, tokens, `Bearer` values).

## CI

The GitHub Actions workflows are in `.github/workflows/spendwise-ai-qa.yml` and `spendwise-ai-qa-report.yml`. They run on push, pull request, merge to main, nightly and manual dispatch. The only optional secret is `ANTHROPIC_API_KEY`. See [cicd.md](cicd.md).
