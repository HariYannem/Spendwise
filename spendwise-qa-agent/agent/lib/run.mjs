// Phase 5: execution. Check the environment first (BLOCKED if it is down), run Playwright phase by
// phase, normalise the results (every attempt kept), collect evidence, and write the run record.
// Results come only from Playwright's own JSON output; nothing is inferred or assumed.
import { spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { checkEnvironment, loadEnvironment, loadExecutionConfig } from "./env.mjs";
import { AGENT_ROOT, git, log, nowStamp, p, readJson, redact, rel, writeJson } from "./util.mjs";

const escapeRe = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

function grepFor(modeGrep, featureGrep) {
  const parts = [modeGrep, featureGrep].filter(Boolean).map(escapeRe);
  if (!parts.length) return null;
  return parts.length === 1 ? parts[0] : parts.map((g) => `(?=.*${g})`).join("");
}

/** Grep that selects exactly these test case ids (titles start with "[TC-...]"). */
export const grepForCases = (ids) => `\\[(?:${ids.map(escapeRe).join("|")})\\]`;

function runPlaywright(args, envVars, logFile) {
  return new Promise((resolve) => {
    const out = fs.createWriteStream(logFile, { flags: "a" });
    const child = spawn(process.platform === "win32" ? "npx.cmd" : "npx", ["playwright", "test", ...args], {
      cwd: AGENT_ROOT, env: { ...process.env, ...envVars },
    });
    const write = (chunk) => {
      const text = redact(chunk.toString());
      out.write(text);
      process.stdout.write(text);
    };
    child.stdout.on("data", write);
    child.stderr.on("data", write);
    child.on("close", (code) => out.end(() => resolve(code)));
  });
}

const STATUS = { passed: "Passed", failed: "Failed", timedOut: "Failed", interrupted: "Blocked", skipped: "Skipped" };
const clean = (s) => redact(s || "").replace(/\u001b\[[0-9;]*m/g, "");

/** Flatten Playwright's JSON report into one record per test per project, keeping every attempt. */
function normalise(pwJson, runId, phase) {
  const results = [];
  const visit = (suite, file) => {
    for (const spec of suite.specs || []) {
      for (const t of spec.tests || []) {
        const attempts = t.results || [];
        const last = attempts[attempts.length - 1];
        const final = last?.status ?? "skipped";
        const flaky = t.status === "flaky";
        const annotations = [...(t.annotations || []), ...attempts.flatMap((r) => r.annotations || [])];
        const tcId = /\[((?:TC)-[A-Z0-9-]+)\]/.exec(spec.title)?.[1] ?? null;
        const evidence = [];
        for (const r of attempts) {
          for (const a of r.attachments || []) {
            if (!a.path || !fs.existsSync(a.path)) continue;
            const kindDir = a.name === "trace" ? "traces" : a.contentType?.startsWith("image/") ? "screenshots" : "logs";
            const dest = p("evidence", kindDir, runId, `${tcId || "untraced"}-${t.projectName}-try${r.retry}${path.extname(a.path)}`);
            fs.mkdirSync(path.dirname(dest), { recursive: true });
            fs.copyFileSync(a.path, dest);
            evidence.push(rel(dest));
          }
        }
        const attemptHistory = attempts.map((r) => ({
          retry: r.retry, status: r.status, durationMs: r.duration, startedAt: r.startTime,
          error: clean((r.errors || [])[0]?.message).split("\n").find((l) => l.trim())?.slice(0, 300) || null,
        }));
        // result.error carries stack and snippet; errors[] may hold only message and location.
        const lastErr = last?.error || (last?.errors || [])[0] ? { ...((last?.errors || [])[0] || {}), ...(last?.error || {}) } : null;
        const loc = lastErr?.location;
        results.push({
          testCaseId: tcId,
          covers: annotations.filter((a) => a.type === "covers").map((a) => a.description),
          title: spec.title,
          phase,
          file: rel(path.join(AGENT_ROOT, "automation", "tests", file || spec.file)),
          line: spec.line,
          project: t.projectName,
          browser: t.projectName === "api" ? "none (API)" : t.projectName,
          tags: (spec.tags || []).map((t) => (t.startsWith("@") ? t : `@${t}`)),
          status: flaky ? "Passed" : STATUS[final] ?? "Failed",
          rawStatus: t.status,
          flaky,
          retries: Math.max(0, attempts.length - 1),
          attempts: attemptHistory,
          durationMs: attempts.reduce((s, r) => s + (r.duration || 0), 0),
          startedAt: attempts[0]?.startTime ?? null,
          error: lastErr ? clean(lastErr.message || lastErr.value).slice(0, 4000) : null,
          stack: lastErr?.stack ? clean(lastErr.stack).slice(0, 4000) : null,
          failedAt: loc ? `${rel(loc.file)}:${loc.line}:${loc.column}` : null,
          failedStep: lastErr?.snippet ? clean(lastErr.snippet).split("\n").find((l) => l.trim().startsWith(">"))?.replace(/^\s*>\s*\d+\s*\|\s*/, "").trim() ?? null : null,
          firstError: clean((attempts[0]?.errors || [])[0]?.message).slice(0, 4000) || null,
          stdout: attempts.flatMap((r) => (r.stdout || []).map((s) => clean(s.text || ""))).join("").slice(0, 2000),
          annotations: annotations.filter((a) => !["testCase", "covers"].includes(a.type)).map((a) => ({ type: a.type, description: clean(a.description || "") })),
          evidence,
        });
      }
    }
    for (const s of suite.suites || []) visit(s, s.file || file);
  };
  for (const s of pwJson.suites || []) visit(s, s.file);
  return results;
}

async function healthWithRetries(env, timeoutMs, retries = 1, intervalMs = 0) {
  let health;
  for (let i = 0; i < Math.max(1, retries); i++) {
    health = await checkEnvironment(env, timeoutMs);
    health.attempts = i + 1;
    if (health.healthy) break;
    if (i < retries - 1) await new Promise((r) => setTimeout(r, intervalMs));
  }
  return health;
}

/**
 * Run phases in order: [{ name, grep, projects, critical? }]. The environment is checked first;
 * if it is unhealthy nothing runs (BLOCKED). A phase can be stopped by `stopRule(resultsSoFar)`.
 */
export async function executePhases({ runId, env, phases, meta, healthRetries = 1, healthIntervalMs = 0, stopRule, extraEnv = {} }) {
  const exec = loadExecutionConfig();
  log.info("Checking environment health...");
  const health = await healthWithRetries(env, exec.timeouts.healthCheckMs, healthRetries, healthIntervalMs);
  for (const c of health.checks) log[c.ok ? "ok" : "warn"](`${c.name}: ${c.ok ? "OK" : "DOWN"} ${c.status ?? ""} ${c.error ?? c.detail ?? ""}`);

  let results = [];
  let blockedReason = null;
  const phaseLog = [];
  const logFile = p("evidence", "logs", `run-${runId}.log`);
  fs.mkdirSync(path.dirname(logFile), { recursive: true });

  if (!health.healthy) {
    blockedReason = "Environment unhealthy: tests were not executed. " + health.checks.filter((c) => !c.ok).map((c) => `${c.name} (${c.error || c.status || c.detail})`).join("; ");
    log.warn(blockedReason);
    phases.forEach((ph) => phaseLog.push({ name: ph.name, status: "Blocked", reason: "environment unhealthy" }));
  } else {
    for (const [i, ph] of phases.entries()) {
      const stop = stopRule?.(results);
      if (stop) {
        phases.slice(i).forEach((rest) => phaseLog.push({ name: rest.name, status: "Not Run", reason: stop }));
        log.warn(`Remaining phases not run: ${stop}`);
        break;
      }
      const phaseRunId = phases.length > 1 ? `${runId}__${ph.name}` : runId;
      log.step(`Phase ${ph.name}: ${ph.description || ""}`);
      const args = [...ph.projects.flatMap((pr) => ["--project", pr]), ...(ph.grep ? ["--grep", ph.grep] : []), ...(ph.extraArgs || [])];
      const started = Date.now();
      const code = await runPlaywright(args, { QA_RUN_ID: phaseRunId, QA_ENV: env.name, ...extraEnv }, logFile);
      const pwFile = p("reports", "json", `playwright-${phaseRunId}.json`);
      if (!fs.existsSync(pwFile)) {
        blockedReason = `Playwright produced no results in phase ${ph.name} (exit ${code}). See ${rel(logFile)}.`;
        phaseLog.push({ name: ph.name, status: "Blocked", reason: blockedReason, exitCode: code });
        break;
      }
      const pw = readJson(pwFile);
      const phaseResults = normalise(pw, runId, ph.name);
      results = results.concat(phaseResults);
      const envErr = (pw.errors || []).map((e) => clean(e.message)).find((m) => /ENVIRONMENT:/.test(m));
      if (envErr) blockedReason = envErr.split("\n")[0];
      phaseLog.push({
        name: ph.name, status: "Executed", exitCode: code, durationMs: Date.now() - started, executions: phaseResults.length,
        failed: phaseResults.filter((r) => r.status === "Failed").length, playwrightJson: rel(pwFile),
        junit: rel(p("reports", "junit", `results-${phaseRunId}.xml`)), htmlReport: rel(p("reports", "html", `playwright-${phaseRunId}`, "index.html")),
        globalErrors: (pw.errors || []).map((e) => clean(e.message).split("\n")[0]),
      });
    }
  }

  const runRecord = { ...meta, finishedAt: new Date().toISOString(), health, blockedReason, phases: phaseLog, logFile: rel(logFile), results };
  writeJson(p("reports", "json", `run-${runId}.json`), runRecord);
  writeJson(p("reports", "json", "run-latest.json"), runRecord);
  log.ok(`Raw results: ${rel(p("reports", "json", `run-${runId}.json`))} (${results.length} test executions)`);
  return runRecord;
}

export function runMeta(extra = {}) {
  return {
    branch: git(["rev-parse", "--abbrev-ref", "HEAD"], { allowFail: true }),
    commit: git(["rev-parse", "--short", "HEAD"], { allowFail: true }),
    uncommittedChanges: git(["status", "--porcelain", "--", ".", ":(exclude)spendwise-qa-agent/reports", ":(exclude)spendwise-qa-agent/evidence", ":(exclude)spendwise-qa-agent/defects",
      // Regenerated QA artefacts (test cases, mappings) are not part of the tested build.
      ":(exclude)spendwise-qa-agent/test-cases", ":(exclude)spendwise-qa-agent/knowledge-base", ":(exclude)spendwise-qa-agent/automation/test-data"], { allowFail: true }).split("\n").filter(Boolean).length,
    startedAt: new Date().toISOString(),
    ci: !!process.env.CI,
    ...extra,
  };
}

/** Mode-based run (smoke, feature, regression, all, ...) used by the local commands. */
export async function run({ mode = "feature", feature = "TAG", envName, projects: projectOverride, extraArgs = [] } = {}) {
  const exec = loadExecutionConfig();
  const modeCfg = exec.modes[mode];
  if (!modeCfg) throw new Error(`Unknown mode "${mode}". Modes: ${Object.keys(exec.modes).join(", ")}`);
  const env = loadEnvironment(envName);
  const runId = `${nowStamp()}_${mode}${feature ? `_${feature}` : ""}`;
  const featureGrep = feature ? exec.features[feature]?.grep : null;
  const grep = grepFor(modeCfg.grep, featureGrep);
  const projects = projectOverride || modeCfg.projects;
  log.step(`Run ${runId}: mode=${mode} feature=${feature || "all"} env=${env.name} projects=${projects.join(",")}`);
  const meta = runMeta({ runId, mode, feature, environment: env.name, baseUrl: env.baseUrl, apiUrl: env.apiUrl, projects, grep });
  return executePhases({ runId, env, meta, phases: [{ name: mode, grep, projects, extraArgs }] });
}

/** Append a compact summary to the run history (for trend charts). */
export function appendHistory(summary) {
  const file = p("reports", "history", "runs.json");
  const exec = loadExecutionConfig();
  const history = readJson(file, []);
  history.push(summary);
  writeJson(file, history.slice(-exec.history.keepRuns));
  return history;
}
