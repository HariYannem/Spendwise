// Phase 10: release readiness. Metrics come from case-level results of a run; every gate is evaluated
// and shown. The agent recommends; it never approves, merges or deploys.
import { log, p, readJson, writeJson, writeText } from "./util.mjs";

const pct = (a, b) => (b ? Math.round((a / b) * 1000) / 10 : null);

export function computeMetrics(runRecord, analysis, feature = "TAG") {
  const features = runRecord.features?.length ? runRecord.features : [feature];
  const specs = features.map((f) => readJson(p("knowledge-base", "requirements", `${f}.json`), { featureId: f, requirements: [] }));
  const allReqs = specs.flatMap((s) => s.requirements.map((r) => r.id));
  const scoped = analysis.caseResults.filter((c) => c._inScope);
  const count = (fn) => scoped.filter(fn).length;
  const is = (s) => (c) => c["Execution Status"] === s;
  const passed = count(is("Passed"));
  const failed = count(is("Failed"));
  const executedCases = scoped.filter((c) => ["Passed", "Failed"].includes(c["Execution Status"]));
  const executedReqs = new Set(executedCases.flatMap((c) => c["Requirement IDs"]));
  const traced = analysis.caseResults.filter((c) => !c._untraced);
  const regressionCases = scoped.filter((c) => c.Tags.includes("@regression") && !c._untraced);
  const featureCoverage = specs.map((s) => ({ featureId: s.featureId, executed: executedCases.some((c) => c["Feature ID"] === s.featureId) }));
  const executions = runRecord.results;
  const failedCases = scoped.filter(is("Failed"));
  return {
    totalCases: analysis.caseResults.length,
    inScope: scoped.length,
    executed: passed + failed,
    passed,
    failed,
    blocked: count(is("Blocked")),
    skipped: count(is("Skipped")),
    notRun: count(is("Not Run")),
    blockedOrNotRun: count((c) => ["Blocked", "Not Run", "Skipped"].includes(c["Execution Status"])),
    flaky: count((c) => c._flaky),
    passRate: pct(passed, passed + failed),
    failRate: pct(failed, passed + failed),
    smokeFailed: count((c) => c.Tags.includes("@smoke") && c["Execution Status"] === "Failed"),
    criticalFailed: count((c) => (c.Tags.includes("@critical") || c.Severity === "Critical") && c["Execution Status"] === "Failed"),
    regressionFailed: count((c) => c.Tags.includes("@regression") && c["Execution Status"] === "Failed"),
    criticalRegressionFailed: count((c) => c.Tags.includes("@regression") && (c.Tags.includes("@critical") || c.Severity === "Critical") && c["Execution Status"] === "Failed"),
    openCriticalDefects: analysis.openDefects.filter((d) => d.severity === "Critical").length,
    openHighDefects: analysis.openDefects.filter((d) => d.severity === "High").length,
    openCriticalHighDefects: analysis.openDefects.filter((d) => ["Critical", "High"].includes(d.severity)).length,
    openDefects: analysis.openDefects.length,
    requirementCoverage: pct(allReqs.filter((r) => executedReqs.has(r)).length, allReqs.length),
    uncoveredRequirements: allReqs.filter((r) => !executedReqs.has(r)),
    featureCoverage: pct(featureCoverage.filter((f) => f.executed).length, featureCoverage.length),
    automationCoverage: pct(traced.filter((c) => c["Automation Status"] === "Automated").length, traced.length),
    regressionCoverage: pct(regressionCases.filter((c) => ["Passed", "Failed"].includes(c["Execution Status"])).length, regressionCases.length),
    severityOfFailures: Object.fromEntries(["Critical", "High", "Medium", "Low"].map((s) => [s, failedCases.filter((c) => c.Severity === s).length])),
    environmentHealthy: !!runRecord.health?.healthy,
    automationValid: runRecord.validation ? runRecord.validation.status !== "FAILED" : true,
    buildCommitted: !runRecord.uncommittedChanges,
    executions: {
      total: executions.length,
      passed: executions.filter((r) => r.status === "Passed").length,
      failed: executions.filter((r) => r.status === "Failed").length,
      skipped: executions.filter((r) => r.status === "Skipped").length,
      retried: executions.filter((r) => r.retries > 0).length,
      durationMs: executions.reduce((s, r) => s + r.durationMs, 0),
    },
    wallClockMs: runRecord.finishedAt && runRecord.startedAt ? new Date(runRecord.finishedAt) - new Date(runRecord.startedAt) : null,
    byCategory: analysis.byCategory,
  };
}

const OPS = { "==": (a, b) => a === b, ">=": (a, b) => a !== null && a >= b, "<=": (a, b) => a !== null && a <= b };

/** READY / NOT READY / REQUIRES MANUAL REVIEW, plus the CI outcome PASS / FAIL / BLOCKED / REQUIRES REVIEW. */
export function releaseReadiness(runRecord, analysis, metrics) {
  log.step("Evaluating quality gates");
  const { gates } = readJson(p("config", "quality-gates.json"));
  const results = gates.map((g) => {
    const actual = metrics[g.metric];
    return { ...g, actual, passed: OPS[g.operator](actual, g.threshold) };
  });
  const blockingFailed = results.filter((g) => g.level === "blocking" && !g.passed);
  const reviewFailed = results.filter((g) => g.level === "review" && !g.passed);
  const decision = blockingFailed.length ? "NOT READY" : reviewFailed.length ? "REQUIRES MANUAL REVIEW" : "READY";
  // Nothing could be judged (environment down, automation invalid, nothing executed): BLOCKED, not FAIL.
  const blocked = !metrics.environmentHealthy || !metrics.automationValid || !!runRecord.blockedReason || metrics.executed === 0;
  const productFailure = metrics.failed > 0 || metrics.openCriticalHighDefects > 0;
  const outcome = blocked && !productFailure ? "BLOCKED" : decision === "NOT READY" ? "FAIL" : decision === "REQUIRES MANUAL REVIEW" ? "REQUIRES REVIEW" : "PASS";

  const reasons = [
    ...blockingFailed.map((g) => `Blocking gate ${g.id} failed: ${g.name} (actual ${g.actual ?? "n/a"}, needs ${g.operator} ${g.threshold})`),
    ...reviewFailed.map((g) => `Review gate ${g.id} failed: ${g.name} (actual ${g.actual ?? "n/a"}, needs ${g.operator} ${g.threshold})`),
  ];
  if (runRecord.mode && !["all", "feature", "regression", "ci"].includes(runRecord.mode)) reasons.push(`Scope note: this decision covers a "${runRecord.mode}" run only.`);
  const risks = [];
  if (metrics.failed) risks.push(`${metrics.failed} failing test case(s).`);
  if (metrics.blockedOrNotRun) risks.push(`${metrics.blockedOrNotRun} test case(s) blocked, skipped or not run in scope: their behaviour is unverified.`);
  if (metrics.uncoveredRequirements.length) risks.push(`Requirements without an executed test: ${metrics.uncoveredRequirements.join(", ")}.`);
  if (runRecord.coverageGaps?.length) risks.push(`Changed modules without requirement specs (not covered by generated tests): ${runRecord.coverageGaps.length}.`);
  if (!metrics.environmentHealthy) risks.push("Environment was unhealthy: results do not reflect product quality.");
  if (runRecord.validation?.quarantine?.length) risks.push(`${runRecord.validation.quarantine.length} generated test file(s) quarantined by validation.`);
  if (runRecord.uncommittedChanges) risks.push(`Tested build includes ${runRecord.uncommittedChanges} uncommitted change(s); re-run on the committed build before release.`);

  const remediation = [];
  if (!metrics.environmentHealthy) remediation.push("Fix the test environment (see Environment checks) and re-run the pipeline.");
  if (!metrics.automationValid) remediation.push("Fix the automation validation errors (type errors / discovery) listed in the report.");
  if (metrics.smokeFailed || metrics.criticalFailed) remediation.push("Fix the failing smoke/critical tests first; they gate everything else.");
  if (metrics.regressionFailed) remediation.push("A regression failed: compare with the base branch run and fix before merging.");
  if (metrics.openCriticalHighDefects) remediation.push("Resolve the open Critical/High defects (defects/defect-reports).");
  if (metrics.flaky) remediation.push("Stabilise flaky tests (retry history is in the report).");
  if (reviewFailed.length && !blockingFailed.length) remediation.push("A reviewer must look at the review-level gates before release.");

  const out = {
    runId: runRecord.runId, evaluatedAt: new Date().toISOString(), decision, outcome, reasons, gates: results, metrics, risks, remediation,
    finalRecommendation: { READY: "READY FOR RELEASE", "NOT READY": "NOT READY FOR RELEASE", "REQUIRES MANUAL REVIEW": "REQUIRES MANUAL REVIEW" }[decision],
    note: "Recommendation only. The QA agent does not merge, approve or deploy; a release owner must sign off.",
  };
  writeJson(p("reports", "json", `release-readiness-${runRecord.runId}.json`), out);
  writeJson(p("reports", "json", "release-readiness-latest.json"), out);
  writeText(p("reports", "json", "release-readiness-latest.md"), [
    `# Quality gates: ${outcome} · ${out.finalRecommendation}`, ``, `Run ${runRecord.runId} (${runRecord.mode}, ${runRecord.environment}, ${runRecord.branch} @ ${runRecord.commit})`, ``,
    `| Gate | Level | Actual | Required | Result |`, `|---|---|---|---|---|`,
    ...results.map((g) => `| ${g.id} ${g.name} | ${g.level} | ${g.actual ?? "n/a"} | ${g.operator} ${g.threshold} | ${g.passed ? "PASS" : "FAIL"} |`),
    ``, ...(reasons.length ? [`## Reasons`, ...reasons.map((r) => `- ${r}`), ``] : []),
    ...(risks.length ? [`## Risks`, ...risks.map((r) => `- ${r}`), ``] : []),
    ...(remediation.length ? [`## Remediation`, ...remediation.map((r) => `- ${r}`), ``] : []), `_${out.note}_`, ``,
  ].join("\n"));
  log[outcome === "PASS" ? "ok" : "warn"](`Quality gates: ${outcome} (${out.finalRecommendation})`);
  for (const r of reasons) log.info(r);
  return out;
}
