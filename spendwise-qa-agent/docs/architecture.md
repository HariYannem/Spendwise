# Architecture

```
spendwise-qa-agent/
├── agent/                      the agent (Node, no build step)
│   ├── cli.mjs                 commands → phases
│   └── lib/
│       ├── discover.mjs        Phase 1  application knowledge base (routes, pages, tests from the repo)
│       ├── impact.mjs          Phase 2  git diff → modules → Feature Impact Analysis
│       ├── generate-tests.mjs  Phase 3  feature spec → test cases (+ derived boundary/equivalence cases)
│       ├── generate-automation.mjs Phase 4  test case ↔ script mapping, stubs for gaps
│       ├── run.mjs             Phase 5  health check → Playwright → normalised results + evidence
│       ├── analyze.mjs         Phases 6-8  case status, failure classification, defect reports
│       ├── gates.mjs           Phase 10  metrics and quality gates → release readiness
│       ├── report.mjs          Phase 9  HTML/JSON/CSV/Allure reports, traceability mapping
│       ├── env.mjs, util.mjs   config, safety checks, redaction, CSV, git
├── automation/                 Playwright + TypeScript
│   ├── fixtures/               api (fresh user), makeUser, authedPage
│   ├── helpers/                env, api-client, data-factory, db cleanup, tc() traceability, global setup/teardown
│   ├── pages/                  page objects: Login, Tags, Transactions, Assistant
│   ├── test-data/              generated validation cases
│   └── tests/{api,e2e,regression}/
├── config/                     environments, execution modes, quality gates
├── knowledge-base/             application model, feature specs (requirements), traceability
├── test-cases/                 generated cases (JSON + CSV) by type
├── reports/  evidence/  defects/   outputs (git-ignored except the folder skeleton)
├── agent/cicd/                CI adapter + PR comment renderer (see cicd.md)
├── ci-tests/                  CI unit tests and scenario validation
├── pipelines/README.md        pointer to .github/workflows/
└── playwright.config.ts
```

## Data flow

```
repository ─discover→ application-modules.json
git diff ───analyze-feature→ impact-analysis (priority, regression scope, required test types)
requirements/<ID>.json ─generate-tests→ test-cases/*.json|csv + test-data/<ID>-validation-cases.json
test cases + automation/tests ─generate-automation→ <ID>-automation-map.json (+ stubs)
health check ─run→ Playwright (JSON, JUnit, HTML, Allure) → run-<id>.json (normalised, redacted)
run-<id>.json ─analyze→ case results, failure classes, defects (dedup index)
            ─gates→ release readiness
            ─report→ HTML/JSON/CSV, feature-mapping.json, history
```

## Design decisions

- **Traceability by construction.** Tests are declared with `tc("<KEY>")`. That function takes the title, tags, requirement links, priority and severity from the generated test case, and fails if the case doesn't exist. Results map back through the `[TC-…]` id in the title. One test can also evidence another case through `covers` (used for the cross-browser case).
- **Specs are data.** Requirements, scenarios and field rules for a feature live in one JSON file with the source of each requirement. Boundary-value and equivalence cases are derived from the field rules, so a changed limit changes the tests.
- **Independent, parallel-safe tests.** Each test registers its own user through the public API. There is no shared state and no reliance on existing data. Cleanup removes only users matching the QA prefix and domain.
- **API tests for rules, UI tests for flows.** Validation, security and calculations are checked at the API, which is fast and precise. The browser tests cover the user journeys, accessibility (axe-core, WCAG 2.1 A/AA) and three engines.
- **Honest results.** Statuses come only from Playwright's JSON report. An unhealthy environment means Blocked, not failed or passed. Flaky tests are flagged. Pass rate never includes Blocked or Not Run.
- **The existing framework is kept.** The backend's pytest suite (395 tests) stays the unit/integration layer. This agent adds black-box API, end-to-end, cross-browser and accessibility testing against a running environment. Nothing in pytest was replaced.
- **No side effects outside the test environment.** Production is refused. Nothing is committed, deployed or filed externally. Release readiness is a recommendation.

## Extending

- New feature: see "Adding a new feature" in `execution-guide.md`.
- New gate: add it to `config/quality-gates.json` and, if it needs a new metric, to `computeMetrics` in `gates.mjs`.
- New classification rule: `classify()` in `analyze.mjs`. Rules are ordered, specific first.
- New environment: add `config/environments/<name>.json`; never set `isProduction: false` on a production system.
