# Spendwise AI QA Automation Agent

A QA agent for Spendwise. It runs the whole testing cycle:

1. Learns the application from the repository.
2. Detects what changed and analyses the impact.
3. Generates test cases.
4. Runs Playwright automation (API, UI, cross-browser, accessibility, performance smoke).
5. Classifies failures and writes defect reports.
6. Produces HTML/JSON/CSV/JUnit/Allure reports and a release-readiness recommendation.

The pilot feature is **TAG – Tags & Trips**.

## Quick start

```bash
cd spendwise-qa-agent
npm install
npx playwright install chromium firefox webkit
# start the Spendwise backend (:8000) and frontend (:5173) first – see docs/setup.md
npm run analyze-feature
npm run generate-tests -- --feature TAG
npm run run-all -- --feature TAG
open reports/html/index.html
```

## Commands

| npm script | Purpose |
|---|---|
| `npm run analyze-feature` | Feature Impact Analysis of the current branch vs `main` |
| `npm run generate-tests` | Test cases (JSON + CSV) from `knowledge-base/requirements/<ID>.json` |
| `npm run generate-automation` | Map test cases to scripts; stub the missing ones |
| `npm run run-smoke` | Smoke tests |
| `npm run run-feature-tests` | All tests of a feature |
| `npm run run-regression` | Regression tests |
| `npm run run-all` | Everything, including Firefox and WebKit |
| `npm run analyze-failures` | Classify failures and write defect reports (latest run) |
| `npm run generate-report` | Rebuild reports (latest run) |
| `npm run release-readiness` | Quality gates → READY / NOT READY / REQUIRES MANUAL REVIEW |
| `npm run qa -- discover` | Rebuild the application knowledge base |
| `npm run typecheck` | Type-check the automation |
| `npm run ci` | Full CI pipeline locally (change detection → generation → validation → phased run → gates) |
| `npm run detect-changes` | Change type, risk and impact report |
| `npm run validate-automation` | Pre-run validation (types, safety scan, discovery, browsers) |
| `npm run test:ci` / `npm run validate:scenarios` | CI unit tests / the 10 end-to-end CI scenarios |

## Documentation

- [docs/setup.md](docs/setup.md): install, environments, safety rules, CI.
- [docs/execution-guide.md](docs/execution-guide.md): commands, statuses, reports, adding a feature.
- [docs/architecture.md](docs/architecture.md): components, data flow, design decisions.
- [docs/cicd.md](docs/cicd.md): GitHub Actions integration, security, quality gates, troubleshooting.

## Rules the agent follows

- Results come only from real executions. Blocked and not-run tests are reported as such, never as passed.
- Approved test environments only. Production is refused, and the tests use their own throwaway users.
- Secrets are redacted from logs and reports.
- No commits, deployments, release approvals or external tickets.
- Assumptions are marked in the feature spec and listed as clarification questions in the impact report.
