// Phases 6-8: turn raw executions into test-case results, classify every failure with its evidence, and
// write defect reports for application defects (deduplicated across runs). Defects are local Markdown
// files; no external ticket is created. Evidence (collected facts) and hypotheses (rules or AI) are kept
// apart in every output.
import fs from "node:fs";
import { aiHypotheses } from "./ai.mjs";
import { loadCases } from "./generate-tests.mjs";
import { log, p, readJson, redact, rel, writeJson, writeText } from "./util.mjs";

export const CATEGORIES = [
  "Application Defect", "Automation Script Issue", "Environment Issue", "Test Data Issue",
  "Requirement Ambiguity", "Intermittent Failure", "Unknown",
];
// Names used by the CI/CD summary (spec wording) for each category.
export const CI_LABEL = {
  "Application Defect": "APPLICATION DEFECT", "Automation Script Issue": "AUTOMATION DEFECT", "Environment Issue": "ENVIRONMENT FAILURE",
  "Test Data Issue": "TEST DATA ISSUE", "Requirement Ambiguity": "REQUIREMENT AMBIGUITY", "Intermittent Failure": "FLAKY TEST", Unknown: "UNKNOWN",
};
const ACTION = {
  "Application Defect": "Reproduce with the automated test, fix the application, re-run the pipeline.",
  "Automation Script Issue": "Fix the test or page object (locator, data setup, assertion); no product change needed.",
  "Environment Issue": "Check the test environment (services, database, logs) and re-run; not a product verdict.",
  "Test Data Issue": "Fix the test data preparation (factory/fixtures) and re-run.",
  "Requirement Ambiguity": "Confirm the expected behaviour with the product owner before raising a defect.",
  "Intermittent Failure": "Investigate timing/ordering; keep the retry history; quarantine only with an owner and a ticket.",
  Unknown: "Triage manually using the screenshot, trace and logs.",
};

const BROWSERS = ["chromium", "firefox", "webkit"];

function caseMatchesGrep(c, grep) {
  if (!grep) return true;
  const title = `[${c["Test Case ID"]}] ${c.Scenario} ${c.Tags.join(" ")}`;
  return new RegExp(grep).test(title);
}

/** Case-level status from all executions that evidence it. */
export function evaluateCases(runRecord, feature) {
  const features = runRecord.features?.length ? runRecord.features : [feature].filter(Boolean);
  const cases = features.flatMap((f) => loadCases(f));
  const selected = runRecord.selectedCaseIds ? new Set(runRecord.selectedCaseIds) : null;
  const quarantined = new Set(runRecord.quarantinedCaseIds || []);
  const phasesOf = runRecord.casePhases || {};
  const known = new Set(cases.map((c) => c["Test Case ID"]));

  const evaluated = cases.map((c) => {
    const id = c["Test Case ID"];
    const inScope = selected ? selected.has(id) : caseMatchesGrep(c, runRecord.grep);
    const execs = runRecord.results.filter((r) => r.testCaseId === id || r.covers.includes(id));
    const isCrossBrowser = /Cross-Browser/.test(c["Test Type"]) && !execs.some((r) => r.testCaseId === id);
    let status;
    let note = "";
    if (!inScope) {
      status = "Not Run";
      note = "Outside this run's scope";
    } else if (quarantined.has(id) && !execs.length) {
      status = "Not Run";
      note = "Automation failed validation and was quarantined (not executed)";
    } else if (!execs.length) {
      status = runRecord.blockedReason ? "Blocked" : "Not Run";
      note = runRecord.blockedReason || (runRecord.phases || []).find((ph) => ph.status === "Not Run")?.reason
        || (c["Automation Status"] === "Automated" ? "No execution found for this case in the selected projects" : "Manual test case");
    } else if (execs.some((r) => r.status === "Failed")) {
      status = "Failed";
    } else if (execs.every((r) => r.status === "Skipped")) {
      status = "Skipped";
      note = "Skipped by the test (test.skip/test.fixme: automation pending)";
    } else if (execs.some((r) => r.status === "Blocked")) {
      status = "Blocked";
      note = "Run interrupted";
    } else if (isCrossBrowser) {
      const ran = new Set(execs.filter((r) => r.status === "Passed").map((r) => r.project));
      const missing = BROWSERS.filter((b) => !ran.has(b));
      status = missing.length ? "Not Run" : "Passed";
      note = missing.length ? `Cross-browser evidence missing for: ${missing.join(", ")} (run mode cross-browser or all)` : "Passed in chromium, firefox and webkit";
    } else {
      status = "Passed";
    }
    return caseRecord(c, status, note, execs, inScope, runRecord, phasesOf[id]);
  });

  // Executions that don't belong to a generated test case (e.g. the CI validation canary) are still
  // reported and counted - never dropped.
  const untraced = new Map();
  for (const r of runRecord.results.filter((x) => !x.testCaseId || !known.has(x.testCaseId))) {
    const id = r.testCaseId || `UNTRACED-${r.title.slice(0, 40)}`;
    if (!untraced.has(id)) untraced.set(id, []);
    untraced.get(id).push(r);
  }
  for (const [id, execs] of untraced) {
    const r0 = execs[0];
    const ann = (t) => r0.annotations.find((a) => a.type === t)?.description;
    const c = {
      "Test Case ID": id, "Feature ID": id.startsWith("TC-CANARY") ? "CANARY" : "UNTRACED", Module: "Untraced", Scenario: r0.title.replace(/^\[[^\]]+\]\s*/, ""),
      Description: "Execution without a generated test case.", "Requirement IDs": [], Preconditions: [], "Test Data": "", Steps: [],
      "Expected Result": "See test code", Priority: ann("priority") || "P3", Severity: ann("severity") || "Medium", "Test Type": "Untraced",
      Tags: r0.tags.map((t) => (t.startsWith("@") ? t : `@${t}`)), "Automation Status": "Automated", "Automation Script": `${r0.file}:${r0.line}`, "Defect ID": "",
    };
    const status = execs.some((r) => r.status === "Failed") ? "Failed" : execs.every((r) => r.status === "Skipped") ? "Skipped" : "Passed";
    evaluated.push(caseRecord(c, status, "", execs, true, runRecord, ["validation"], true));
  }
  return evaluated;
}

function caseRecord(c, status, note, execs, inScope, runRecord, phases = [], untraced = false) {
  const failed = execs.filter((r) => r.status === "Failed");
  const actual = status === "Passed"
    ? `As expected in ${execs.filter((r) => r.status === "Passed").map((r) => r.project).join(", ")}${execs.some((r) => r.flaky) ? " (passed on retry: flaky)" : ""}`
    : status === "Failed" ? (failed[0].error || "Failed").split("\n").filter(Boolean).slice(0, 3).join(" ").slice(0, 400)
      : note;
  return {
    ...c,
    "Actual Result": actual,
    "Execution Status": status,
    Evidence: [...new Set(execs.flatMap((r) => r.evidence))].join(" | "),
    "Execution Date": execs[0]?.startedAt?.slice(0, 19).replace("T", " ") || (inScope ? runRecord.startedAt.slice(0, 19).replace("T", " ") : ""),
    _inScope: inScope,
    _note: note,
    _phases: phases,
    _untraced: untraced,
    _durationMs: execs.reduce((s, r) => s + r.durationMs, 0),
    _failureReason: failed[0] ? (failed[0].error || "").split("\n").find((l) => l.trim())?.slice(0, 200) : "",
    _executions: execs.map((r) => ({ project: r.project, status: r.status, flaky: r.flaky, durationMs: r.durationMs, file: r.file, line: r.line, retries: r.retries })),
    _flaky: execs.some((r) => r.flaky),
  };
}

/** Classify one failed execution (rule-based, deterministic). */
export function classify(result, testCase, spec) {
  const e = result.error || "";
  const assumed = (testCase?.["Requirement IDs"] || []).some((rid) => spec?.requirements.find((r) => r.id === rid)?.assumption);
  const m = (re) => re.test(e);
  if (m(/ENVIRONMENT:|ECONNREFUSED|ECONNRESET|ENOTFOUND|net::ERR_CONNECTION|socket hang up|getaddrinfo/))
    return { category: "Environment Issue", confidence: "High", reason: "The application or a dependency was unreachable." };
  if (m(/TEST DATA:/)) return { category: "Test Data Issue", confidence: "High", reason: "Test data could not be prepared (see message)." };
  if (m(/AUTOMATION:|TypeError|ReferenceError|SyntaxError|strict mode violation|Unknown test case|is not a function/))
    return { category: "Automation Script Issue", confidence: "High", reason: "The failure is in the test code or its locators, not the application." };
  if (m(/apiRequestContext\.\w+: Timeout|Timeout \d+ms exceeded.*fetch/s))
    return { category: "Environment Issue", confidence: "Medium", reason: "An API call did not answer in time. Check server load and logs; if it reproduces on an idle server, treat it as a performance defect." };
  if (m(/got 5\d\d|status.*5\d\d|Internal Server Error/))
    return { category: "Application Defect", confidence: "High", reason: "The server returned a 5xx error." };
  if (assumed && m(/expect\(|Expected|Received/))
    return { category: "Requirement Ambiguity", confidence: "Medium", reason: "The expectation comes from an assumption, not a documented requirement; confirm the requirement before raising a defect." };
  if (m(/waiting for (getBy|locator)|element\(s\) not found|toBeVisible|toBeHidden/) && !m(/Received string|Expected (string|value|pattern):/))
    return { category: "Unknown", confidence: "Low", reason: "A UI element was not found in time. Check the screenshot/trace: either the UI changed (script) or the feature did not render (defect)." };
  if (m(/Expected|Received|expect\(/))
    return { category: "Application Defect", confidence: "Medium", reason: "The application responded but the result differs from the documented expectation." };
  return { category: "Unknown", confidence: "Low", reason: "No rule matched; manual triage needed." };
}

/** Error-level lines from the application log, if the environment provides one (QA_APP_LOG). */
function appLogExcerpt() {
  const file = process.env.QA_APP_LOG;
  if (!file || !fs.existsSync(file)) return null;
  const lines = fs.readFileSync(file, "utf8").split("\n");
  const hits = [];
  lines.forEach((l, i) => { if (/\b(ERROR|CRITICAL|Traceback|Exception| 5\d\d )\b/.test(l)) hits.push(...lines.slice(i, i + 3)); });
  return hits.length ? redact(hits.slice(-40).join("\n")) : "No error-level entries in the application log.";
}

const signature = (tcId, error) =>
  `${tcId}::${(error || "").split("\n").find((l) => l.trim()) || ""}`.replace(/[0-9a-f]{8}-[0-9a-f-]{27}/gi, "<uuid>").replace(/\d+(\.\d+)?/g, "#").slice(0, 300);

function defectMarkdown(d) {
  return [
    `# ${d.id}: ${d.title}`, ``,
    `| Field | Value |`, `|---|---|`,
    ...[["Defect ID", d.id], ["Status", d.status], ["Severity", d.severity], ["Priority", d.priority], ["Feature", d.feature],
      ["Module", d.module], ["Test Case", d.testCaseId], ["Requirement(s)", d.requirements.join(", ") || "–"],
      ["Classification", `${d.classification} (confidence ${d.confidence})`], ["Environment", d.environment],
      ["Build", `${d.branch} @ ${d.commit}${d.uncommittedChanges ? ` + ${d.uncommittedChanges} uncommitted change(s)` : ""}`],
      ["Pipeline run", d.pipelineRun || "local"], ["Browser/Project", d.projects.join(", ")], ["First seen", d.firstSeen], ["Last seen", d.lastSeen],
      ["Occurrences", `${d.occurrences} run(s): ${d.runs.slice(-5).join(", ")}`]].map(([k, v]) => `| ${k} | ${String(v).replace(/\|/g, "\\|")} |`),
    ``, `## Preconditions`, ...(d.preconditions.length ? d.preconditions.map((x) => `- ${x}`) : ["- See the automated test"]),
    ``, `## Steps to reproduce`, ...(d.steps.length ? d.steps.map((x, i) => `${i + 1}. ${x}`) : ["1. Run the automated test below"]),
    ``, `Automated reproduction: \`npx playwright test ${d.script} --grep "${d.testCaseId}"\` (in spendwise-qa-agent/)`,
    ``, `## Expected result`, d.expected,
    ``, `## Actual result (evidence)`, "```", d.actual, "```", ...(d.failedAt ? [`Failed at \`${d.failedAt}\`${d.failedStep ? `: \`${d.failedStep}\`` : ""}`] : []),
    ``, `## Attempts`, ...d.attempts.map((a) => `- try ${a.retry}: ${a.status}${a.error ? ` – ${a.error}` : ""}`),
    ``, `## Analysis (hypothesis, not evidence)`, `- Rules: ${d.reason}`, ...(d.ai ? [`- ${d.ai.source}: ${d.ai.suspectedRootCause} (confidence ${d.ai.confidence})`] : []),
    ``, `## Evidence files`, ...(d.evidence.length ? d.evidence.map((x) => `- ${x}`) : ["- (none captured)"]),
    ``, `_Generated by the Spendwise QA agent. Not filed in any external tracker; review before raising a ticket._`, ``,
  ].join("\n");
}

export async function analyzeFailures(runRecord, { feature = "TAG", useAI = true } = {}) {
  log.step("Analyzing failures");
  const features = runRecord.features?.length ? runRecord.features : [feature];
  const specs = Object.fromEntries(features.map((f) => [f, readJson(p("knowledge-base", "requirements", `${f}.json`), null)]));
  const caseResults = evaluateCases(runRecord, feature);
  const byId = new Map(caseResults.map((c) => [c["Test Case ID"], c]));
  const index = readJson(p("defects", "defects-index.json"), { defects: [] });
  const failures = [];
  const appLog = appLogExcerpt();

  for (const r of runRecord.results) {
    const tc = byId.get(r.testCaseId) || byId.get(r.testCaseId || `UNTRACED-${r.title.slice(0, 40)}`);
    const evidence = { error: (r.error || r.firstError || "").split("\n").slice(0, 14).join("\n"), stack: r.stack, failedAt: r.failedAt, failedStep: r.failedStep,
      screenshots: r.evidence.filter((e) => /screenshots\//.test(e)), traces: r.evidence.filter((e) => /traces\//.test(e)), logs: r.evidence.filter((e) => /logs\//.test(e)),
      browser: r.browser, attempts: r.attempts };
    const base = { testCaseId: r.testCaseId, title: r.title, project: r.project, phase: r.phase, feature: tc?.["Feature ID"], expected: tc?.["Expected Result"] || "",
      failedAt: r.failedAt, failedStep: r.failedStep, attempts: r.attempts, evidence: r.evidence, evidenceDetail: evidence, defectId: null };
    if (r.flaky) {
      failures.push({ ...base, category: "Intermittent Failure", confidence: "Medium", ciLabel: CI_LABEL["Intermittent Failure"],
        reason: `Failed then passed on retry (${r.retries} retr${r.retries === 1 ? "y" : "ies"}). Counted as passed but flagged as flaky.`,
        error: (r.firstError || "").split("\n").slice(0, 6).join("\n"), recommendedAction: ACTION["Intermittent Failure"] });
      continue;
    }
    if (r.status !== "Failed") continue;
    const cls = classify(r, tc, specs[tc?.["Feature ID"]]);
    failures.push({ ...base, ...cls, ciLabel: CI_LABEL[cls.category], error: evidence.error, recommendedAction: ACTION[cls.category], appLog });
  }

  // AI hypotheses (optional). They are attached next to the rule-based classification, never replace it.
  const toAnalyze = failures.filter((f) => f.category !== "Intermittent Failure");
  const ai = useAI ? await aiHypotheses(toAnalyze) : { status: "disabled", reason: "AI not requested", analyses: {} };
  for (const f of failures) {
    const a = ai.analyses?.[`${f.testCaseId}::${f.project}`];
    if (a) { f.ai = a; if (a.recommendedAction) f.recommendedAction = `${f.recommendedAction} AI suggests: ${a.recommendedAction}`; }
  }

  for (const f of failures.filter((x) => x.category === "Application Defect")) {
    const tc = byId.get(f.testCaseId);
    // Validation canaries fail on purpose: they are reported as failures but never become defects.
    if (!tc || tc["Feature ID"] === "CANARY") continue;
    const r = runRecord.results.find((x) => x.testCaseId === f.testCaseId && x.project === f.project);
    const sig = signature(f.testCaseId, r?.error);
    let d = index.defects.find((x) => x.signature === sig);
    const now = runRecord.startedAt;
    if (!d) {
      d = {
        id: `DEF-${tc["Feature ID"]}-${String(index.defects.length + 1).padStart(3, "0")}`, signature: sig, status: "Open",
        title: `${tc.Scenario}: ${(r?.error || "").split("\n").find((l) => l.trim())?.slice(0, 90) ?? "failed"}`,
        feature: tc["Feature ID"], module: tc.Module, testCaseId: f.testCaseId, requirements: tc["Requirement IDs"], severity: tc.Severity, priority: tc.Priority,
        classification: f.category, confidence: f.confidence, reason: f.reason, firstSeen: now, occurrences: 0, runs: [], projects: [],
      };
      index.defects.push(d);
    }
    if (!d.runs.includes(runRecord.runId)) { d.runs.push(runRecord.runId); d.occurrences++; }
    d.status = "Open";
    d.projects = [...new Set([...d.projects, f.project])];
    Object.assign(d, {
      lastSeen: now, environment: `${runRecord.environment} (${runRecord.baseUrl}, ${runRecord.apiUrl})`, branch: runRecord.branch, commit: runRecord.commit,
      pipelineRun: runRecord.ci?.runUrl || null, uncommittedChanges: runRecord.uncommittedChanges, preconditions: tc.Preconditions || [], steps: tc.Steps || [],
      expected: tc["Expected Result"], actual: redact((r?.error || "").split("\n").slice(0, 20).join("\n")), evidence: f.evidence, script: r?.file,
      failedAt: f.failedAt, failedStep: f.failedStep, attempts: f.attempts || [], ai: f.ai || null,
      reportFile: rel(p("defects", "defect-reports", `${d.id}.md`)),
    });
    writeText(p("defects", "defect-reports", `${d.id}.md`), defectMarkdown(d));
    f.defectId = d.id;
    tc["Defect ID"] = [...new Set([...(tc["Defect ID"] ? tc["Defect ID"].split(", ") : []), d.id])].join(", ");
  }

  // Defects whose test case passed in this run are marked for verification (not closed automatically).
  for (const d of index.defects) {
    const tc = byId.get(d.testCaseId);
    if (d.status === "Open" && tc?._inScope && tc["Execution Status"] === "Passed" && !d.runs.includes(runRecord.runId)) {
      d.status = "Not reproduced - verify and close";
    }
  }
  index.updatedAt = new Date().toISOString();
  writeJson(p("defects", "defects-index.json"), index);

  const analysis = { runId: runRecord.runId, generatedAt: new Date().toISOString(), failures, ai: { status: ai.status, model: ai.model, reason: ai.reason, policy: ai.policy },
    byCategory: Object.fromEntries(CATEGORIES.map((c) => [c, failures.filter((f) => f.category === c).length])),
    openDefects: index.defects.filter((d) => d.status === "Open"), caseResults };
  writeJson(p("reports", "json", `failure-analysis-${runRecord.runId}.json`), { ...analysis, caseResults: undefined });
  const real = failures.filter((f) => f.category !== "Intermittent Failure");
  log[real.length ? "warn" : "ok"](`${real.length} failure(s), ${failures.length - real.length} flaky; ${analysis.openDefects.length} open defect(s); AI: ${ai.status}`);
  for (const f of real) log.info(`${f.testCaseId} [${f.project}] -> ${f.category} (${f.confidence})${f.defectId ? ` ${f.defectId}` : ""}`);
  return analysis;
}

export function latestRun() {
  const f = p("reports", "json", "run-latest.json");
  if (!fs.existsSync(f)) throw new Error("No run found. Run tests first (e.g. npm run run-feature-tests).");
  return readJson(f);
}
