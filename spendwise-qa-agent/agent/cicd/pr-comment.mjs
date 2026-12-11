// Render the PR summary comment from qa-result.json. Dependency-free on purpose: the trusted
// "report" workflow runs this file from the default branch against a qa-result.json produced by
// (possibly untrusted) PR code, so every value is validated and sanitised, and links are taken from
// the trusted workflow context, never from the JSON.
//
//   node agent/cicd/pr-comment.mjs <qa-result.json> [--run-url <url>] [--report-url <url>] [--expect-sha <sha>]
import fs from "node:fs";
import path from "node:path";

export const MARKER = "<!-- spendwise-ai-qa -->";
const OUTCOMES = ["PASS", "FAIL", "BLOCKED", "REQUIRES REVIEW"];
const RECOMMENDATIONS = ["READY FOR RELEASE", "NOT READY FOR RELEASE", "REQUIRES MANUAL REVIEW"];
const ICON = { PASS: "✅", FAIL: "❌", BLOCKED: "⛔", "REQUIRES REVIEW": "⚠️" };

/** Plain text, one line, no markup, no @-mentions, bounded length. */
export function clean(value, max = 160) {
  if (value === null || value === undefined) return "–";
  return String(value)
    .replace(/[\u0000-\u001f\u007f]+/g, " ")
    .replace(/[<>`|*_[\]\\#~]/g, (c) => `\\${c}`)
    .replace(/@(?=\w)/g, "@​")
    .replace(/(sk-ant-[\w-]{6})[\w-]+/g, "$1…")
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, max) || "–";
}
const int = (v) => (Number.isInteger(v) && v >= 0 ? v : null);
const num = (v) => (typeof v === "number" && Number.isFinite(v) ? v : null);
const safeUrl = (u) => (typeof u === "string" && /^https:\/\/github\.com\/[\w.-]+\/[\w.-]+\/(actions\/runs\/\d+|pull\/\d+)[\w/#?=&.-]*$/.test(u) ? u : null);
const sha = (s) => (typeof s === "string" && /^[0-9a-f]{7,40}$/i.test(s) ? s.toLowerCase() : null);

/** Shape check. Returns the list of problems (empty = valid). */
export function validateResult(r) {
  const problems = [];
  if (!r || typeof r !== "object") return ["not an object"];
  if (r.schemaVersion !== 1) problems.push("unsupported schemaVersion");
  if (!r.gate || !OUTCOMES.includes(r.gate.outcome)) problems.push("gate.outcome missing or invalid");
  if (r.gate && !RECOMMENDATIONS.includes(r.gate.finalRecommendation)) problems.push("gate.finalRecommendation invalid");
  if (!r.trace || (r.trace.commitSha && !sha(r.trace.commitSha))) problems.push("trace.commitSha invalid");
  const m = r.execution?.metrics;
  if (m) for (const k of ["passed", "failed", "blocked", "skipped", "notRun", "inScope"]) if (int(m[k]) === null) problems.push(`execution.metrics.${k} invalid`);
  return problems;
}

export function renderPrComment(r, { runUrl, reportUrl } = {}) {
  const problems = validateResult(r);
  if (problems.length) {
    return [MARKER, "## SPENDWISE AUTONOMOUS QA REPORT", "", `⛔ The QA result could not be validated (${problems.map((x) => clean(x, 60)).join("; ")}). No results are shown.`, "",
      runUrl && safeUrl(runUrl) ? `Pipeline Execution Link: ${safeUrl(runUrl)}` : ""].join("\n");
  }
  const t = r.trace || {};
  const m = r.execution?.metrics || null;
  const fa = r.featureAnalysis || {};
  const g = r.gate;
  const feats = (types) => (fa.features || []).filter((f) => types.includes(f.changeType)).map((f) => `${clean(f.id, 12)} (${clean(f.name, 90)})`);
  const newF = feats(["NEW FEATURE"]);
  const modF = feats(["MODIFIED FEATURE", "BUG FIX", "REFACTORING"]);
  const defects = r.failureAnalysis?.openDefects || [];
  const sev = (s) => defects.filter((d) => d.severity === s).length;
  const regPhases = (r.execution?.phases || []).filter((ph) => /regression/i.test(ph.name || ""));
  const regExecuted = regPhases.filter((ph) => ph.status === "Executed");
  const regFailed = regExecuted.reduce((s, ph) => s + (int(ph.failed) || 0), 0);
  const regSkip = (r.execution?.skippedPhases || []).find((ph) => /regression|D\.\.H/i.test(`${ph.name} ${ph.description}`));
  const regression = !regPhases.length ? `Not run in this pipeline (${clean(regSkip?.reason || "no regression cases in scope", 100)})`
    : !regExecuted.length ? `Not executed (${clean(regPhases[0].reason || regPhases[0].status, 80)})`
      : `${regFailed ? `❌ ${regFailed} failing execution(s)` : "✅ No failures"} · ${regExecuted.map((ph) => clean(ph.name, 30)).join(", ")} · scope ${clean(r.execution.scope, 20)}`;
  const run = safeUrl(runUrl) || safeUrl(t.ciRunUrl);
  const report = safeUrl(reportUrl) || run;
  const ex = m ? (k) => (int(m[k]) ?? "–") : () => "not executed";
  const failures = (r.failureAnalysis?.failures || []).filter((f) => f.ruleCategory !== "Intermittent Failure").slice(0, 8);

  const lines = [
    MARKER,
    `## SPENDWISE AUTONOMOUS QA REPORT ${ICON[g.outcome] || ""} ${g.outcome}`,
    "",
    `**Build:** ${clean(t.ciRunId ? `#${r.trace.ciRunId}${t.ciRunAttempt ? ` (attempt ${clean(t.ciRunAttempt, 4)})` : ""}` : "local run", 40)}  `,
    `**Commit:** \`${sha(t.commitSha)?.slice(0, 12) || "unknown"}\` on ${clean(t.branch, 80)}${t.prId ? ` · PR #${int(Number(t.prId)) ?? "?"}` : ""} · event ${clean(t.event, 20)}  `,
    `**Environment:** ${clean(r.input?.environment, 20)}${r.execution ? ` · ${r.execution.environmentHealthy ? "healthy" : "**unhealthy**"} · projects ${(r.execution.projects || []).map((x) => clean(x, 12)).join(", ")}` : ""}`,
    "",
    `**New Features:** ${newF.length ? newF.join(", ") : "None detected"}  `,
    `**Modified Features:** ${modF.length ? modF.join(", ") : "None detected"}  `,
    `**Risk:** ${clean(fa.riskLevel, 12)} · ${int(fa.changedFiles) ?? "–"} changed file(s)`,
    "",
    "| Total Tests | Passed | Failed | Blocked | Skipped | Not Run | Pass Rate |",
    "|---:|---:|---:|---:|---:|---:|---:|",
    `| ${ex("inScope")} | ${ex("passed")} | ${ex("failed")} | ${ex("blocked")} | ${ex("skipped")} | ${ex("notRun")} | ${m && num(m.passRate) !== null ? `${m.passRate}%` : "n/a"} |`,
    "",
    `**Critical Defects:** ${sev("Critical")} · **High-Severity Defects:** ${sev("High")}  `,
    `**Regression Status:** ${regression}  `,
    ...(m && int(m.flaky) ? [`**Flaky:** ${m.flaky} test case(s) passed only on retry (attempts are in the report)  `] : []),
    "",
    `### QA Recommendation: ${g.finalRecommendation}`,
    ...(g.reasons || []).slice(0, 8).map((x) => `- ${clean(x, 220)}`),
    ...(r.execution?.blockedReason ? [`- ⛔ ${clean(r.execution.blockedReason, 300)}`] : []),
    ...(r.automation?.validation && r.automation.validation.status !== "PASSED" ? [`- Automation validation: **${clean(r.automation.validation.status, 20)}**${(r.automation.validation.quarantine || []).length ? ` (${r.automation.validation.quarantine.length} generated file(s) quarantined, not executed)` : ""}`] : []),
  ];
  if (failures.length) {
    lines.push("", "<details><summary>Failures (evidence first, AI hypothesis marked)</summary>", "", "| Test case | Project | Classification | Evidence | AI hypothesis |", "|---|---|---|---|---|");
    for (const f of failures) {
      lines.push(`| ${clean(f.testCaseId, 40)} | ${clean(f.project, 12)} | ${clean(f.classification, 30)} (${clean(f.confidence, 8)}) | ${clean(f.actual, 140)} | ${f.aiHypothesis ? clean(f.aiHypothesis.rootCause, 140) : "–"} |`);
    }
    lines.push("", "</details>");
  }
  const tcPending = (r.testCases || []).filter((x) => x.review?.status === "PENDING REVIEW");
  if (tcPending.length) {
    lines.push("", `**Generated test cases pending review:** ${tcPending.map((x) => `${clean(x.featureId, 12)} (+${(x.added || []).length} new, ${(x.changed || []).length} changed, ${(x.removed || []).length} removed)`).join(", ")}. They were not committed.`);
  }
  if (r.failureAnalysis?.ai) lines.push("", `_AI analysis: ${clean(r.failureAnalysis.ai.status, 20)}${r.failureAnalysis.ai.model ? ` (${clean(r.failureAnalysis.ai.model, 40)})` : ""}. Rule-based classification is always applied; AI output is a hypothesis, not evidence._`);
  if (r.execution?.validationCanary) lines.push("", "_This run includes the CI validation canaries (TC-CANARY-REG-001, TC-CANARY-UI-001): tests designed to fail, to prove failure handling._");
  lines.push(
    "",
    `**Detailed Report:** ${report ? `${report} (artifact \`spendwise-qa-report\`)` : "spendwise-qa-agent/reports/html/index.html"}  `,
    `**Pipeline Execution Link:** ${run || "local run (no pipeline)"}`,
    "",
    `<sub>Generated ${clean(r.generatedAt, 30)} for commit ${sha(t.commitSha) || "unknown"}. Recommendation only: this pipeline never merges, approves or deploys.</sub>`,
  );
  return lines.join("\n");
}

function main() {
  const argv = process.argv.slice(2);
  const file = argv.find((a) => !a.startsWith("--") && !/^--/.test(argv[argv.indexOf(a) - 1] || ""));
  const opt = (name) => { const i = argv.indexOf(`--${name}`); return i >= 0 ? argv[i + 1] : undefined; };
  if (!file) { console.error("usage: pr-comment.mjs <qa-result.json> [--run-url u] [--report-url u] [--expect-sha sha]"); process.exit(2); }
  const raw = fs.readFileSync(file, "utf8");
  if (raw.length > 5_000_000) { console.error("qa-result.json too large"); process.exit(2); }
  let r;
  try { r = JSON.parse(raw); } catch { r = null; }
  const expect = sha(opt("expect-sha"));
  if (expect && r?.trace?.commitSha && sha(r.trace.commitSha) !== expect) {
    console.error(`Stale result: qa-result.json is for ${sha(r.trace.commitSha)}, expected ${expect}. Not posting.`);
    process.exit(3);
  }
  process.stdout.write(`${renderPrComment(r, { runUrl: opt("run-url"), reportUrl: opt("report-url") })}\n`);
}

if (process.argv[1] && path.resolve(process.argv[1]) === path.resolve(new URL(import.meta.url).pathname)) main();
