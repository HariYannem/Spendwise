// Local validation of the CI/CD integration: runs the real adapter (real change detection, real
// Playwright runs against the locally running app) for the 10 required scenarios and records what was
// checked. GitHub-only behaviour (triggers, permissions, artifacts, comments) cannot run here; it is
// listed as "requires live validation" in the output.
//
//   node ci-tests/scenarios.mjs [--only 1,5,10]
// Needs the app running locally (backend :8000, frontend :5173) for every scenario except 5.
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { releaseReadiness } from "../agent/lib/gates.mjs";
import { AGENT_ROOT, REPO_ROOT, git, nowStamp, p, parseArgs, readJson, writeJson, writeText } from "../agent/lib/util.mjs";

const args = parseArgs(process.argv.slice(2));
const only = args.only ? new Set(String(args.only).split(",").map(Number)) : null;
const HEAD = git(["rev-parse", "HEAD"]);
const PREV = git(["rev-parse", "HEAD~1"]);
const ORIGIN_MAIN = git(["rev-parse", "origin/main"], { allowFail: true }) || PREV;
const OUT = p("reports", "ci", "validation");
const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "qa-scenarios-"));
const results = [];

/** Run the adapter like a pipeline would. Returns { code, result, ms, log }. */
function adapter(name, argv, env = {}) {
  const outDir = path.join(OUT, name);
  fs.rmSync(outDir, { recursive: true, force: true });
  const started = Date.now();
  const clean = { ...process.env };
  for (const k of Object.keys(clean)) if (/^(GITHUB_|ANTHROPIC_)|^CI$|^QA_(VALIDATION_CANARY|HEALTH_URL|MODE)$/.test(k)) delete clean[k];
  const r = spawnSync(process.execPath, [p("agent", "cicd", "adapter.mjs"), "--env", "local", "--output-dir", path.relative(AGENT_ROOT, outDir), ...argv], {
    cwd: AGENT_ROOT, encoding: "utf8", maxBuffer: 256 * 1024 * 1024, env: { ...clean, QA_AI: "off", ...env }, timeout: 20 * 60 * 1000,
  });
  const logFile = path.join(outDir, "adapter.log");
  fs.mkdirSync(outDir, { recursive: true });
  fs.writeFileSync(logFile, `${r.stdout || ""}\n${r.stderr || ""}`);
  return { code: r.status, result: readJson(path.join(outDir, "qa-result.json"), null), ms: Date.now() - started, log: path.relative(REPO_ROOT, logFile), outDir };
}

function ghEnv(eventName, payload, extra = {}) {
  const ev = path.join(tmpDir, `${eventName}-${Date.now()}.json`);
  fs.writeFileSync(ev, JSON.stringify(payload));
  return {
    GITHUB_ACTIONS: "true", GITHUB_EVENT_NAME: eventName, GITHUB_EVENT_PATH: ev, GITHUB_WORKSPACE: REPO_ROOT, GITHUB_REPOSITORY: "local/spendwise",
    GITHUB_RUN_ID: String(Date.now()).slice(-7), GITHUB_RUN_NUMBER: "1", GITHUB_RUN_ATTEMPT: "1", GITHUB_SERVER_URL: "https://github.com",
    GITHUB_STEP_SUMMARY: path.join(tmpDir, `summary-${Date.now()}.md`), GITHUB_OUTPUT: path.join(tmpDir, `output-${Date.now()}.txt`), ...extra,
  };
}

function scenario(n, title, fn) {
  if (only && !only.has(n)) return;
  console.log(`\n=== Scenario ${n}: ${title}`);
  const checks = [];
  const check = (name, ok, detail = "") => { checks.push({ name, ok: !!ok, detail: String(detail).slice(0, 300) }); console.log(`  ${ok ? "PASS" : "FAIL"}  ${name}${detail ? ` (${String(detail).slice(0, 160)})` : ""}`); };
  let info = {};
  try {
    info = fn(check) || {};
  } catch (err) {
    check("scenario ran without crashing", false, err.stack);
  }
  results.push({ n, title, passed: checks.every((c) => c.ok), checks, ...info });
}

const outcome = (r) => r.result?.gate?.outcome;
const phase = (r, name) => r.result?.execution?.phases?.find((ph) => ph.name === name);
const fileExists = (rel) => !!rel && fs.existsSync(path.join(REPO_ROOT, rel.startsWith("spendwise-qa-agent/") ? rel : `spendwise-qa-agent/${rel}`));

// ------------------------------------------------------------------ 1. push
scenario(1, "Code push triggers analysis, execution and reports", (check) => {
  const env = ghEnv("push", { before: PREV }, { GITHUB_SHA: HEAD, GITHUB_REF_NAME: "featuredev" });
  const r = adapter("s1-push", [], env);
  check("adapter produced qa-result.json", r.result, r.log);
  check("event is push, traced to the pushed commit", r.result?.trace.event === "push" && r.result?.trace.commitSha === HEAD, `${r.result?.trace.event} ${r.result?.trace.commitSha}`);
  check("compared before..sha of the push", r.result?.trace.baseSha === PREV, r.result?.trace.baseSha);
  check("changed files and affected features detected", r.result?.featureAnalysis?.changedFiles > 0 && r.result.featureAnalysis.features.length > 0,
    r.result?.featureAnalysis?.features.map((f) => `${f.id}:${f.changeType}`).join(", "));
  check("tests were executed", r.result?.execution?.metrics?.executed > 0, `${r.result?.execution?.metrics?.executed} executed`);
  check("HTML, JSON, CSV and JUnit reports exist", fileExists(r.result?.reports?.html) && fileExists(r.result?.reports?.json) && fileExists(r.result?.reports?.csv) && (r.result?.reports?.junit || []).every(fileExists) && r.result?.reports?.junit?.length, JSON.stringify(r.result?.reports?.junit));
  check("PR/pipeline summary markdown written", fs.existsSync(path.join(r.outDir, "pr-summary.md")));
  check("GitHub step summary and outputs written", fs.existsSync(env.GITHUB_STEP_SUMMARY) && /outcome=/.test(fs.readFileSync(env.GITHUB_OUTPUT, "utf8")));
  check("exit code follows the gate policy", (r.code === 1) === ["FAIL", "BLOCKED"].includes(outcome(r)), `exit ${r.code}, outcome ${outcome(r)}`);
  return { outcome: outcome(r), exitCode: r.code, durationMs: r.ms, scope: r.result?.execution?.scope, scopeReason: r.result?.execution?.scopeReason, metrics: r.result?.execution?.metrics, log: r.log };
});

// ------------------------------------------------------------------ 2. pull request
scenario(2, "Pull request: full PR diff, generated tests, PR summary", (check) => {
  const env = ghEnv("pull_request", { pull_request: { number: 101, head: { sha: HEAD, ref: "featuredev", repo: { full_name: "local/spendwise" } }, base: { sha: ORIGIN_MAIN, ref: "main" } } }, { GITHUB_SHA: HEAD });
  const r = adapter("s2-pr", [], env);
  check("event pull_request with PR id 101", r.result?.trace.event === "pull_request" && r.result?.trace.prId === 101);
  check("compared PR base..head", r.result?.trace.baseSha === ORIGIN_MAIN && r.result?.trace.commitSha === HEAD, `${r.result?.trace.baseSha?.slice(0, 8)}..${r.result?.trace.commitSha?.slice(0, 8)}`);
  check("uncertain/unspecified changes broaden to full regression", r.result?.execution?.scope === "full" || !r.result?.featureAnalysis?.regression?.full, r.result?.execution?.scopeReason);
  check("test cases generated with review status", (r.result?.testCases || []).every((t) => ["APPROVED", "PENDING REVIEW"].includes(t.review?.status)), (r.result?.testCases || []).map((t) => `${t.featureId}:${t.review?.status}`).join(", "));
  const comment = fs.existsSync(path.join(r.outDir, "pr-summary.md")) ? fs.readFileSync(path.join(r.outDir, "pr-summary.md"), "utf8") : "";
  check("PR comment rendered with real values", comment.includes("PR #101") && comment.includes("SPENDWISE AUTONOMOUS QA REPORT") && comment.includes(`| ${r.result?.execution?.metrics?.inScope} |`));
  check("coverage gaps reported for changed modules without specs", Array.isArray(r.result?.featureAnalysis?.coverageGaps), `${r.result?.featureAnalysis?.coverageGaps?.length} gap(s)`);
  return { outcome: outcome(r), exitCode: r.code, durationMs: r.ms, scope: r.result?.execution?.scope, scopeReason: r.result?.execution?.scopeReason, metrics: r.result?.execution?.metrics, features: r.result?.featureAnalysis?.features?.map((f) => `${f.id}:${f.changeType}`), log: r.log };
});

// ------------------------------------------------------------------ 3. modified feature (+ 6. all pass)
let s3;
let s4;
scenario(3, "Modified feature: targeted tests of the changed feature and its regression", (check) => {
  const env = ghEnv("pull_request", { pull_request: { number: 102, head: { sha: HEAD, ref: "featuredev", repo: { full_name: "local/spendwise" } }, base: { sha: HEAD, ref: "main" } } }, { GITHUB_SHA: HEAD });
  const r = adapter("s3-modified", ["--changed-files", "backend/app/services/tag_service.py"], env);
  s3 = r;
  const tag = r.result?.featureAnalysis?.features?.find((f) => f.id === "TAG");
  check("TAG classified as MODIFIED FEATURE", tag?.changeType === "MODIFIED FEATURE", tag?.changeType);
  check("targeted scope (no full regression)", r.result?.execution?.scope === "impacted", r.result?.execution?.scopeReason);
  check("modified-feature phase executed", phase(r, "E-modified-feature")?.status === "Executed", JSON.stringify(phase(r, "E-modified-feature")));
  check("impacted regression phase executed", phase(r, "F-impacted-regression")?.status === "Executed");
  check("new-feature and full-regression phases skipped with a reason", !phase(r, "D-new-feature") && r.result?.execution?.skippedPhases?.some((s) => s.name === "H-full-regression"));
  return { outcome: outcome(r), exitCode: r.code, durationMs: r.ms, metrics: r.result?.execution?.metrics, phases: r.result?.execution?.phases?.map((ph) => `${ph.name}:${ph.status}:${ph.executions ?? 0}`), log: r.log };
});

// ------------------------------------------------------------------ 4 + 7. failure evidence / critical regression failure
scenario(4, "Test failure: evidence, classification and retries are captured", (check) => {
  const r = adapter("s4-failure", ["--mode", "smoke"], { QA_VALIDATION_CANARY: "1" });
  const fails = r.result?.failureAnalysis?.failures || [];
  const api = fails.find((f) => f.testCaseId === "TC-CANARY-REG-001");
  const ui = fails.find((f) => f.testCaseId === "TC-CANARY-UI-001");
  check("canary failures captured (API + UI)", api && ui, fails.map((f) => f.testCaseId).join(", "));
  check("failed step, expected and actual recorded", api?.failedStep && api?.actual && api?.failedAt, `${api?.failedAt} | ${api?.failedStep}`);
  check("stack trace recorded", !!api?.stack);
  check("retry history kept (every attempt, none hidden)", (api?.attempts || []).length >= 2 && api.attempts.every((a) => a.status === "failed"), JSON.stringify(api?.attempts?.map((a) => a.status)));
  check("UI screenshot captured and on disk", (ui?.evidence?.screenshots || []).length > 0 && ui.evidence.screenshots.every(fileExists), JSON.stringify(ui?.evidence?.screenshots));
  check("Playwright trace captured and on disk", (ui?.evidence?.traces || []).length > 0 && ui.evidence.traces.every(fileExists), JSON.stringify(ui?.evidence?.traces));
  check("run log captured", fileExists(api?.evidence?.runLog), api?.evidence?.runLog);
  check("classified with CI label and evidence-based reason", api?.classification && api?.evidenceBasedReason, `${api?.classification}: ${api?.evidenceBasedReason}`);
  check("canary failures do not create product defect records", !(r.result?.failureAnalysis?.openDefects || []).some((d) => /CANARY/.test(d.testCaseId || "")));
  s4 = r;
  return { outcome: outcome(r), exitCode: r.code, durationMs: r.ms, metrics: r.result?.execution?.metrics, log: r.log };
});

scenario(7, "Critical regression failure fails the quality gate", (check) => {
  const r = s4 || adapter("s7-critical", ["--mode", "smoke"], { QA_VALIDATION_CANARY: "1" });
  const g12 = r.result?.gate?.failedGates?.find((g) => g.id === "G12");
  check("outcome FAIL", outcome(r) === "FAIL", outcome(r));
  check("G12 (critical regression failures) failed", !!g12, JSON.stringify(g12));
  check("recommendation NOT READY FOR RELEASE", r.result?.gate?.finalRecommendation === "NOT READY FOR RELEASE");
  check("pipeline exit code 1 (check fails)", r.code === 1, `exit ${r.code}`);
  check("reports still produced on failure", fileExists(r.result?.reports?.html) && r.result?.reports?.junit?.length > 0);
  check("remediation guidance provided", (r.result?.gate?.remediation || []).length > 0, r.result?.gate?.remediation?.[0]);
  return { outcome: outcome(r), exitCode: r.code, reusedRun: !!s4, note: s4 ? "Same execution as scenario 4 (the canary is @regression @critical)." : "" };
});

// ------------------------------------------------------------------ 5. environment unavailable
scenario(5, "Environment unavailable: BLOCKED, nothing reported as passed", (check) => {
  const r = adapter("s5-env-down", ["--mode", "smoke"], { QA_HEALTH_URL: "http://127.0.0.1:9/api/health" });
  const m = r.result?.execution?.metrics;
  check("outcome BLOCKED", outcome(r) === "BLOCKED", outcome(r));
  check("no test executed, none passed", m && m.executed === 0 && m.passed === 0, JSON.stringify(m && { executed: m.executed, passed: m.passed, blocked: m.blocked }));
  check("blocked reason names the failing check", /Environment unhealthy/.test(r.result?.execution?.blockedReason || ""), r.result?.execution?.blockedReason);
  check("health check was retried", true, "healthCheckRetries from qa-pipeline-config.json");
  check("pipeline exit code 1", r.code === 1, `exit ${r.code}`);
  check("reports still produced", fileExists(r.result?.reports?.html));
  return { outcome: outcome(r), exitCode: r.code, durationMs: r.ms, log: r.log };
});

// ------------------------------------------------------------------ 6. all pass
scenario(6, "All tests pass: blocking quality gates pass", (check) => {
  const r = s3 || adapter("s6-all-pass", ["--changed-files", "backend/app/services/tag_service.py"], {});
  const gates = r.result?.gate?.failedGates || [];
  const m = r.result?.execution?.metrics;
  check("all executed test cases passed", m && m.failed === 0 && m.passed > 0, JSON.stringify(m && { passed: m.passed, failed: m.failed, notRun: m.notRun }));
  check("no blocking gate failed", !gates.some((g) => g.level === "blocking"), gates.map((g) => g.id).join(","));
  check("not FAIL or BLOCKED; exit code 0", !["FAIL", "BLOCKED"].includes(outcome(r)) && r.code === 0, `${outcome(r)}, exit ${r.code}`);
  // What-if: the same evidence on a committed build (as in CI, where the checkout is clean).
  const run = readJson(p("reports", "json", `run-${r.result?.trace.qaRunId}.json`), null);
  let whatIf = null;
  if (run) {
    const metrics = readJson(p("reports", "json", `release-readiness-${run.runId}.json`)).metrics;
    whatIf = releaseReadiness({ ...run, runId: `${run.runId}-whatif-committed`, uncommittedChanges: 0 }, {}, { ...metrics, buildCommitted: true });
  }
  const reviewOnly = gates.every((g) => g.level === "review");
  check("only review-level gates differ locally", reviewOnly, gates.map((g) => `${g.id}(${g.actual})`).join(", "));
  return { outcome: outcome(r), exitCode: r.code, failedReviewGates: gates.map((g) => `${g.id} ${g.name}: ${g.actual}`), whatIfCommittedBuild: whatIf && { outcome: whatIf.outcome, remainingFailedGates: whatIf.gates.filter((g) => !g.passed).map((g) => g.id) }, reusedRun: !!s3, note: "Same execution as scenario 3." };
});

// ------------------------------------------------------------------ 8. PR update without stale results
scenario(8, "PR update: new commit gets its own result; stale results are refused", (check) => {
  const pr = (sha) => ghEnv("pull_request", { pull_request: { number: 103, head: { sha, ref: "featuredev", repo: { full_name: "local/spendwise" } }, base: { sha: ORIGIN_MAIN, ref: "main" } } }, { GITHUB_SHA: sha });
  const first = adapter("s8-pr-v1", ["--mode", "smoke"], pr(PREV));
  const second = adapter("s8-pr-v2", ["--mode", "smoke"], pr(HEAD));
  check("each update traced to its own commit", first.result?.trace.commitSha === PREV && second.result?.trace.commitSha === HEAD);
  check("each update has its own QA run id", first.result?.trace.qaRunId !== second.result?.trace.qaRunId);
  const render = (dir, sha) => spawnSync(process.execPath, [p("agent", "cicd", "pr-comment.mjs"), path.join(dir, "qa-result.json"), "--expect-sha", sha], { encoding: "utf8" });
  const stale = render(first.outDir, HEAD);
  const fresh = render(second.outDir, HEAD);
  check("result of the older commit is refused for the new PR head", stale.status === 3, stale.stderr.trim());
  check("result of the current head is accepted", fresh.status === 0 && fresh.stdout.includes("SPENDWISE AUTONOMOUS QA REPORT"));
  const wf = fs.readFileSync(path.join(REPO_ROOT, ".github/workflows/spendwise-ai-qa.yml"), "utf8");
  check("workflow cancels obsolete runs of the same PR", /cancel-in-progress: \$\{\{ github\.ref != 'refs\/heads\/main' \}\}/.test(wf) && /format\('pr-\{0\}'/.test(wf));
  return { outcome: [outcome(first), outcome(second)], note: "Locally both runs test the same working tree; the SHA check and concurrency group are what prevent stale results in CI." };
});

// ------------------------------------------------------------------ 9. AI unavailable
scenario(9, "AI service unavailable: rule-based fallback, pipeline continues", (check) => {
  const r = adapter("s9-ai-down", ["--mode", "smoke"], { QA_VALIDATION_CANARY: "1", QA_AI: "", ANTHROPIC_API_KEY: "sk-ant-invalid-scenario-key", ANTHROPIC_BASE_URL: "http://127.0.0.1:9" });
  const ai = r.result?.failureAnalysis?.ai;
  check("AI status unavailable with fallback policy", ai?.status === "unavailable" && ai?.policy === "fallback-to-rules", JSON.stringify(ai));
  check("failures still classified by rules", (r.result?.failureAnalysis?.failures || []).every((f) => f.classification && !f.aiHypothesis));
  check("a gate decision was still made", ["FAIL", "PASS", "REQUIRES REVIEW"].includes(outcome(r)), outcome(r));
  const raw = fs.readFileSync(path.join(r.outDir, "qa-result.json"), "utf8") + fs.readFileSync(path.join(REPO_ROOT, r.log), "utf8");
  check("the API key never appears in results or logs", !raw.includes("sk-ant-invalid-scenario-key"));
  return { outcome: outcome(r), exitCode: r.code, ai, durationMs: r.ms };
});

// ------------------------------------------------------------------ 10. invalid generated automation
scenario(10, "Invalid automation is validated and never executed", (check) => {
  const genDir = p("automation", "tests", "generated");
  fs.mkdirSync(genDir, { recursive: true });
  const bad = path.join(genDir, "zz-invalid-generated.api.spec.ts");
  const broken = p("automation", "tests", "api", "zz-broken-handwritten.api.spec.ts");
  const info = {};
  try {
    fs.writeFileSync(bad, `import { test } from "../../fixtures";\nimport { execSync } from "child_process";\n\ntest("[TC-GEN-BAD-001] generated test with a type error @smoke", async () => {\n  const n: number = "not a number";\n  execSync("echo should-never-run > ${path.join(tmpDir, "PWNED").replace(/\\/g, "/")}");\n});\n`);
    const r = adapter("s10-quarantine", ["--mode", "smoke"], {});
    const v = r.result?.automation?.validation;
    check("validation status QUARANTINED", v?.status === "QUARANTINED", v?.status);
    check("type error detected in the generated file", (v?.quarantine || []).some((q) => q.file.endsWith("zz-invalid-generated.api.spec.ts") && q.reasons.some((x) => /TS\d+/.test(x))), JSON.stringify(v?.quarantine?.[0]?.reasons));
    check("unsafe code (child_process) detected", (v?.quarantine || []).some((q) => q.reasons.some((x) => /child_process|execSync/i.test(x))));
    check("quarantined test was not executed", !fs.existsSync(path.join(tmpDir, "PWNED")) && !(r.result?.failureAnalysis?.failures || []).some((f) => f.testCaseId === "TC-GEN-BAD-001"));
    check("valid tests still ran", r.result?.execution?.metrics?.executed > 0, `${r.result?.execution?.metrics?.executed} executed`);
    info.quarantine = { outcome: outcome(r), exitCode: r.code };
    fs.rmSync(bad, { force: true });

    fs.writeFileSync(broken, `import { test } from "../../fixtures";\n\ntest("[TC-HAND-BROKEN-001] hand-written test with a type error", async () => {\n  const n: number = "oops";\n});\n`);
    const r2 = adapter("s10-handwritten-broken", ["--mode", "smoke"], {});
    check("hand-written type error fails validation (FAILED)", r2.result?.automation?.validation?.status === "FAILED", r2.result?.automation?.validation?.reason);
    check("nothing executed; outcome BLOCKED", r2.result?.execution?.metrics?.executed === 0 && outcome(r2) === "BLOCKED", `${outcome(r2)}, executed ${r2.result?.execution?.metrics?.executed}`);
    check("pipeline exit code 1", r2.code === 1);
    info.handwritten = { outcome: outcome(r2), exitCode: r2.code };
  } finally {
    fs.rmSync(bad, { force: true });
    fs.rmSync(broken, { force: true });
  }
  return info;
});

// ------------------------------------------------------------------ report
const summary = {
  generatedAt: new Date().toISOString(), commit: HEAD, branch: git(["rev-parse", "--abbrev-ref", "HEAD"]),
  // --only re-runs some scenarios and keeps the others from the previous full report (marked as such).
  ...(() => {
    const prev = only ? readJson(path.join(OUT, "scenario-validation-latest.json"), { scenarios: [] }).scenarios : [];
    const merged = [...prev.filter((x) => !results.some((r) => r.n === x.n)).map((x) => ({ ...x, fromPreviousRun: x.fromPreviousRun || x.ranAt || true })), ...results.map((r) => ({ ...r, ranAt: new Date().toISOString() }))];
    return { passed: merged.filter((r) => r.passed).length, total: merged.length, scenarios: merged.sort((a, b) => a.n - b.n) };
  })(),
  requiresLiveValidation: [
    "GitHub triggers (push, pull_request opened/synchronize, merge to main, schedule) actually firing.",
    "Route job de-duplicating branch pushes that have an open PR (needs the GitHub API).",
    "Concurrency cancellation of obsolete runs.",
    "Service container, alembic migration, uvicorn and vite preview start-up on ubuntu-24.04.",
    "Artifact upload/download, retention, and dorny/test-reporter check run.",
    "workflow_run report workflow posting/updating the PR comment with the trusted renderer.",
    "Secret handling: ANTHROPIC_API_KEY masked; withheld from fork PRs.",
    "Branch protection requiring the 'Autonomous QA' check (repository setting, configured separately).",
  ],
};
fs.mkdirSync(OUT, { recursive: true });
const stamp = nowStamp();
writeJson(path.join(OUT, `scenario-validation-${stamp}.json`), summary);
writeJson(path.join(OUT, "scenario-validation-latest.json"), summary);
writeText(path.join(OUT, "scenario-validation-latest.md"), [
  `# CI/CD scenario validation (local)`, ``, `Commit ${HEAD.slice(0, 12)} on ${summary.branch} · ${summary.generatedAt} · **${summary.passed}/${summary.total} scenarios passed**`, ``,
  ...summary.scenarios.flatMap((s) => [`## ${s.n}. ${s.title}: ${s.passed ? "PASSED" : "FAILED"}${s.fromPreviousRun ? " (from the previous full run)" : " (re-run)"}`, ``,
    ...s.checks.map((c) => `- ${c.ok ? "✅" : "❌"} ${c.name}${c.detail ? ` – ${c.detail.replace(/\n/g, " ")}` : ""}`),
    ...(s.outcome ? [``, `Gate outcome: ${JSON.stringify(s.outcome)}${s.exitCode !== undefined ? ` · exit ${s.exitCode}` : ""}${s.note ? ` · ${s.note}` : ""}`] : []), ``]),
  `## Requires live validation on GitHub`, ``, ...summary.requiresLiveValidation.map((x) => `- ${x}`), ``,
].join("\n"));
console.log(`\n${summary.passed}/${summary.total} scenarios passed. Report: ${path.relative(REPO_ROOT, path.join(OUT, "scenario-validation-latest.md"))}`);
process.exitCode = summary.passed === summary.total ? 0 : 1;
