// CI/CD adapter: the single entry point a pipeline calls. It reuses the QA agent's phases
// (change detection -> test generation -> automation mapping -> validation -> execution ->
// failure analysis -> gates -> reports) and returns one structured, commit-traceable JSON result.
//
//   node agent/cicd/adapter.mjs [--input ci-input.json] [--event push|pull_request|merge|schedule|manual|local]
//        [--sha <sha>] [--base <ref>] [--target <branch>] [--pr <id>] [--branch <name>]
//        [--changed-files a,b | --changed-files-file list.txt] [--env local|ci] [--mode auto|smoke|impacted|full]
//        [--output-dir reports/ci] [--no-fail]
//
// Inside GitHub Actions the inputs are read from GITHUB_* variables and the event payload.
import fs from "node:fs";
import path from "node:path";
import { analyzeFailures } from "../lib/analyze.mjs";
import { checkEnvironment, loadEnvironment } from "../lib/env.mjs";
import { computeMetrics, releaseReadiness } from "../lib/gates.mjs";
import { generateAutomation } from "../lib/generate-automation.mjs";
import { generateTests, loadCases } from "../lib/generate-tests.mjs";
import { detectChanges, featureSpecs } from "../lib/impact.mjs";
import { generateReport } from "../lib/report.mjs";
import { appendHistory, executePhases, grepForCases, runMeta } from "../lib/run.mjs";
import { AGENT_ROOT, REPO_ROOT, git, log, nowStamp, p, parseArgs, readJson, redact, rel, writeJson, writeText } from "../lib/util.mjs";
import { validateAutomation } from "../lib/validate.mjs";
import { renderPrComment } from "./pr-comment.mjs";

const ZERO = /^0+$/;
const NEW_TYPES = new Set(["NEW FEATURE"]);
const MODIFIED_TYPES = new Set(["MODIFIED FEATURE", "BUG FIX", "REFACTORING"]);

// ---------------------------------------------------------------- inputs

/** Normalise inputs from a JSON file, CLI flags and the GitHub Actions environment (in that priority). */
export function resolveInputs(argv = process.argv.slice(2), env = process.env) {
  const args = parseArgs(argv);
  const file = args.input ? readJson(path.resolve(String(args.input))) : {};
  const gh = githubContext(env);
  const pick = (...vals) => vals.find((v) => v !== undefined && v !== null && v !== "" && v !== true);
  const cfg = readJson(p("config", "qa-pipeline-config.json"));

  let changed = pick(file.changedFiles, args["changed-files"]);
  if (typeof changed === "string") changed = changed.split(",").map((s) => s.trim()).filter(Boolean);
  if (args["changed-files-file"]) changed = fs.readFileSync(String(args["changed-files-file"]), "utf8").split(/\r?\n/).map((s) => s.trim()).filter(Boolean);

  const rawEvent = pick(file.event, args.event, gh.event, "local");
  const target = pick(file.targetBranch, args.target, gh.targetBranch, cfg.defaultBranch);
  const branch = pick(file.branch, args.branch, gh.branch);
  // A push to the default branch is a merge (post-merge validation).
  const event = rawEvent === "push" && branch === cfg.defaultBranch ? "merge" : rawEvent === "workflow_dispatch" ? "manual" : rawEvent;
  const inputs = {
    repoPath: path.resolve(String(pick(file.repoPath, args.repo, env.GITHUB_WORKSPACE, REPO_ROOT))),
    commitSha: pick(file.commitSha, args.sha, gh.sha),
    baseSha: pick(file.baseSha, args.base, gh.base),
    before: pick(file.before, gh.before),
    targetBranch: target,
    prId: pick(file.prId, args.pr, gh.prId) ?? null,
    branch,
    changedFiles: Array.isArray(changed) && changed.length ? changed : null,
    environment: pick(file.environment, args.env, env.QA_ENV, env.CI ? "ci" : "local"),
    mode: pick(file.mode, args.mode, env.QA_MODE, "auto"),
    outputDir: path.resolve(AGENT_ROOT, String(pick(file.outputDir, args["output-dir"], "reports/ci"))),
    event,
    rawEvent,
    noFail: !!(file.noFail || args["no-fail"]),
    ci: gh.ci,
  };
  if (!["auto", "smoke", "impacted", "full"].includes(inputs.mode)) throw new Error(`Unknown mode "${inputs.mode}" (auto, smoke, impacted, full)`);
  if (!cfg.events[inputs.event]) throw new Error(`Unknown event "${inputs.event}". Known: ${Object.keys(cfg.events).join(", ")}`);
  if (path.resolve(inputs.repoPath) !== path.resolve(REPO_ROOT)) {
    throw new Error(`repoPath ${inputs.repoPath} is not the repository this agent belongs to (${REPO_ROOT}). The agent only operates on its own checkout.`);
  }
  return inputs;
}

function githubContext(env) {
  if (!env.GITHUB_ACTIONS) return { ci: null };
  let payload = {};
  try {
    if (env.GITHUB_EVENT_PATH) payload = JSON.parse(fs.readFileSync(env.GITHUB_EVENT_PATH, "utf8"));
  } catch {
    /* payload unavailable: fall back to env vars */
  }
  const pr = payload.pull_request;
  const server = env.GITHUB_SERVER_URL || "https://github.com";
  return {
    event: env.GITHUB_EVENT_NAME,
    sha: pr?.head?.sha || env.GITHUB_SHA,
    base: pr?.base?.sha,
    before: payload.before,
    targetBranch: pr?.base?.ref || env.GITHUB_BASE_REF || undefined,
    branch: pr?.head?.ref || env.GITHUB_HEAD_REF || env.GITHUB_REF_NAME,
    prId: pr?.number ?? null,
    ci: {
      provider: "github-actions", repository: env.GITHUB_REPOSITORY, runId: env.GITHUB_RUN_ID, runAttempt: env.GITHUB_RUN_ATTEMPT,
      buildNumber: env.GITHUB_RUN_NUMBER, workflow: env.GITHUB_WORKFLOW, actor: env.GITHUB_ACTOR,
      runUrl: env.GITHUB_RUN_ID ? `${server}/${env.GITHUB_REPOSITORY}/actions/runs/${env.GITHUB_RUN_ID}` : null,
      prUrl: pr?.number ? `${server}/${env.GITHUB_REPOSITORY}/pull/${pr.number}` : null,
      fork: !!(pr && pr.head?.repo?.full_name && pr.head.repo.full_name !== env.GITHUB_REPOSITORY),
    },
  };
}

// ---------------------------------------------------------------- test case generation (with review diff)

const comparable = (c) => JSON.stringify({ ...c, "Actual Result": "", "Execution Status": "", Evidence: "", "Execution Date": "", "Defect ID": "" });

function committedCases(feature) {
  return ["api", "integration", "functional", "regression"].flatMap((folder) => {
    const raw = git(["show", `HEAD:spendwise-qa-agent/test-cases/${folder}/${feature}-${folder}.json`], { allowFail: true });
    try { return raw ? JSON.parse(raw).cases : []; } catch { return []; }
  });
}

/**
 * Regenerate the feature's test cases from its requirement spec and compare with the committed set.
 * Generated cases are never committed by the pipeline; new or changed ones are flagged for review.
 */
export function generateWithReview(feature) {
  const before = committedCases(feature);
  const summary = generateTests({ feature });
  const after = loadCases(feature);
  const old = new Map(before.map((c) => [c["Test Case ID"], c]));
  const now = new Map(after.map((c) => [c["Test Case ID"], c]));
  const added = after.filter((c) => !old.has(c["Test Case ID"])).map((c) => c["Test Case ID"]);
  const removed = before.filter((c) => !now.has(c["Test Case ID"])).map((c) => c["Test Case ID"]);
  const changed = after.filter((c) => old.has(c["Test Case ID"]) && comparable(old.get(c["Test Case ID"])) !== comparable(c)).map((c) => c["Test Case ID"]);
  // Duplicates: same id twice, or the same scenario + steps under different ids.
  const seenId = new Set();
  const seenBody = new Map();
  const duplicates = [];
  for (const c of after) {
    const id = c["Test Case ID"];
    if (seenId.has(id)) duplicates.push({ id, reason: "duplicate id" });
    seenId.add(id);
    const body = `${c.Scenario}|${(c.Steps || []).join("|")}|${c["Test Data"]}`;
    if (seenBody.has(body)) duplicates.push({ id, reason: `same scenario and steps as ${seenBody.get(body)}` });
    else seenBody.set(body, id);
  }
  const pending = added.length + changed.length + removed.length;
  return {
    featureId: feature, total: after.length, reused: after.length - added.length - changed.length, added, changed, removed, duplicates,
    uncoveredRequirements: summary.uncoveredRequirements,
    review: pending
      ? { status: "PENDING REVIEW", note: "Generated test cases differ from the committed set. They were used for this run only and are not committed by the pipeline. A reviewer approves them by regenerating locally (npm run generate-tests) and committing in a PR." }
      : { status: "APPROVED", note: "Identical to the committed (reviewed) test cases." },
  };
}

// ---------------------------------------------------------------- execution plan

/**
 * Build the phase plan (spec phases C-H; A environment validation and B build/deploy are done by
 * executePhases and the workflow). Each test case runs in exactly one phase.
 */
export function buildPlan({ impact, inputs, features, quarantinedCaseIds = [], canary = false }) {
  const cfg = readJson(p("config", "qa-pipeline-config.json"));
  const ev = cfg.events[inputs.event];
  const projects = ev.projects;
  const scope = inputs.mode === "auto" ? (impact.regression.full ? "full" : ev.scope) : inputs.mode;
  const scopeReason = inputs.mode !== "auto" ? `mode "${inputs.mode}" requested`
    : impact.regression.full ? `full regression: ${impact.regression.reasons.join(", ")}` : `event "${inputs.event}" default (${ev.scope})`;

  const cases = features.flatMap((f) => loadCases(f));
  const typeOf = Object.fromEntries(impact.features.map((f) => [f.featureId, f.changeType]));
  const quarantined = new Set(quarantinedCaseIds);
  const runnable = cases.filter((c) => c["Automation Status"] === "Automated" && !quarantined.has(c["Test Case ID"]));
  const ids = (list) => list.map((c) => c["Test Case ID"]);
  const isSmoke = (c) => c.Tags.includes("@smoke");
  const isReg = (c) => c.Tags.includes("@regression");
  const isApiInt = (c) => c.Tags.includes("@api") || c.Tags.includes("@integration");

  const phases = [];
  const skipped = [];
  const casePhases = {};
  const add = (name, description, list, extra = {}) => {
    if (!extra.grep && !list.length) { skipped.push({ name, description, reason: "no test cases selected for this phase" }); return; }
    phases.push({ name, description, projects: extra.projects || projects, grep: extra.grep ?? grepForCases(ids(list)), extraArgs: extra.extraArgs, caseIds: ids(list) });
    for (const id of ids(list)) casePhases[id] = [...(casePhases[id] || []), name];
  };

  add("C-smoke", "Smoke tests (@smoke)", runnable.filter(isSmoke), { grep: "@smoke" });
  for (const c of runnable.filter(isSmoke)) casePhases[c["Test Case ID"]] = ["C-smoke"];
  const rest = runnable.filter((c) => !isSmoke(c));
  const featType = (c) => typeOf[c["Feature ID"]];

  if (scope === "smoke") {
    skipped.push({ name: "D..H", description: "Feature, regression and API phases", reason: "smoke-only run requested" });
  } else if (scope === "full") {
    add("H-full-regression", "Full regression: every test except smoke (already run)", rest, { grep: null, extraArgs: ["--grep-invert", "@smoke|@canary"] });
    for (const c of rest) casePhases[c["Test Case ID"]] = ["H-full-regression"];
  } else {
    const feat = rest.filter((c) => !isReg(c));
    const specs = featureSpecs();
    const impacted = (c) => (specs[c["Feature ID"]]?.moduleIds || [c["Feature ID"]]).some((m) => impact.regression.modules.includes(m));
    const changedType = (c) => NEW_TYPES.has(featType(c)) || MODIFIED_TYPES.has(featType(c));
    add("D-new-feature", "Tests for NEW features", feat.filter((c) => NEW_TYPES.has(featType(c)) && !isApiInt(c)));
    add("E-modified-feature", "Tests for MODIFIED features (incl. bug fixes and refactoring)", feat.filter((c) => MODIFIED_TYPES.has(featType(c)) && !isApiInt(c)));
    add("F-impacted-regression", `Regression of impacted modules (${impact.regression.modules.join(", ") || "none"})`, rest.filter((c) => isReg(c) && impacted(c)));
    add("G-api-integration", "API and integration tests of the changed features", feat.filter((c) => changedType(c) && isApiInt(c)));
    // Changed or new automation files run too (test-only changes), minus cases already planned.
    const changedTestFiles = (impact.changedFiles || []).filter((f) => f.status !== "D" && /^spendwise-qa-agent\/automation\/tests\/.+\.spec\.ts$/.test(f.file))
      .map((f) => f.file.replace(/^spendwise-qa-agent\//, ""));
    const inChanged = new Set(casesInFiles(changedTestFiles, features));
    add("T-changed-tests", `Tests in changed automation files (${changedTestFiles.length})`, rest.filter((c) => inChanged.has(c["Test Case ID"]) && !casePhases[c["Test Case ID"]]));
    skipped.push({ name: "H-full-regression", description: "Full regression", reason: "not needed: change analysis was certain enough to stay targeted" });
  }
  if (canary) {
    phases.push({ name: "V-validation-canary", description: "CI validation canaries (designed to fail; QA_VALIDATION_CANARY=1)", projects: ["api", "chromium"], grep: "@canary", caseIds: ["TC-CANARY-REG-001", "TC-CANARY-UI-001"] });
  }

  const selectedCaseIds = [...new Set(phases.flatMap((ph) => ph.caseIds))];
  return { scope, scopeReason, projects, phases, skippedPhases: skipped, casePhases, selectedCaseIds, quarantinedCaseIds: [...quarantined] };
}

// ---------------------------------------------------------------- main flow

/** Test case ids used in automation files: tc("KEY") means TC-<feature>-KEY, tc("TC-...") is literal. */
export function casesInFiles(files, features = Object.keys(featureSpecs())) {
  const known = new Set(features.flatMap((f) => loadCases(f).map((c) => c["Test Case ID"])));
  return files.flatMap((f) => {
    const abs = p(...f.split("/"));
    if (!fs.existsSync(abs)) return [];
    return [...fs.readFileSync(abs, "utf8").matchAll(/\btc\(\s*["'`]([A-Z0-9-]+)["'`]/g)].flatMap((m) => {
      const key = m[1];
      if (key.startsWith("TC-")) return [key];
      return features.map((ft) => `TC-${ft}-${key}`).filter((id) => known.has(id));
    });
  });
}

export async function runPipeline(inputs) {
  const started = new Date();
  const runId = `${nowStamp(started)}_ci_${inputs.event}`;
  const cfg = readJson(p("config", "qa-pipeline-config.json"));
  const canary = process.env.QA_VALIDATION_CANARY === "1";
  log.step(`Spendwise AI QA pipeline · run ${runId} · event ${inputs.event}${inputs.prId ? ` (PR #${inputs.prId})` : ""}`);

  // 1-4. Event, changed files, change classification, affected modules.
  const impact = detectChanges({
    base: inputs.baseSha, head: inputs.commitSha, eventName: inputs.event, prId: inputs.prId, branch: inputs.branch,
    sha: inputs.commitSha, before: inputs.before, changedFiles: inputs.changedFiles, workingTree: inputs.event === "local",
  });

  // 5-7. Features with a requirement spec get their test cases (re)generated and mapped to automation.
  const specs = featureSpecs();
  const specFeatures = Object.keys(specs);
  const affected = specFeatures.filter((f) => impact.features.some((x) => specs[f].moduleIds.includes(x.featureId) && !["CONFIGURATION CHANGE", "TEST-ONLY CHANGE"].includes(x.changeType)));
  const testOnly = impact.features.some((x) => x.changeType === "TEST-ONLY CHANGE");
  const fullScope = inputs.mode === "full" || (inputs.mode === "auto" && (impact.regression.full || cfg.events[inputs.event].scope === "full"));
  // Test-only changes and full runs still exercise every feature with automation.
  // With no affected feature (e.g. docs only) the smoke tests of every feature still run.
  const features = fullScope || testOnly || !affected.length ? specFeatures : affected;
  const testCases = features.map(generateWithReview);
  const automation = features.map((f) => {
    const a = generateAutomation({ feature: f });
    return { featureId: f, total: a.total, automated: a.automated, missing: a.missing };
  });

  // Validation before anything runs. Generated code is untrusted.
  const env = loadEnvironment(inputs.environment);
  const allCaseIds = features.flatMap((f) => loadCases(f).filter((c) => c["Automation Status"] === "Automated").map((c) => c["Test Case ID"]));
  const validation = validateAutomation({ projects: cfg.events[inputs.event].projects, requiredCaseIds: allCaseIds });
  const quarantineFiles = validation.quarantine.map((q) => q.file);
  const plan = buildPlan({ impact, inputs, features, quarantinedCaseIds: casesInFiles(quarantineFiles, features), canary });

  const meta = runMeta({
    runId, mode: "ci", event: inputs.event, feature: features[0] || null, features, environment: env.name, baseUrl: env.baseUrl, apiUrl: env.apiUrl,
    projects: plan.projects, grep: null, commitFull: impact.event.commit, ...(impact.event.commit ? { commit: impact.event.commit.slice(0, 10) } : {}),
    branch: inputs.branch || impact.event.branch, ci: { ...(inputs.ci || {}), prId: inputs.prId, provider: inputs.ci?.provider || "local" },
    selectedCaseIds: plan.selectedCaseIds, quarantinedCaseIds: plan.quarantinedCaseIds, casePhases: plan.casePhases,
    coverageGaps: impact.coverageGaps, validation: { status: validation.status, reason: validation.reason, quarantine: validation.quarantine, steps: validation.steps },
    validationCanary: canary, startedAt: started.toISOString(),
  });

  let runRecord;
  if (validation.status === "FAILED") {
    // Invalid automation is never executed: the run is BLOCKED with the validation errors as evidence.
    const health = await checkEnvironment(env, 10000);
    runRecord = { ...meta, finishedAt: new Date().toISOString(), health, results: [],
      blockedReason: `Automation validation failed; no tests were executed. ${validation.reason}`,
      phases: plan.phases.map((ph) => ({ name: ph.name, status: "Not Run", reason: "automation validation failed" })), logFile: null };
    writeJson(p("reports", "json", `run-${runId}.json`), runRecord);
    writeJson(p("reports", "json", "run-latest.json"), runRecord);
  } else {
    fs.rmSync(p("reports", "allure", "allure-results"), { recursive: true, force: true });
    const extraEnv = { QA_QUARANTINE: quarantineFiles.join(",") };
    const stopRule = cfg.execution.stopAfterCriticalSmokeFailure
      ? (results) => (results.some((r) => r.phase === "C-smoke" && r.status === "Failed" && r.tags.includes("@critical")) ? "a critical smoke test failed" : null)
      : undefined;
    runRecord = await executePhases({ runId, env, meta, phases: plan.phases, healthRetries: cfg.execution.healthCheckRetries,
      healthIntervalMs: cfg.execution.healthCheckIntervalMs, stopRule, extraEnv });
  }

  // 10-15. Failure analysis, gates, reports.
  const analysis = await analyzeFailures(runRecord, { feature: features[0] });
  const metrics = computeMetrics(runRecord, analysis, features[0]);
  const readiness = releaseReadiness(runRecord, analysis, metrics);
  appendHistory({ runId, mode: "ci", event: inputs.event, commit: runRecord.commit, feature: features.join(","), at: runRecord.startedAt,
    passRate: metrics.passRate, passed: metrics.passed, failed: metrics.failed, blocked: metrics.blocked, notRun: metrics.notRun,
    decision: readiness.decision, outcome: readiness.outcome });
  const context = { impact, plan: { ...plan, phases: plan.phases.map(({ caseIds, ...ph }) => ({ ...ph, cases: caseIds.length })) }, testCases, automation };
  const reports = features.length ? generateReport({ runRecord, analysis, metrics, readiness, feature: features[0], context }) : null;

  const result = buildResult({ inputs, runId, impact, testCases, automation, validation, plan, runRecord, analysis, metrics, readiness, reports });
  writeOutputs(inputs, result);
  return result;
}

const shortErr = (s) => redact((s || "").split("\n").find((l) => l.trim()) || "").slice(0, 300);

export function buildResult({ inputs, runId, impact, testCases, automation, validation, plan, runRecord, analysis, metrics, readiness, reports, error }) {
  const failedGates = (readiness?.gates || []).filter((g) => !g.passed).map((g) => ({ id: g.id, name: g.name, level: g.level, actual: g.actual, required: `${g.operator} ${g.threshold}` }));
  return {
    schemaVersion: 1,
    tool: "spendwise-qa-agent/cicd-adapter",
    generatedAt: new Date().toISOString(),
    trace: {
      commitSha: impact?.event.commit || inputs.commitSha || null, baseSha: impact?.base || inputs.baseSha || null, branch: inputs.branch || impact?.event.branch || null,
      targetBranch: inputs.targetBranch, prId: inputs.prId, event: inputs.event, rawEvent: inputs.rawEvent, qaRunId: runId,
      ciRunId: inputs.ci?.runId || null, ciRunAttempt: inputs.ci?.runAttempt || null, ciRunUrl: inputs.ci?.runUrl || null, prUrl: inputs.ci?.prUrl || null,
      repository: inputs.ci?.repository || null, forkPullRequest: !!inputs.ci?.fork,
    },
    input: { environment: inputs.environment, mode: inputs.mode, changedFilesProvided: !!inputs.changedFiles, outputDir: rel(inputs.outputDir) },
    featureAnalysis: impact ? {
      riskLevel: impact.riskLevel, changedFiles: impact.changedFiles.length, affectedModules: impact.affectedModules,
      features: impact.features.map((f) => ({ id: f.featureId, name: f.featureName, changeType: f.changeType, risk: f.riskLevel, files: f.changedFiles.length, requirementSpec: f.requirementSpec, reasons: f.classificationReasons })),
      regression: impact.regression, coverageGaps: impact.coverageGaps, recommendedTests: impact.recommendedTests,
    } : null,
    testCases: testCases || [],
    automation: automation ? { features: automation, validation: validation && { status: validation.status, reason: validation.reason, quarantine: validation.quarantine, discoveredTests: validation.discoveredTests, missingCaseIds: validation.missingCaseIds, steps: validation.steps.map((s) => ({ step: s.step, ok: s.ok, skipped: !!s.skipped, detail: s.detail })) } } : null,
    execution: plan ? {
      scope: plan.scope, scopeReason: plan.scopeReason, projects: plan.projects, validationCanary: !!runRecord?.validationCanary,
      environmentHealthy: !!runRecord?.health?.healthy, environmentChecks: (runRecord?.health?.checks || []).map((c) => ({ name: c.name, ok: c.ok, detail: c.error || c.detail || c.status })),
      blockedReason: runRecord?.blockedReason || null,
      phases: plan.phases.map((ph) => ({ name: ph.name, description: ph.description, projects: ph.projects, plannedCases: ph.caseIds.length, ...(runRecord?.phases || []).find((x) => x.name === ph.name) })),
      skippedPhases: plan.skippedPhases,
      metrics: metrics && { inScope: metrics.inScope, executed: metrics.executed, passed: metrics.passed, failed: metrics.failed, blocked: metrics.blocked, skipped: metrics.skipped, notRun: metrics.notRun, flaky: metrics.flaky, passRate: metrics.passRate, executions: metrics.executions, requirementCoverage: metrics.requirementCoverage, automationCoverage: metrics.automationCoverage, regressionCoverage: metrics.regressionCoverage, wallClockMs: metrics.wallClockMs },
    } : null,
    failureAnalysis: analysis ? {
      ai: analysis.ai,
      failures: analysis.failures.map((f) => ({
        testCaseId: f.testCaseId, name: f.title, feature: f.feature, phase: f.phase, project: f.project, browser: f.evidenceDetail?.browser,
        failedStep: f.failedStep, failedAt: f.failedAt, expected: f.expected, actual: shortErr(f.error), stack: redact(f.evidenceDetail?.stack || "").slice(0, 1500) || null,
        classification: f.ciLabel, ruleCategory: f.category, confidence: f.confidence, evidenceBasedReason: f.reason,
        aiHypothesis: f.ai ? { rootCause: f.ai.suspectedRootCause, classification: f.ai.classification, confidence: f.ai.confidence, source: f.ai.source } : null,
        recommendedAction: f.recommendedAction, defectId: f.defectId,
        evidence: { screenshots: f.evidenceDetail?.screenshots || [], traces: f.evidenceDetail?.traces || [], logs: f.evidenceDetail?.logs || [], runLog: runRecord?.logFile || null },
        attempts: f.attempts || [],
      })),
      openDefects: analysis.openDefects.map((d) => ({ id: d.id, title: d.title, severity: d.severity, testCaseId: d.testCaseId, report: d.reportFile })),
    } : null,
    reports: reports ? { ...reports, impact: "spendwise-qa-agent/reports/json/impact-analysis-latest.md", readiness: "spendwise-qa-agent/reports/json/release-readiness-latest.md", validation: "spendwise-qa-agent/reports/json/automation-validation-latest.json" } : null,
    gate: readiness ? {
      outcome: readiness.outcome, decision: readiness.decision, finalRecommendation: readiness.finalRecommendation,
      failedGates, reasons: readiness.reasons, risks: readiness.risks, remediation: readiness.remediation, note: readiness.note,
    } : { outcome: "BLOCKED", decision: "NOT READY", finalRecommendation: "REQUIRES MANUAL REVIEW", failedGates: [], reasons: [`Pipeline error: ${redact(error || "unknown")}`], risks: [], remediation: ["See the pipeline log."], note: "No quality decision could be made." },
    status: error ? "ERROR" : "COMPLETED",
    error: error ? redact(error) : null,
  };
}

export function writeOutputs(inputs, result) {
  fs.mkdirSync(inputs.outputDir, { recursive: true });
  const jsonFile = path.join(inputs.outputDir, "qa-result.json");
  writeJson(jsonFile, result);
  const comment = renderPrComment(result);
  writeText(path.join(inputs.outputDir, "pr-summary.md"), comment);
  if (process.env.GITHUB_STEP_SUMMARY) fs.appendFileSync(process.env.GITHUB_STEP_SUMMARY, `${comment}\n`);
  if (process.env.GITHUB_OUTPUT) fs.appendFileSync(process.env.GITHUB_OUTPUT, `outcome=${result.gate.outcome}\nrecommendation=${result.gate.finalRecommendation}\n`);
  log.ok(`Structured result: ${rel(jsonFile)} · PR summary: ${rel(path.join(inputs.outputDir, "pr-summary.md"))}`);
}

export function exitCodeFor(result, inputs) {
  const cfg = readJson(p("config", "qa-pipeline-config.json")).outcome;
  if (inputs.noFail) return 0;
  const failing = new Set([...cfg.failPipelineOn, ...(cfg.requiresReviewIsFailure ? ["REQUIRES REVIEW"] : [])]);
  return failing.has(result.gate.outcome) ? 1 : 0;
}

async function main() {
  let inputs;
  try {
    inputs = resolveInputs();
  } catch (err) {
    console.error(`✖ Invalid input: ${err.message}`);
    process.exitCode = 2;
    return;
  }
  let result;
  try {
    result = await runPipeline(inputs);
  } catch (err) {
    log.warn(`Pipeline error: ${err.stack || err.message}`);
    result = buildResult({ inputs, runId: `${nowStamp()}_ci_${inputs.event}`, error: err.message });
    writeOutputs(inputs, result);
  }
  log.step(`Quality gate outcome: ${result.gate.outcome} · ${result.gate.finalRecommendation}`);
  process.exitCode = exitCodeFor(result, inputs);
}

if (process.argv[1] && path.resolve(process.argv[1]) === path.resolve(new URL(import.meta.url).pathname)) main();
