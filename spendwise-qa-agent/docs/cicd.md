# CI/CD integration (GitHub Actions)

This connects the existing QA agent to GitHub Actions. Nothing in the agent was replaced. The pipeline calls the agent's own steps through one adapter:

```
event ─► change detection ─► impact analysis ─► test case generation (review diff) ─► automation mapping
      ─► automation validation (untrusted code) ─► phased Playwright execution ─► failure analysis (+ optional AI)
      ─► reports (HTML / Allure / JSON / CSV / JUnit) ─► quality gates ─► artifacts, check run, PR comment
```

## Files

| File | Purpose |
|---|---|
| `.github/workflows/spendwise-ai-qa.yml` | Main pipeline. It runs PR code and has a **read-only** token. |
| `.github/workflows/spendwise-ai-qa-report.yml` | Trusted `workflow_run` publisher. It creates the JUnit check run and posts or updates the PR comment. |
| `agent/cicd/adapter.mjs` | CI adapter: inputs → full agent flow → `reports/ci/qa-result.json`, `pr-summary.md` and the exit code. |
| `agent/cicd/pr-comment.mjs` | Dependency-free PR comment renderer. It validates and sanitises the JSON and refuses stale results. |
| `agent/lib/impact.mjs` | Change detection, change-type classification, risk and regression scope. |
| `agent/lib/validate.mjs` | Pre-run validation: tsc, lint (if configured), safety scan, discovery, dependencies and browsers. |
| `agent/lib/ai.mjs` | Optional Claude root-cause hypotheses, with a rule-based fallback. |
| `config/qa-pipeline-config.json` | Per-event scope and projects, change-detection rules, retries, timeouts, validation, AI and outcome policy. |
| `config/quality-gates.json` | Gate thresholds (G1–G12). |
| `ci-tests/cicd.test.mjs` | Unit tests: event mapping, classification, plan selection, PR comment safety, AI fallback, workflow static checks. |
| `ci-tests/scenarios.mjs` | End-to-end local validation of the 10 required scenarios against the running app. |
| `scripts/hooks/pre-push`, `scripts/install-hooks.mjs` | Optional local pre-push smoke run. |

## Triggers and what runs

| Event | Adapter event | Default scope | Projects |
|---|---|---|---|
| Push to a branch without an open PR | `push` | impacted | api, chromium |
| PR opened, synchronize, reopened or ready_for_review | `pull_request` | impacted | api, chromium |
| Push to `main` (merge) | `merge` | full | api, chromium, firefox, webkit |
| Nightly 02:30 UTC | `schedule` | full | all four |
| Manual (Run workflow) | `manual` | choose auto, smoke, impacted or full | api, chromium (+ all browsers for full) |

- **Duplicate runs:** the `route` job skips a branch push when that branch has an open PR, because the `pull_request` run covers it. Draft PRs are skipped until they are marked ready for review.
- **Obsolete runs:** the concurrency group is per PR (or per ref). A new commit cancels the running job, except on `main`, where every merge is validated.

### Test phases

The adapter builds the plan. Each test case runs in exactly one phase, and empty phases are recorded as skipped with a reason.

| Phase | When | What |
|---|---|---|
| A | always | Environment validation (API health, database, web app; retried) → **BLOCKED** if unhealthy |
| B | CI | Build and deploy to the ephemeral environment (the workflow: Postgres service, `alembic upgrade`, uvicorn, `vite build` + `vite preview`) |
| C | always | Smoke (`@smoke`) |
| D | NEW FEATURE | UI and functional tests of new features |
| E | MODIFIED, BUG FIX or REFACTORING | UI and functional tests of modified features |
| F | targeted | `@regression` tests of impacted modules |
| G | targeted | API and integration tests of the changed features |
| T | test-only changes | Tests in changed automation files |
| H | full scope | Everything except smoke. Used on merge and nightly runs, and whenever the change analysis is uncertain |

Full regression is forced when any reason in `changeDetection.broadenToFullRegressionWhen` applies:
- unknown or unmapped files
- application dependency changes
- platform changes (database, config, migrations)
- a changed feature with no requirement spec

### Change types

The change types are NEW FEATURE, MODIFIED FEATURE, BUG FIX, REFACTORING, CONFIGURATION CHANGE, TEST-ONLY CHANGE and UNKNOWN CHANGE. The reasons for each classification are shown in `reports/json/impact-analysis-latest.md`. That file also has the required table:
- Commit ID, Branch Name, Pull Request ID
- Changed Files, Affected Features, Affected Modules
- Risk Level, Recommended Tests, Regression Impact

### Test case generation and approval

Test cases are generated only from `knowledge-base/requirements/<FEATURE>.json`, so no requirements are invented. In CI the cases are regenerated and compared with the committed set:
- New, changed, removed and duplicate cases are listed in `qa-result.json` and in the PR comment as **PENDING REVIEW**.
- Unchanged cases are reused and shown as **APPROVED**.
- The pipeline never commits anything.
- A reviewer approves a change by running `npm run generate-tests` locally and committing the result in a PR.

Changed modules without a requirement spec are listed as coverage gaps.

### Validation of automation (generated code is untrusted)

The checks below run before any test executes:

| Check | Result if it fails |
|---|---|
| Type errors in hand-written automation | **FAILED** → nothing runs, outcome **BLOCKED** |
| Type errors in `automation/tests/generated/` | **QUARANTINED** → the file is excluded (`QA_QUARANTINE`) and its cases are "Not Run" |
| Safety scan of generated files: `child_process`, `eval`, file writes, non-local URLs, `.only`, credentials, `process.env` outside `QA_*` | **QUARANTINED** |
| Discovery (`playwright test --list`) | **FAILED** |
| Dependency and browser check | **FAILED** |
| Lint | Runs only if an eslint config exists; otherwise recorded as skipped |

## Outputs

`reports/ci/qa-result.json` (schemaVersion 1) is the structured result. Every field traces to the commit:

| Field | Contents |
|---|---|
| `trace` | commitSha, baseSha, branch, targetBranch, prId, event, qaRunId, ciRunId, ciRunUrl, forkPullRequest |
| `featureAnalysis` | Change types, risk, affected modules, regression scope and reasons, coverage gaps |
| `testCases` | Per feature: added, changed, removed, duplicates, review status |
| `automation` | Automation coverage, validation status, quarantine list |
| `execution` | Scope and reason, environment checks, phases with status, metrics |
| `failureAnalysis` | Per failure: case, step, expected and actual, stack, classification, evidence paths, attempts, AI hypothesis kept separate. Also lists open defects |
| `reports` | Paths to HTML, JSON, CSV, JUnit and Allure |
| `gate` | **outcome** (PASS / FAIL / BLOCKED / REQUIRES REVIEW), decision, **finalRecommendation**, failed gates, remediation |

Artifacts are kept for 14 days:

| Artifact | Contents |
|---|---|
| `spendwise-qa-report` | HTML dashboard, Allure, JSON, CSV, defects |
| `spendwise-qa-junit` | JUnit XML (also published as the "Spendwise AI QA tests" check run) |
| `spendwise-qa-evidence` | Screenshots, traces, run logs, backend and frontend logs |
| `spendwise-qa-result` | `qa-result.json`, `pr-summary.md`, `event.json` (input of the report workflow) |

The job summary shows the same text as the PR comment.

## Quality gates and pipeline outcome

The gates are in `config/quality-gates.json`. The CI-relevant blocking gates are:
- G1: smoke tests pass.
- G2: no failed critical tests.
- G3: no confirmed Critical or High defects.
- G11: automation is valid.
- G12: no critical regression failures.
- Environment healthy.

Review gates (for example G6 requirement coverage and G10 committed build) give **REQUIRES REVIEW**.

| Outcome | Meaning | Check |
|---|---|---|
| PASS | All gates pass | ✅ |
| REQUIRES REVIEW | Only review-level gates failed | ✅ with a warning; set `outcome.requiresReviewIsFailure: true` to fail it |
| FAIL | A blocking gate failed because of test or product results | ❌ |
| BLOCKED | Nothing could be judged: environment down, invalid automation, or no execution | ❌ |

The pipeline never merges, approves or deploys. To make the check required, use **Settings → Branches → Branch protection → Require status checks → "Autonomous QA"**. A repository admin has to set this; this repository's files do not configure it.

## Setup

1. Commit `.github/workflows/` and `spendwise-qa-agent/` to the default branch. The report workflow only runs from the default branch.
2. Optional: add the repository secret `ANTHROPIC_API_KEY` (**Settings → Secrets and variables → Actions**) to get AI root-cause hypotheses. Without it the agent uses rule-based analysis only, and nothing fails.
3. Leave **Settings → Actions → General → Workflow permissions** at "Read repository contents". Each workflow asks for its own permissions.
4. Optional: enable branch protection as described above.

No other secrets are needed:
- The database is an ephemeral service container with a throwaway password.
- The JWT secret is generated per run (`openssl rand`) and masked.

## Security

- **Least privilege.** The main workflow has `contents: read` only (the route job also gets `pull-requests: read`). Only the report workflow has `pull-requests: write` and `checks: write`, and it never runs PR code.
- **Untrusted PR code.**
  - The QA job runs PR code without write tokens. Checkout uses `persist-credentials: false`, and `pull_request_target` is not used.
  - The report workflow checks out the default branch only (sparse checkout of the renderer).
  - It treats the artifact as data: schema validation, escaping, no @-mentions, no links except GitHub run and PR URLs, and length limits.
- **Fork PRs.** GitHub withholds secrets, and the workflow also passes `ANTHROPIC_API_KEY` only when the PR head repo is this repository. Fork PRs get rule-based analysis.
- **No stale results.** The report workflow posts only if the PR's current head SHA equals the tested SHA, and the renderer re-checks it (`--expect-sha`).
- **Pinned actions.** Every action is pinned to a full commit SHA, with the tag in a comment. Update them deliberately (for example with Dependabot for GitHub Actions) and review each diff. `postgres:16-alpine` is pinned by tag; pin it by digest if your policy requires that.
- **Secrets in output.**
  - The agent redacts tokens, passwords and keys in logs and reports (`redact()` in `agent/lib/util.mjs`).
  - The workflow additionally strips the per-run JWT secret from uploaded files.
  - The AI layer sends only redacted failure text and synthetic test data.
- **Environments.** CI uses `config/environments/ci.json` (`isProduction: false`). The agent refuses any environment marked as production.
- **Timeouts and retries.**
  - Job timeout is 60 minutes and the agent step 40 minutes.
  - Playwright `globalTimeout` is 30 minutes.
  - Retries are capped by `execution.maxRetries`, and health-check retries are bounded, so there are no infinite loops.
  - Every attempt is kept in the report.
- **Caching.** The cache holds pip, npm and Playwright browsers, keyed on lockfiles. Nothing built from PR code is cached for reuse by other branches.
- **Logs and reports.** Reports and uploads run with `if: always()`, also on failure, cancellation of tests, or BLOCKED.

## Local commands

Run these from `spendwise-qa-agent/`. The app must be running locally.

```bash
npm run detect-changes                       # impact report of the working tree vs main
npm run detect-changes -- --base origin/main --head HEAD --event pull_request
npm run validate-automation                  # pre-run validation only
npm run ci                                   # the whole pipeline, as CI runs it (event "local")
npm run ci -- --mode smoke                   # quick
npm run ci -- --event pull_request --base origin/main --sha HEAD --pr 12
npm run ci -- --changed-files backend/app/services/tag_service.py
npm run ci -- --input my-ci-input.json       # JSON with repoPath, commitSha, baseSha, targetBranch, prId, branch, changedFiles, environment, mode, outputDir
npm run pr-summary                           # print the PR comment for reports/ci/qa-result.json
npm run test:ci                              # CI unit tests (no app needed)
npm run validate:scenarios                   # the 10 end-to-end scenarios (about 15-20 minutes)
npm run hooks:install                        # optional pre-push smoke run (QA_PRE_PUSH=off or --no-verify to skip)
```

Useful environment variables:

| Variable | Effect |
|---|---|
| `QA_AI=off` | Disable AI analysis |
| `QA_VALIDATION_CANARY=1` | Include the canaries that are designed to fail |
| `QA_HEALTH_URL`, `QA_BASE_URL`, `QA_API_URL` | Override the environment URLs |
| `QA_APP_LOG` | Backend log file excerpted into failure reports |

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| Outcome **BLOCKED**, "Environment unhealthy" | The backend or frontend did not start. Check `evidence/logs/backend.log` and `frontend.log` in the evidence artifact. Common causes: a failed migration, or a missing required setting in the workflow `env`. |
| BLOCKED, "Automation validation failed" | A type error in hand-written automation, or discovery failed. The failing step is in `reports/json/automation-validation-latest.json`. Run `npm run validate-automation` locally. |
| Cases "Not Run – quarantined" | A generated test failed validation. The reasons are listed under `automation.validation.quarantine` in `qa-result.json`. |
| **REQUIRES REVIEW** locally but PASS expected | G10 fails when the working tree has uncommitted application changes, and G6 needs requirement coverage of at least 90% (a smoke-only run is below that). In CI the checkout is clean. |
| Full regression on a small change | `execution.scopeReason` says why (for example "feature without requirement spec"). Add a requirement spec for the module, or adjust `broadenToFullRegressionWhen`. |
| No PR comment | The comment is posted only for `pull_request` runs whose SHA is still the PR head (a newer push gets its own). The report workflow must exist on the default branch. Check the "Spendwise AI QA Report" run log. |
| Push didn't run | The branch has an open PR (see the `route` job notice), or the PR is a draft. |
| AI status `disabled` / `unavailable` | There is no `ANTHROPIC_API_KEY` (normal for fork PRs), or the API was unreachable. The rule-based analysis is complete without it. |
| Browser missing | `npx playwright install --with-deps chromium` (CI installs firefox and webkit for full runs). |
| Wrong comparison range | `revisionNotes` in the impact report shows how base and head were chosen. CI needs `fetch-depth: 0`, which is already set. |
