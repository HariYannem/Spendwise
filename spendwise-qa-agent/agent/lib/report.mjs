// Phase 9: execution reports. One self-contained HTML report (inline SVG charts, no external assets),
// plus JSON, CSV, JUnit (written by Playwright) and Allure. Also updates the Feature -> Requirement ->
// Test Case -> Script -> Result -> Defect mapping in the knowledge base.
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { MODULES } from "./discover.mjs";
import { CI_LABEL } from "./analyze.mjs";
import { TC_COLUMNS } from "./generate-tests.mjs";
import { AGENT_ROOT, log, p, readJson, rel, toCsv, writeJson, writeText } from "./util.mjs";

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const moduleName = (m) => (MODULES.find((x) => x.id === m)?.name || m).replace(/\s*\(.*\)$/, "");

// Status colours (fixed, never reused for series) - always shown with a text label.
const STATUS_COLOR = { Passed: "var(--good)", Failed: "var(--critical)", Blocked: "var(--serious)", Skipped: "var(--warning)", "Not Run": "var(--neutral)" };
const STATUS_ICON = { Passed: "✔", Failed: "✖", Blocked: "■", Skipped: "▷", "Not Run": "○" };
const STATUSES = ["Passed", "Failed", "Blocked", "Skipped", "Not Run"];

/** Horizontal bars, one per row; label and value are always printed as text. */
function hBars(rows, { width = 460, color = () => "var(--series-1)", unit = "" } = {}) {
  const max = Math.max(1, ...rows.map((r) => r.value));
  const rowH = 30;
  const labelW = 150;
  const plotW = width - labelW - 60;
  const h = rows.length * rowH + 4;
  return `<svg class="chart" viewBox="0 0 ${width} ${h}" role="img" aria-label="${esc(rows.map((r) => `${r.label}: ${r.value}${unit}`).join(", "))}">
${rows.map((r, i) => {
    const y = i * rowH + 6;
    const w = r.value ? Math.max(4, (r.value / max) * plotW) : 0;
    return `<g class="mark" data-tip="${esc(`${r.label}: ${r.value}${unit}`)}">
  <rect x="0" y="${y - 4}" width="${width}" height="${rowH}" fill="transparent"/>
  <text x="${labelW - 8}" y="${y + 13}" text-anchor="end" class="axis-label">${esc(r.label)}</text>
  ${w ? `<rect x="${labelW}" y="${y}" width="${w}" height="18" rx="4" fill="${color(r)}"/>` : ""}
  <text x="${labelW + w + 6}" y="${y + 13}" class="value-label">${r.value}${unit}</text></g>`;
  }).join("\n")}
<line x1="${labelW}" x2="${labelW}" y1="0" y2="${h}" class="baseline"/></svg>`;
}

/** Stacked horizontal bars per module (status segments with 2px surface gaps) + legend. */
function stackedModules(rows, width = 560) {
  const rowH = 30;
  const labelW = 170;
  const plotW = width - labelW - 40;
  const max = Math.max(1, ...rows.map((r) => STATUSES.reduce((s, k) => s + r[k], 0)));
  const h = rows.length * rowH + 4;
  const bars = rows.map((r, i) => {
    const y = i * rowH + 6;
    let x = labelW;
    const total = STATUSES.reduce((s, k) => s + r[k], 0);
    const segs = STATUSES.filter((k) => r[k]).map((k) => {
      const w = (r[k] / max) * plotW;
      const seg = `<rect class="mark" x="${x}" y="${y}" width="${Math.max(2, w - 2)}" height="18" rx="3" fill="${STATUS_COLOR[k]}" data-tip="${esc(`${r.label} – ${k}: ${r[k]}`)}"/>`;
      x += w;
      return seg;
    }).join("");
    return `<text x="${labelW - 8}" y="${y + 13}" text-anchor="end" class="axis-label">${esc(r.label)}</text>${segs}<text x="${x + 4}" y="${y + 13}" class="value-label">${total}</text>`;
  }).join("\n");
  return `<div class="legend">${STATUSES.map((k) => `<span><i style="background:${STATUS_COLOR[k]}"></i>${STATUS_ICON[k]} ${k}</span>`).join("")}</div>
<svg class="chart" viewBox="0 0 ${width} ${h}" role="img" aria-label="Results by module">${bars}<line x1="${labelW}" x2="${labelW}" y1="0" y2="${h}" class="baseline"/></svg>`;
}

/** Pass-rate trend line (single series, one axis 0-100%). */
function trend(history, width = 560, height = 200) {
  const pts = history.filter((r) => r.passRate !== null && r.passRate !== undefined);
  if (pts.length < 2) return `<p class="muted">The trend appears after two or more runs with executed tests (${pts.length} so far).</p>`;
  const pad = { l: 40, r: 16, t: 12, b: 28 };
  const x = (i) => pad.l + (i / (pts.length - 1)) * (width - pad.l - pad.r);
  const y = (v) => pad.t + (1 - v / 100) * (height - pad.t - pad.b);
  const grid = [0, 50, 100].map((v) => `<line x1="${pad.l}" x2="${width - pad.r}" y1="${y(v)}" y2="${y(v)}" class="grid"/><text x="${pad.l - 6}" y="${y(v) + 4}" text-anchor="end" class="axis-label">${v}%</text>`).join("");
  const line = pts.map((r, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(r.passRate).toFixed(1)}`).join(" ");
  const dots = pts.map((r, i) => `<g class="mark" data-tip="${esc(`${r.runId}\nPass rate ${r.passRate}% (${r.passed} passed / ${r.failed} failed)`)}"><circle cx="${x(i)}" cy="${y(r.passRate)}" r="10" fill="transparent"/><circle cx="${x(i)}" cy="${y(r.passRate)}" r="4" fill="var(--series-1)" stroke="var(--surface)" stroke-width="2"/></g>`).join("");
  const first = pts[0].runId.slice(0, 16).replace("_", " ");
  const last = pts[pts.length - 1].runId.slice(0, 16).replace("_", " ");
  return `<svg class="chart" viewBox="0 0 ${width} ${height}" role="img" aria-label="Pass rate over the last ${pts.length} runs">${grid}
<path d="${line}" fill="none" stroke="var(--series-1)" stroke-width="2"/>${dots}
<text x="${pad.l}" y="${height - 6}" class="axis-label">${esc(first)}</text><text x="${width - pad.r}" y="${height - 6}" text-anchor="end" class="axis-label">${esc(last)}</text></svg>`;
}

const badge = (s) => `<span class="badge" style="--c:${STATUS_COLOR[s] || "var(--neutral)"}">${STATUS_ICON[s] || ""} ${esc(s)}</span>`;
const evidenceLinks = (list) => (list || []).map((e) => `<a href="../../${esc(path.relative("spendwise-qa-agent", e))}">${esc(path.basename(e))}</a>`).join("<br>");
const fmtMs = (ms) => (ms === null || ms === undefined ? "n/a" : ms >= 60000 ? `${Math.floor(ms / 60000)}m ${Math.round((ms % 60000) / 1000)}s` : `${(ms / 1000).toFixed(1)}s`);
const OUTCOME_COLOR = { PASS: "var(--good)", FAIL: "var(--critical)", BLOCKED: "var(--serious)", "REQUIRES REVIEW": "var(--warning)" };

function html({ runRecord, analysis, metrics, readiness, history, specs, context }) {
  const ci = runRecord.ci || {};
  const impact = context?.impact;
  const cases = analysis.caseResults;
  const scoped = cases.filter((c) => c._inScope);
  const statusRows = STATUSES.map((s) => ({ label: s, value: scoped.filter((c) => c["Execution Status"] === s).length, s }));
  const sevRows = ["Critical", "High", "Medium", "Low"].map((s) => ({ label: s, value: metrics.severityOfFailures[s] }));
  const modules = [...new Set(scoped.map((c) => c.Module))];
  const moduleRows = modules.map((m) => ({ label: moduleName(m), ...Object.fromEntries(STATUSES.map((s) => [s, scoped.filter((c) => c.Module === m && c["Execution Status"] === s).length])) }));
  const featureRows = [...new Set(scoped.map((c) => c["Feature ID"]))].map((f) => ({ label: f, ...Object.fromEntries(STATUSES.map((s) => [s, scoped.filter((c) => c["Feature ID"] === f && c["Execution Status"] === s).length])) }));
  const realFailures = analysis.failures.filter((f) => f.category !== "Intermittent Failure");
  const infra = realFailures.filter((f) => ["Environment Issue", "Test Data Issue"].includes(f.category));
  const allReqs = specs.flatMap((s) => s.requirements.map((r) => ({ ...r, featureId: s.featureId })));
  const reqRows = allReqs.map((r) => {
    const rc = scoped.filter((c) => c["Requirement IDs"].includes(r.id));
    const st = rc.some((c) => c["Execution Status"] === "Failed") ? "Failed" : rc.some((c) => c["Execution Status"] === "Passed") ? "Passed" : rc.some((c) => c["Execution Status"] === "Blocked") ? "Blocked" : "Not Run";
    return { r, rc, st };
  });
  const tile = (label, value, sub = "", cls = "") => `<div class="tile ${cls}"><div class="tile-label">${label}</div><div class="tile-value">${value}</div>${sub ? `<div class="tile-sub">${sub}</div>` : ""}</div>`;
  const kv = (pairs) => `<table class="kv">${pairs.map(([k, v]) => `<tr><th>${esc(k)}</th><td>${v}</td></tr>`).join("")}</table>`;
  const link = (url, text) => (url ? `<a href="${esc(url)}">${esc(text || url)}</a>` : "–");
  const overall = readiness.outcome;
  const newF = impact?.features.filter((f) => f.changeType === "NEW FEATURE") || [];
  const modF = impact?.features.filter((f) => ["MODIFIED FEATURE", "BUG FIX", "REFACTORING"].includes(f.changeType)) || [];

  return `<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Spendwise Autonomous QA Execution Report – ${esc(runRecord.runId)}</title>
<style>
.viz-root{color-scheme:light;--surface:#ffffff;--page:#f9f9f9;--ink:#191919;--ink-2:#666666;--grid:#e7e7e7;--series-1:#257de0;
 --good:#0aac23;--warning:#fbb315;--serious:#f18a59;--critical:#dc3c3d;--neutral:#9c9c9c;--border:#e7e7e7}
@media (prefers-color-scheme: dark){.viz-root{color-scheme:dark;--surface:#191919;--page:#0b0b0b;--ink:#efefef;--ink-2:#9c9c9c;--grid:#303030;--series-1:#338ced;--neutral:#6b6b6b;--border:#303030}}
*{box-sizing:border-box}body{margin:0}
.viz-root{font:14px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;background:var(--page);color:var(--ink);padding:24px;max-width:1280px;margin:0 auto}
h1{font-size:22px;margin:0 0 4px}h2{font-size:17px;margin:32px 0 10px;padding-top:8px;border-top:1px solid var(--border)}h3{font-size:14px;margin:14px 0 6px}.muted{color:var(--ink-2)}
.card{background:var(--surface);border:1px solid var(--border);border-radius:10px;padding:16px}
.grid2{display:grid;grid-template-columns:repeat(auto-fit,minmax(420px,1fr));gap:16px}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(125px,1fr));gap:12px;margin-top:12px}
.tile{background:var(--surface);border:1px solid var(--border);border-radius:10px;padding:12px}
.tile-label{color:var(--ink-2);font-size:12px}.tile-value{font-size:26px;font-weight:700}.tile-sub{color:var(--ink-2);font-size:12px}.hero .tile-value{font-size:34px}
.outcome{display:inline-block;margin-top:10px;padding:6px 12px;border-radius:8px;border:2px solid var(--c);font-weight:700}
.badge{display:inline-flex;gap:4px;align-items:center;padding:1px 8px;border-radius:999px;border:1px solid var(--c);white-space:nowrap;font-size:12px}
.tag{display:inline-block;font-size:11px;padding:0 6px;border-radius:4px;border:1px solid var(--border);color:var(--ink-2);margin-right:4px}
.hyp{border-left:3px solid var(--warning);padding-left:8px}.evi{border-left:3px solid var(--series-1);padding-left:8px}
table{width:100%;border-collapse:collapse;background:var(--surface);font-size:13px}th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--border);vertical-align:top}
th{color:var(--ink-2);font-weight:600;position:sticky;top:0;background:var(--surface)}
table.kv th{width:200px;position:static}
pre{white-space:pre-wrap;word-break:break-word;font-size:12px;margin:4px 0;max-height:220px;overflow:auto;background:var(--page);padding:6px;border-radius:6px}
.chart{width:100%;height:auto;display:block}.axis-label{fill:var(--ink-2);font-size:12px}.value-label{fill:var(--ink);font-size:12px;font-weight:600}
.grid{stroke:var(--grid);stroke-width:1}.baseline{stroke:var(--grid);stroke-width:1}
.legend{display:flex;gap:14px;flex-wrap:wrap;color:var(--ink-2);font-size:12px;margin-bottom:6px}.legend i{display:inline-block;width:10px;height:10px;border-radius:3px;margin-right:5px;vertical-align:-1px}
#tip{position:fixed;pointer-events:none;background:var(--ink);color:var(--surface);padding:6px 8px;border-radius:6px;font-size:12px;white-space:pre;display:none;z-index:9}
.filters{display:flex;gap:8px;margin-bottom:8px;align-items:center}select,input{font:inherit;padding:4px 6px;border:1px solid var(--border);border-radius:6px;background:var(--surface);color:var(--ink)}
.scroll{max-height:640px;overflow:auto;border:1px solid var(--border);border-radius:10px}
a{color:var(--series-1)}
</style></head>
<body><div class="viz-root">
<div id="tip" role="tooltip"></div>
<h1>Spendwise Autonomous QA Execution Report</h1>
<div class="muted">${esc(runRecord.runId)}${runRecord.validationCanary ? ' · <b>validation canary enabled (a deliberately failing test is included)</b>' : ""}</div>
<div class="outcome" style="--c:${OUTCOME_COLOR[overall]}">Quality gate: ${esc(overall)} · ${esc(readiness.finalRecommendation)}</div>
${runRecord.blockedReason ? `<div class="card" style="margin-top:12px;border-color:var(--serious)"><b>■ Blocked / infrastructure issue:</b> ${esc(runRecord.blockedReason)}</div>` : ""}

<h2>1. Execution information</h2>
${kv([
    ["Application", "Spendwise"], ["Build number", esc(ci.buildNumber || "local")], ["Commit SHA", `<code>${esc(runRecord.commitFull || runRecord.commit)}</code>`],
    ["Branch", esc(runRecord.branch)], ["Pull request", ci.prId ? link(ci.prUrl, `#${ci.prId}`) : "–"], ["Event", esc(runRecord.event || runRecord.mode)],
    ["Environment", `${esc(runRecord.environment)} (${esc(runRecord.baseUrl)})`], ["Execution date", esc(runRecord.startedAt)],
    ["Execution duration", `${fmtMs(metrics.wallClockMs)} wall clock · ${fmtMs(metrics.executions.durationMs)} total test time`],
    ["Pipeline run ID", ci.runId ? link(ci.runUrl, ci.runId) : "local run"], ["Browsers / projects", esc(runRecord.projects.join(", "))],
    ["Uncommitted changes in tested tree", esc(runRecord.uncommittedChanges)],
  ])}

<h2>2. Executive summary</h2>
<div class="tiles">
${tile("Pass percentage", metrics.passRate === null ? "n/a" : `${metrics.passRate}%`, "passed ÷ (passed + failed)", "hero")}
${tile("Fail percentage", metrics.failRate === null ? "n/a" : `${metrics.failRate}%`)}
${tile("Total test cases", metrics.inScope, `in scope (${metrics.totalCases} known)`)}
${tile(`${STATUS_ICON.Passed} Passed`, metrics.passed)}${tile(`${STATUS_ICON.Failed} Failed`, metrics.failed)}${tile(`${STATUS_ICON.Blocked} Blocked`, metrics.blocked)}
${tile(`${STATUS_ICON.Skipped} Skipped`, metrics.skipped)}${tile(`${STATUS_ICON["Not Run"]} Not run`, metrics.notRun)}
${tile("Overall status", esc(overall))}
</div>
<div class="grid2" style="margin-top:16px">
<div class="card"><h3>Test case status</h3>${hBars(statusRows, { color: (r) => STATUS_COLOR[r.s] })}</div>
<div class="card"><h3>Pass rate history</h3>${trend(history)}</div>
</div>

<h2>3. Feature analysis</h2>
${impact ? `${kv([
    ["New features", newF.map((f) => `${esc(f.featureId)} – ${esc(f.featureName)}`).join("<br>") || "None"],
    ["Modified features", modF.map((f) => `${esc(f.featureId)} – ${esc(f.featureName)} <span class="tag">${esc(f.changeType)}</span>`).join("<br>") || "None"],
    ["Other changes", impact.features.filter((f) => !newF.includes(f) && !modF.includes(f)).map((f) => `${esc(f.featureId)} <span class="tag">${esc(f.changeType)}</span>`).join(" ") || "None"],
    ["Affected modules", esc(impact.affectedModules.join(", ") || "none")], ["Risk level", `<b>${esc(impact.riskLevel)}</b>`],
    ["Changed files", `${impact.changedFiles.length} (${esc(impact.base.slice(0, 10))}..${impact.includesWorkingTree ? "working tree" : esc(impact.head.slice(0, 10))})`],
    ["Regression scope", impact.regression.full ? `Full regression (${esc(impact.regression.reasons.join(", "))})` : `Targeted: ${esc(impact.regression.modules.join(", ") || "none")}`],
    ["Coverage gaps", impact.coverageGaps.map(esc).join("<br>") || "None"],
  ])}
<details><summary>Changed files (${impact.changedFiles.length})</summary><table><thead><tr><th>Status</th><th>File</th><th>Kind</th><th>Modules</th><th>+/-</th></tr></thead><tbody>
${impact.changedFiles.map((f) => `<tr><td>${esc(f.status)}</td><td>${esc(f.file)}</td><td>${esc(f.kind)}</td><td>${esc(f.modules.join(", "))}</td><td>+${f.linesAdded}/-${f.linesRemoved}</td></tr>`).join("")}
</tbody></table></details>
${context?.plan ? `<h3>Test selection</h3><table><thead><tr><th>Phase</th><th>Why</th><th>Cases</th><th>Result</th></tr></thead><tbody>${context.plan.phases.map((ph) => { const log = (runRecord.phases || []).find((x) => x.name === ph.name); return `<tr><td>${esc(ph.name)}</td><td>${esc(ph.description)}</td><td>${ph.cases ?? ph.caseIds?.length ?? "all"}</td><td>${esc(log ? `${log.status}${log.failed ? `, ${log.failed} failed` : ""}${log.reason ? ` – ${log.reason}` : ""}` : "–")}</td></tr>`; }).join("")}</tbody></table>` : ""}`
    : `<p class="muted">No change analysis for this run (mode-based local run: ${esc(runRecord.mode)}).</p>`}

<h2>4. Test case details</h2>
<div class="filters"><label>Status <select id="f-status"><option value="">All</option>${STATUSES.map((s) => `<option>${s}</option>`).join("")}</select></label>
<label>Search <input id="f-text" placeholder="id, scenario, tag"></label><span class="muted" id="f-count"></span></div>
<div class="scroll"><table id="cases"><thead><tr><th>Test case</th><th>Feature</th><th>Scenario</th><th>Expected result</th><th>Actual result</th><th>Status</th><th>Duration</th><th>Failure reason</th><th>Evidence</th></tr></thead><tbody>
${scoped.concat(cases.filter((c) => !c._inScope)).map((c) => `<tr data-status="${esc(c["Execution Status"])}"><td>${esc(c["Test Case ID"])}<br><span class="muted">${esc(c.Priority)} / ${esc(c.Severity)}</span></td><td>${esc(c["Feature ID"])}</td><td>${esc(c.Scenario)}<br><span class="muted">${esc(c["Requirement IDs"].join(", "))} ${c.Tags.map((t) => `<span class="tag">${esc(t)}</span>`).join("")}</span></td><td>${esc(c["Expected Result"])}</td><td>${esc(c["Actual Result"])}</td><td>${badge(c["Execution Status"])}${c._flaky ? '<br><span class="muted">flaky</span>' : ""}</td><td>${fmtMs(c._durationMs)}<br><span class="muted">${esc(c._executions.map((e) => `${e.project}${e.retries ? ` (${e.retries} retr.)` : ""}`).join(", "))}</span></td><td>${esc(c._failureReason || c._note || "")}</td><td>${evidenceLinks(c.Evidence ? c.Evidence.split(" | ") : [])}</td></tr>`).join("\n")}
</tbody></table></div>

<h2>5. Failure analysis</h2>
<p class="muted">Blue = evidence collected from the run. Amber = hypothesis (rule-based or AI) – verify before acting. AI analysis: <b>${esc(analysis.ai?.status || "not used")}</b>${analysis.ai?.reason ? ` – ${esc(analysis.ai.reason)}` : ""}${analysis.ai?.status === "unavailable" ? ` (policy: ${esc(analysis.ai.policy)})` : ""}.</p>
${analysis.failures.length ? `<table><thead><tr><th>Failed test</th><th>Error details (evidence)</th><th>Classification &amp; suspected root cause (hypothesis)</th><th>Screenshot / trace / logs</th><th>Recommended action</th></tr></thead><tbody>
${analysis.failures.map((f) => `<tr><td>${esc(f.testCaseId)}<br><span class="muted">${esc(f.title.replace(/^\[[^\]]+\]\s*/, ""))}<br>${esc(f.project)} · phase ${esc(f.phase || "–")}</span></td>
<td class="evi"><pre>${esc(f.error)}</pre>${f.failedAt ? `<div class="muted">at ${esc(f.failedAt)}${f.failedStep ? `: <code>${esc(f.failedStep)}</code>` : ""}</div>` : ""}${(f.attempts || []).length > 1 ? `<div class="muted">attempts: ${esc(f.attempts.map((a) => `#${a.retry} ${a.status}`).join(", "))}</div>` : ""}${f.appLog ? `<details><summary>Application log excerpt</summary><pre>${esc(f.appLog)}</pre></details>` : ""}</td>
<td class="hyp"><b>${esc(f.ciLabel || f.category)}</b> <span class="muted">(rules, confidence ${esc(f.confidence)})</span><br>${esc(f.reason)}${f.ai ? `<br><br><b>AI hypothesis</b> <span class="muted">(${esc(f.ai.source)}, confidence ${esc(f.ai.confidence)})</span>: ${esc(f.ai.suspectedRootCause)}${f.ai.agreesWithClassification === false && f.ai.suggestedClassification ? `<br><span class="muted">AI would classify as: ${esc(f.ai.suggestedClassification)}</span>` : ""}` : ""}${f.defectId ? `<br>Defect: <a href="../../defects/defect-reports/${esc(f.defectId)}.md">${esc(f.defectId)}</a>` : ""}</td>
<td>${evidenceLinks(f.evidence)}</td><td>${esc(f.recommendedAction)}</td></tr>`).join("")}
</tbody></table>` : `<p class="muted">No failed or flaky executions.</p>`}
<h3>Infrastructure and test-data issues (separate from product quality)</h3>
${runRecord.blockedReason || infra.length ? `<ul>${runRecord.blockedReason ? `<li>${esc(runRecord.blockedReason)}</li>` : ""}${infra.map((f) => `<li>${esc(f.testCaseId)} [${esc(f.project)}]: ${esc(f.category)} – ${esc(f.error.split("\n")[0])}</li>`).join("")}</ul>` : `<p class="muted">None in this run.</p>`}
<table><thead><tr><th>Environment check</th><th>Result</th><th>Detail</th></tr></thead><tbody>
${(runRecord.health?.checks || []).map((c) => `<tr><td>${esc(c.name)}</td><td>${badge(c.ok ? "Passed" : "Failed").replace(/Passed|Failed/, c.ok ? "OK" : "DOWN")}</td><td>${esc(c.url || "")} ${esc(c.status ?? "")} ${c.ms !== undefined ? `${c.ms} ms` : ""} ${esc(c.error || c.detail || "")}</td></tr>`).join("")}
</tbody></table>
${runRecord.validation ? `<h3>Automation validation: ${esc(runRecord.validation.status)}</h3><table><thead><tr><th>Step</th><th>Result</th><th>Detail</th></tr></thead><tbody>${(runRecord.validation.steps || []).map((s) => `<tr><td>${esc(s.step)}</td><td>${s.skipped ? "skipped" : s.ok ? "OK" : "FAILED"}</td><td>${esc(s.detail)}${(s.findings || []).length ? `<pre>${esc(s.findings.map((x) => `${x.file}:${x.line} ${x.reason}`).join("\n"))}</pre>` : ""}</td></tr>`).join("")}</tbody></table>${runRecord.validation.quarantine.length ? `<p><b>Quarantined (not executed):</b></p><ul>${runRecord.validation.quarantine.map((q) => `<li>${esc(q.file)}: ${esc(q.reasons.join("; "))}</li>`).join("")}</ul>` : ""}` : ""}

<h2>6. Defect summary</h2>
${analysis.openDefects.length ? `<table><thead><tr><th>Defect ID</th><th>Description</th><th>Severity</th><th>Priority</th><th>Affected feature</th><th>Reproduction steps</th><th>Evidence</th><th>Status</th></tr></thead><tbody>${analysis.openDefects.map((d) => `<tr><td><a href="../../${esc(path.relative("spendwise-qa-agent", d.reportFile))}">${esc(d.id)}</a></td><td>${esc(d.title)}</td><td>${esc(d.severity)}</td><td>${esc(d.priority)}</td><td>${esc(d.feature)}</td><td>${esc((d.steps || []).slice(0, 4).join(" → ") || "Run the automated test")}<br><code>--grep "${esc(d.testCaseId)}"</code></td><td>${evidenceLinks(d.evidence)}</td><td>${esc(d.status)}</td></tr>`).join("")}</tbody></table>` : `<p class="muted">No open application defects. (Failures classified as automation, environment or data issues do not create defects.)</p>`}

<h2>7. Coverage</h2>
<div class="tiles">
${tile("Requirement coverage", metrics.requirementCoverage === null ? "n/a" : `${metrics.requirementCoverage}%`, `${allReqs.length - metrics.uncoveredRequirements.length}/${allReqs.length} requirements executed`)}
${tile("Feature coverage", metrics.featureCoverage === null ? "n/a" : `${metrics.featureCoverage}%`, "specified features with executed tests")}
${tile("Automation coverage", metrics.automationCoverage === null ? "n/a" : `${metrics.automationCoverage}%`, "test cases with automation")}
${tile("Regression coverage", metrics.regressionCoverage === null ? "n/a" : `${metrics.regressionCoverage}%`, "in-scope regression cases executed")}
</div>
<p><b>Untested requirements:</b> ${metrics.uncoveredRequirements.length ? esc(metrics.uncoveredRequirements.join(", ")) : "none"}</p>
<table><thead><tr><th>Requirement</th><th>Source</th><th>Test cases</th><th>Status</th></tr></thead><tbody>
${reqRows.map(({ r, rc, st }) => `<tr><td><b>${esc(r.id)}</b> ${esc(r.title)}${r.assumption ? ' <span class="muted">(assumption)</span>' : ""}</td><td class="muted">${esc(r.source)}</td><td>${rc.length} (${rc.filter((c) => c["Execution Status"] === "Passed").length} passed, ${rc.filter((c) => c["Execution Status"] === "Failed").length} failed)</td><td>${badge(st)}</td></tr>`).join("")}
</tbody></table>

<h2>8. Execution metrics</h2>
<div class="tiles">
${tile("Pass rate", metrics.passRate === null ? "n/a" : `${metrics.passRate}%`)}${tile("Fail rate", metrics.failRate === null ? "n/a" : `${metrics.failRate}%`)}
${tile("Test duration", fmtMs(metrics.executions.durationMs), `${metrics.executions.total} executions`)}${tile("Flaky tests", metrics.flaky, `${metrics.executions.retried} execution(s) retried`)}
</div>
<div class="grid2" style="margin-top:16px">
<div class="card"><h3>Module-wise results</h3>${stackedModules(moduleRows)}</div>
<div class="card"><h3>Feature-wise results</h3>${stackedModules(featureRows)}</div>
<div class="card"><h3>Severity distribution of failed test cases</h3>${metrics.failed ? hBars(sevRows) : `<p class="muted">${STATUS_ICON.Passed} No failed test cases.</p>`}</div>
<div class="card"><h3>Failure breakdown</h3>${analysis.failures.length ? hBars(Object.entries(analysis.byCategory).map(([label, value]) => ({ label: CI_LABEL[label] || label, value }))) : `<p class="muted">${STATUS_ICON.Passed} No failed or flaky executions.</p>`}</div>
</div>

<h2>9. Release readiness</h2>
${kv([
    ["Critical failures", metrics.criticalFailed], ["High-severity defects", metrics.openHighDefects], ["Critical defects", metrics.openCriticalDefects],
    ["Regression failures", `${metrics.regressionFailed} (${metrics.criticalRegressionFailed} critical)`], ["Blocked tests", metrics.blocked],
    ["Coverage gaps", esc([metrics.uncoveredRequirements.length ? `${metrics.uncoveredRequirements.length} untested requirement(s)` : null, (impact?.coverageGaps.length) ? `${impact.coverageGaps.length} changed module(s) without a spec` : null].filter(Boolean).join("; ") || "none")],
    ["Environment risks", esc(!metrics.environmentHealthy ? "Environment unhealthy during the run" : (runRecord.health?.checks || []).some((c) => (c.ms || 0) > 3000) ? "Slow health checks" : "none observed")],
  ])}
<table style="margin-top:12px"><thead><tr><th>Gate</th><th>Level</th><th>Actual</th><th>Required</th><th>Result</th></tr></thead><tbody>
${readiness.gates.map((g) => `<tr><td>${esc(g.id)} ${esc(g.name)}</td><td>${esc(g.level)}</td><td>${esc(g.actual ?? "n/a")}</td><td>${esc(g.operator)} ${esc(g.threshold)}</td><td>${badge(g.passed ? "Passed" : "Failed").replace(/Passed|Failed/, g.passed ? "PASS" : "FAIL")}</td></tr>`).join("")}
</tbody></table>
${readiness.risks.length ? `<h3>Risks</h3><ul>${readiness.risks.map((r) => `<li>${esc(r)}</li>`).join("")}</ul>` : ""}
${readiness.remediation.length ? `<h3>Remediation</h3><ul>${readiness.remediation.map((r) => `<li>${esc(r)}</li>`).join("")}</ul>` : ""}

<h2>10. Final recommendation</h2>
<div class="outcome" style="--c:${OUTCOME_COLOR[overall]};font-size:18px">${esc(readiness.finalRecommendation)}</div>
${readiness.reasons.length ? `<ul>${readiness.reasons.map((r) => `<li>${esc(r)}</li>`).join("")}</ul>` : `<p>Every quality gate passed on executed evidence.</p>`}
<p class="muted">${esc(readiness.note)}</p>

<p class="muted" style="margin-top:20px">Other formats: <a href="../json/execution-report-${esc(runRecord.runId)}.json">JSON</a> · <a href="../csv/test-results-${esc(runRecord.runId)}.csv">CSV</a> · JUnit XML in <code>reports/junit/</code> · Playwright reports with traces in <code>reports/html/playwright-*</code> · <a href="../allure/allure-report/index.html">Allure</a>. Generated ${esc(new Date().toISOString())} from Playwright's own result files; nothing is inferred.</p>
</div>
<script>
const tip=document.getElementById("tip");
document.querySelectorAll(".mark").forEach(m=>{m.addEventListener("mousemove",e=>{tip.textContent=m.dataset.tip;tip.style.display="block";tip.style.left=(e.clientX+12)+"px";tip.style.top=(e.clientY+12)+"px"});m.addEventListener("mouseleave",()=>tip.style.display="none")});
const rows=[...document.querySelectorAll("#cases tbody tr")],fs=document.getElementById("f-status"),ft=document.getElementById("f-text"),fc=document.getElementById("f-count");
function apply(){const s=fs.value,t=ft.value.toLowerCase();let n=0;rows.forEach(r=>{const ok=(!s||r.dataset.status===s)&&(!t||r.textContent.toLowerCase().includes(t));r.style.display=ok?"":"none";n+=ok});fc.textContent=n+" shown"}
fs.onchange=apply;ft.oninput=apply;apply();
</script></body></html>
`;
}

function allure() {
  const results = p("reports", "allure", "allure-results");
  if (!fs.existsSync(results) || !fs.readdirSync(results).length) return { generated: false, reason: "no allure results" };
  try {
    execFileSync(process.platform === "win32" ? "npx.cmd" : "npx", ["allure", "generate", results, "-o", p("reports", "allure", "allure-report"), "--clean"],
      { cwd: AGENT_ROOT, stdio: "pipe", timeout: 120000 });
    return { generated: true, path: rel(p("reports", "allure", "allure-report", "index.html")) };
  } catch (e) {
    return { generated: false, reason: `allure generate failed (needs Java): ${String(e.stderr || e.message).split("\n")[0]}` };
  }
}

function updateFeatureMapping(spec, analysis, runRecord) {
  const file = p("knowledge-base", "feature-mapping.json");
  const mapping = readJson(file, { features: {} });
  mapping.features[spec.featureId] = {
    featureName: spec.featureName, lastRun: runRecord.runId, updatedAt: new Date().toISOString(),
    requirements: spec.requirements.map((r) => ({
      id: r.id, title: r.title, source: r.source, assumption: !!r.assumption,
      testCases: analysis.caseResults.filter((c) => c["Requirement IDs"].includes(r.id)).map((c) => ({
        id: c["Test Case ID"], scenario: c.Scenario, script: c["Automation Script"], status: c["Execution Status"], defects: c["Defect ID"] || null,
      })),
    })),
  };
  writeJson(file, mapping);
  return file;
}

export function generateReport({ runRecord, analysis, metrics, readiness, feature = "TAG", context = null }) {
  log.step("Writing reports");
  const features = runRecord.features?.length ? runRecord.features : [feature];
  const specs = features.map((f) => readJson(p("knowledge-base", "requirements", `${f}.json`)));
  const history = readJson(p("reports", "history", "runs.json"), []);
  const id = runRecord.runId;
  const cases = analysis.caseResults.map(({ _executions, _inScope, _note, _flaky, _phases, _untraced, _durationMs, _failureReason, ...c }) => c);
  const csvColumns = [...TC_COLUMNS, "Duration (ms)", "Failure Reason"];
  const csvRows = analysis.caseResults.map((c) => ({ ...c, "Duration (ms)": c._durationMs, "Failure Reason": c._failureReason || c._note }));

  const json = writeJson(p("reports", "json", `execution-report-${id}.json`), {
    title: "Spendwise Autonomous QA Execution Report",
    run: { ...runRecord, results: undefined }, impact: context?.impact || null, plan: context?.plan || null, metrics,
    readiness: { outcome: readiness.outcome, decision: readiness.decision, finalRecommendation: readiness.finalRecommendation, reasons: readiness.reasons, gates: readiness.gates, risks: readiness.risks, remediation: readiness.remediation },
    ai: analysis.ai, failures: analysis.failures, defects: analysis.openDefects, testCases: cases, executions: runRecord.results,
  });
  const csv = writeText(p("reports", "csv", `test-results-${id}.csv`), toCsv(csvRows, csvColumns));
  writeText(p("reports", "csv", "test-results-latest.csv"), toCsv(csvRows, csvColumns));
  writeText(p("reports", "csv", `failures-${id}.csv`), toCsv(analysis.failures.map((f) => ({ ...f, aiHypothesis: f.ai?.suspectedRootCause || "" })),
    ["testCaseId", "project", "phase", "category", "ciLabel", "confidence", "reason", "aiHypothesis", "recommendedAction", "error", "failedAt", "defectId", "evidence"]));
  const htmlFile = writeText(p("reports", "html", `report-${id}.html`), html({ runRecord, analysis, metrics, readiness, history, specs, context }));
  writeText(p("reports", "html", "index.html"), fs.readFileSync(htmlFile, "utf8"));
  const allureResult = allure();
  for (const spec of specs) updateFeatureMapping(spec, analysis, runRecord);
  log.ok(`HTML: ${rel(htmlFile)} (also reports/html/index.html)`);
  log.ok(`JSON: ${rel(json)}  CSV: ${rel(csv)}  JUnit: reports/junit/results-${id}*.xml`);
  log[allureResult.generated ? "ok" : "warn"](`Allure: ${allureResult.generated ? allureResult.path : allureResult.reason}`);
  return { html: rel(htmlFile), json: rel(json), csv: rel(csv), allure: allureResult, junit: fs.readdirSync(p("reports", "junit")).filter((f) => f.startsWith(`results-${id}`)).map((f) => rel(p("reports", "junit", f))) };
}
