// Phase 1: build the application knowledge base from the actual repository (not assumptions).
import fs from "node:fs";
import path from "node:path";
import { REPO_ROOT, git, log, p, readJson, rel, writeJson } from "./util.mjs";

// Module -> where its code lives. Patterns are matched against repo-relative paths.
// Everything else (endpoints, pages, existing tests) is discovered from the files below.
export const MODULES = [
  { id: "AUTH", name: "Accounts and security", paths: [/^backend\/app\/(api\/routes\/auth|core\/security|core\/dependencies|models\/user|schemas\/(auth|user))/, /^frontend\/src\/(pages\/(Login|Register)Page|contexts\/AuthContext|routes\/|api\/auth)/], routeFiles: ["auth"], tests: ["test_auth"] },
  { id: "CAT", name: "Categories", paths: [/categor/i], routeFiles: ["categories"], tests: ["test_categories"] },
  { id: "TXN", name: "Transactions", paths: [/^backend\/app\/(api\/routes\/transactions|models\/transaction|schemas\/transaction)/, /^frontend\/src\/(pages\/TransactionsPage|components\/transactions\/|api\/transactions)/], routeFiles: ["transactions"], tests: ["test_transactions"] },
  { id: "TAG", name: "Tags & Trips", paths: [/tag/i, /alembic\/versions\/0006_/], routeFiles: ["tags"], tests: ["test_tags"] },
  { id: "BUD", name: "Budgets", paths: [/budget/i], routeFiles: ["budgets"], tests: ["test_budgets", "test_budget_suggestions", "test_budget_alerts"] },
  { id: "GOAL", name: "Savings goals", paths: [/goal/i], routeFiles: ["goals"], tests: ["test_goals"] },
  { id: "DASH", name: "Dashboard", paths: [/dashboard/i], routeFiles: ["dashboard"], tests: ["test_dashboard"] },
  { id: "REP", name: "Reports and monthly review", paths: [/report|monthly_review/i], routeFiles: ["reports"], tests: ["test_monthly_review"] },
  { id: "FC", name: "Forecast and insights", paths: [/forecast|insights/i], routeFiles: ["forecast"], tests: ["test_forecast"] },
  { id: "IMP", name: "Import (statements, SMS, receipts)", paths: [/import|sms_parser|receipt|attachments/i], routeFiles: ["imports"], tests: ["test_statement_import", "test_sms_parser", "test_receipt_reader", "test_assistant_attachments"] },
  { id: "ML", name: "Smart entry (category model, quick add)", paths: [/services\/ml\/(category_model|naive_bayes|entry_parser|text|seed_examples)|parse_entry|categorize|QuickAddBar/], routeFiles: [], tests: ["test_ml", "test_parse_entry"] },
  { id: "AST", name: "Assistant", paths: [/assistant|services\/ai\/(agent|actions|chat|edit_actions|guide_answer)|advice|schemas\/ai\.py|components\/ai\//i], routeFiles: ["ai"], tests: ["test_ai", "test_agent", "test_advice", "test_assistant_actions", "test_assistant_fix_undo", "test_ai_providers"] },
  { id: "NOTIF", name: "Notifications and alerts", paths: [/alert|notify|email|recurring|reminder|scheduler|jobs\//i], routeFiles: [], tests: ["test_budget_alerts", "test_reminders_and_spending_alerts", "test_alert_explainer"] },
  { id: "GUIDE", name: "User guide", paths: [/guide|user_guide/i], routeFiles: ["guide"], tests: ["test_guide"] },
  { id: "UI", name: "App shell and shared UI (routing, layout, common components, types)", paths: [/^frontend\/src\/(App|main)\.tsx$|^frontend\/src\/(components\/(layout|common)|types|contexts|routes)\//], routeFiles: [], tests: [] },
  { id: "PLAT", name: "Platform (app setup, DB, config, concurrency)", paths: [/^backend\/app\/(main|models\/__init__|core\/(config|concurrency)|db\/)|^backend\/alembic|^backend\/requirements|^frontend\/(package|vite)/], routeFiles: [], tests: ["test_overload"] },
];

/** Endpoints declared in a FastAPI route file: [{method, path}] with the router prefix applied. */
export function routesIn(source) {
  const prefix = (source.match(/APIRouter\(\s*prefix="([^"]*)"/) || [])[1] || "";
  const out = [];
  const re = /@router\.(get|post|put|patch|delete)\(\s*"([^"]*)"/g;
  let m;
  while ((m = re.exec(source))) out.push({ method: m[1].toUpperCase(), path: `/api${prefix}${m[2]}` });
  return out;
}

export function moduleFor(file) {
  const hits = MODULES.filter((m) => m.paths.some((re) => re.test(file)));
  return hits.length ? hits : [];
}

function frontendRoutes() {
  const app = fs.readFileSync(path.join(REPO_ROOT, "frontend/src/App.tsx"), "utf8");
  return [...app.matchAll(/<Route path="([^"]+)" element=\{<(\w+)/g)].map((m) => ({ path: m[1], page: m[2] }));
}

function detectStack() {
  const fe = readJson(path.join(REPO_ROOT, "frontend/package.json"));
  const reqs = fs.readFileSync(path.join(REPO_ROOT, "backend/requirements.txt"), "utf8");
  const has = (name) => new RegExp(`^${name}\\b`, "mi").test(reqs);
  return {
    frontend: { framework: `React ${fe.dependencies.react}`, build: `Vite ${fe.devDependencies.vite}`, language: `TypeScript ${fe.devDependencies.typescript}`, styling: "Tailwind CSS", router: "react-router", forms: "react-hook-form + zod", http: "axios" },
    backend: { framework: has("fastapi") ? "FastAPI (Python)" : "unknown", orm: has("sqlalchemy") ? "SQLAlchemy 2" : "unknown", migrations: has("alembic") ? "Alembic" : "none", validation: "Pydantic v2" },
    api: "REST/JSON under /api (OpenAPI at /docs); money values travel as decimal strings",
    database: "PostgreSQL (NUMERIC(12,2) money, UUID keys)",
    authentication: "Email + password (Argon2id hashes) -> JWT bearer token (60 min); frontend stores it in localStorage 'spendwise_token'",
    existingAutomation: "Backend: pytest + FastAPI TestClient against a real PostgreSQL test database (backend/tests). Frontend: none. End-to-end: none before this agent.",
    ciCd: fs.existsSync(path.join(REPO_ROOT, ".github/workflows")) ? "GitHub Actions" : "None found in repository",
    environments: "Local only (README setup); no staging/production config in the repository",
    reporting: "None before this agent (pytest console output only)",
  };
}

export function discover() {
  log.step("Discovering the Spendwise application from the repository");
  const routeDir = path.join(REPO_ROOT, "backend/app/api/routes");
  const routes = Object.fromEntries(
    fs.readdirSync(routeDir).filter((f) => f.endsWith(".py") && f !== "__init__.py")
      .map((f) => [path.basename(f, ".py"), routesIn(fs.readFileSync(path.join(routeDir, f), "utf8"))]),
  );
  const pages = frontendRoutes();
  const backendTests = fs.readdirSync(path.join(REPO_ROOT, "backend/tests")).filter((f) => /^test_.*\.py$/.test(f));
  const trackedFiles = git(["ls-files"]).split("\n").concat(git(["ls-files", "--others", "--exclude-standard"]).split("\n")).filter(Boolean);

  const modules = MODULES.map((m) => {
    const files = trackedFiles.filter((f) => !f.startsWith("spendwise-qa-agent/") && m.paths.some((re) => re.test(f)));
    const testCount = (name) => {
      const f = path.join(REPO_ROOT, "backend/tests", `${name}.py`);
      return fs.existsSync(f) ? (fs.readFileSync(f, "utf8").match(/^def test_/gm) || []).length : 0;
    };
    return {
      id: m.id,
      name: m.name,
      apis: m.routeFiles.flatMap((r) => routes[r] || []),
      pages: pages.filter((pg) => files.some((f) => f.includes(`/${pg.page}.tsx`))),
      sourceFiles: files,
      existingTests: m.tests.filter((t) => backendTests.includes(`${t}.py`)).map((t) => ({ file: `backend/tests/${t}.py`, cases: testCount(t) })),
    };
  });

  const kb = {
    application: "Spendwise",
    generatedAt: new Date().toISOString(),
    commit: git(["rev-parse", "--short", "HEAD"], { allowFail: true }),
    branch: git(["rev-parse", "--abbrev-ref", "HEAD"], { allowFail: true }),
    stack: detectStack(),
    requirementSources: [
      "README.md (Features, API overview, Design decisions)",
      "backend/app/content/user_guide.json (user-facing behaviour and FAQs)",
      "Pydantic schemas and route validation in backend/app (business rules)",
      "No user stories, acceptance criteria or test plans exist in the repository; docs/ holds diagrams and a stress-test report only.",
    ],
    totals: {
      modules: modules.length,
      apiEndpoints: Object.values(routes).flat().length + 1, // + /api/health in main.py
      pages: pages.length,
      backendTestFiles: backendTests.length,
    },
    frontendRoutes: pages,
    modules,
  };
  writeJson(p("knowledge-base", "application-modules.json"), kb);
  log.ok(`Knowledge base: ${modules.length} modules, ${kb.totals.apiEndpoints} API endpoints, ${pages.length} pages -> ${rel(p("knowledge-base", "application-modules.json"))}`);
  return kb;
}
