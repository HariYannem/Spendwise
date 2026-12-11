# Execution guide

All commands run from `spendwise-qa-agent/`. Use `npm run <command> -- --option value` or `node agent/cli.mjs <command> --option value`.

## The workflow for a feature

```bash
npm run qa -- discover                        # 1. knowledge base of the app (modules, APIs, pages, existing tests)
npm run analyze-feature                       # 2. what changed vs main, impact, priority, regression scope
npm run generate-tests -- --feature TAG       # 3. test cases (JSON + CSV) from the feature spec
npm run generate-automation -- --feature TAG  # 4. map cases to scripts, stub missing ones
npm run run-feature-tests -- --feature TAG    # 5-10. execute, analyse, defects, reports, release readiness
```

## Commands

| Command | What it does |
|---|---|
| `discover` | Writes `knowledge-base/application-modules.json` from the repository |
| `analyze-feature` | Feature Impact Analysis → `reports/json/impact-analysis-latest.md/.json`. Options: `--base <git ref>`, `--feature <ID>` |
| `generate-tests` | Test cases → `test-cases/{api,functional,integration,regression}/<ID>-*.json/.csv`, and the generated validation data |
| `generate-automation` | Coverage map → `knowledge-base/<ID>-automation-map.json`; `test.fixme` stubs for uncovered cases |
| `run-smoke` | `@smoke` tests, API + Chromium |
| `run-feature-tests` | Every test of the feature, API + Chromium |
| `run-regression` | `@regression` tests |
| `run-all` | Everything, plus the `@crossbrowser` tests in Firefox and WebKit |
| `run --mode <m>` | Any mode in `config/execution-config.json`: `smoke`, `functional`, `api`, `integration`, `e2e`, `regression`, `feature`, `cross-browser`, `all` |
| `analyze-failures` | Re-classify the latest run's failures and refresh the defect reports |
| `generate-report` | Rebuild the reports for the latest run |
| `release-readiness` | Re-evaluate the quality gates for the latest run |

Common options: `--feature none` (all features), `--env ci`, `--project chromium,webkit`, `--no-fail` (exit code 0 even when tests fail).

Exit code: 1 when any test case failed or was blocked, otherwise 0. In CI use `npm run ci` (the adapter), whose exit code follows the gate outcome policy; see [cicd.md](cicd.md).

## What a run does

1. Refuses production environments, then checks the API, database and web app. If anything is down, **no test runs**: every in-scope case is reported as **Blocked** and the environment problem is reported separately.
2. Runs Playwright with the mode's tag filter and browser projects. Retries come from `execution-config.json`. A test that passes only on retry is reported as **flaky**.
3. Copies screenshots, traces and logs of failures into `evidence/`.
4. Maps every execution to its test case by the `[TC-…]` id in the test title.
5. Classifies each failure: Application Defect, Automation Script Issue, Environment Issue, Test Data Issue, Requirement Ambiguity, Intermittent Failure or Unknown. Each comes with a confidence and the reason.
6. Writes a defect report for each Application Defect in `defects/defect-reports/`, deduplicated across runs in `defects/defects-index.json`. Nothing is filed in an external tracker.
7. Evaluates the gates in `config/quality-gates.json`: READY, NOT READY or REQUIRES MANUAL REVIEW. This is a recommendation only.
8. Writes the reports.

## Statuses

| Status | Meaning |
|---|---|
| Passed | Every execution of the case passed. For cross-browser cases, it passed in Chromium, Firefox and WebKit. |
| Failed | At least one execution failed after retries. |
| Blocked | Not executed because the environment was down or the run was interrupted. |
| Not Run | In scope but not executed: skipped, a pending stub, or missing browser projects. |

Pass rate = passed ÷ (passed + failed). Blocked and Not Run cases are never counted as passed.

## Reports

| Output | Path |
|---|---|
| HTML (main report) | `reports/html/index.html` (latest) and `reports/html/report-<run>.html` |
| Playwright report with traces | `reports/html/playwright-<run>/index.html` |
| JSON | `reports/json/execution-report-<run>.json`, `run-<run>.json`, `failure-analysis-<run>.json`, `release-readiness-latest.json/.md` |
| CSV | `reports/csv/test-results-<run>.csv` (test cases with actual results), `failures-<run>.csv` |
| JUnit | `reports/junit/results-<run>.xml` |
| Allure | `reports/allure/allure-report/index.html` (needs Java), raw data in `allure-results/` |
| Trend data | `reports/history/runs.json` |
| Traceability | `knowledge-base/feature-mapping.json` (Feature → Requirement → Test case → Script → Result → Defect) |

## Adding a new feature

1. Write `knowledge-base/requirements/<ID>.json` in the same shape as `TAG.json`: requirements with their sources, field rules, scenarios and regression checks. Mark anything not documented in the repository with `"assumption": true`.
2. Add the module to `agent/lib/discover.mjs` if it is new, and the feature to `config/execution-config.json` → `features`.
3. Run `generate-tests` and then `generate-automation`. The stubs show what is still to automate.
4. Write the tests under `automation/tests/` with `test(...tc("<KEY>", { feature: "<ID>" }), …)`. Use page objects from `automation/pages/`.

## Running Playwright directly

`npx playwright test --project api --grep @smoke` works as well. Results land in the same report files under the run id `adhoc`, but the agent's analysis isn't applied.
