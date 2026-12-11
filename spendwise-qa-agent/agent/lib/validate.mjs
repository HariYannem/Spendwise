// Phase 7b: validate automation before it runs. Generated code is untrusted until it passes:
// 1 syntax + 2 type check (tsc), 3 lint (if configured), 4 test discovery (playwright --list),
// 5 dependency validation (packages + browsers), 6 safety scan of generated tests.
// Invalid generated tests are quarantined (excluded from the run, reported as Not Run); broken
// hand-written automation blocks the run.
import { execFileSync, spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { AGENT_ROOT, log, p, readJson, rel, writeJson } from "./util.mjs";

const NPX = process.platform === "win32" ? "npx.cmd" : "npx";

function listFiles(dir) {
  if (!fs.existsSync(dir)) return [];
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap((e) =>
    e.isDirectory() ? listFiles(path.join(dir, e.name)) : /\.ts$/.test(e.name) ? [path.join(dir, e.name)] : []);
}

function typecheck() {
  const r = spawnSync(NPX, ["tsc", "--noEmit", "-p", "."], { cwd: AGENT_ROOT, encoding: "utf8", timeout: 180000 });
  const out = `${r.stdout || ""}${r.stderr || ""}`;
  const errors = out.split("\n").filter((l) => /error TS\d+/.test(l)).map((l) => {
    const m = /^(.+?)\((\d+),(\d+)\): error (TS\d+): (.*)$/.exec(l.trim());
    return m ? { file: m[1].replace(/\\/g, "/"), line: +m[2], code: m[4], message: m[5] } : { file: "?", message: l.trim() };
  });
  return { ok: r.status === 0, errors, ran: r.status !== null };
}

function safetyScan(files, rules) {
  const findings = [];
  for (const f of files) {
    const src = fs.readFileSync(f, "utf8");
    src.split("\n").forEach((line, i) => {
      if (/^\s*\/\//.test(line)) return;
      for (const r of rules) if (new RegExp(r.pattern).test(line)) findings.push({ file: rel(f), line: i + 1, reason: r.reason, code: line.trim().slice(0, 160) });
    });
  }
  return findings;
}

function discovery(quarantine, extraEnv = {}) {
  const r = spawnSync(NPX, ["playwright", "test", "--list", "--reporter=json"], {
    cwd: AGENT_ROOT, encoding: "utf8", timeout: 180000, maxBuffer: 64 * 1024 * 1024,
    env: { ...process.env, ...extraEnv, QA_QUARANTINE: quarantine.join(","), QA_SKIP_GLOBAL_SETUP: "1" },
  });
  try {
    const json = JSON.parse(r.stdout);
    const tests = [];
    const visit = (s) => { for (const sp of s.specs || []) for (const t of sp.tests || []) tests.push({ title: sp.title, project: t.projectName, file: sp.file, covers: (t.annotations || []).filter((a) => a.type === "covers").map((a) => a.description) }); (s.suites || []).forEach(visit); };
    (json.suites || []).forEach(visit);
    const errors = (json.errors || []).map((e) => e.message?.split("\n")[0]);
    return { ok: r.status === 0 && !errors.length, tests, errors };
  } catch {
    return { ok: false, tests: [], errors: [`playwright --list failed (exit ${r.status}): ${(r.stderr || r.stdout || "").split("\n").slice(0, 3).join(" ")}`] };
  }
}

function dependencies(projects) {
  const problems = [];
  try {
    execFileSync(process.platform === "win32" ? "npm.cmd" : "npm", ["ls", "--depth=0", "--json"], { cwd: AGENT_ROOT, stdio: "pipe" });
  } catch (e) {
    const j = (() => { try { return JSON.parse(e.stdout); } catch { return {}; } })();
    problems.push(...(j.problems || ["npm ls reported problems"]));
  }
  const browsers = {};
  const browserProjects = projects.filter((x) => x !== "api");
  if (browserProjects.length) {
    const script = `import { chromium, firefox, webkit } from "@playwright/test"; import fs from "node:fs";
      const m = { chromium, firefox, webkit }; const out = {};
      for (const n of ${JSON.stringify(browserProjects)}) { try { out[n] = fs.existsSync(m[n].executablePath()); } catch { out[n] = false; } }
      console.log(JSON.stringify(out));`;
    const r = spawnSync(process.execPath, ["--input-type=module", "-e", script], { cwd: AGENT_ROOT, encoding: "utf8" });
    try { Object.assign(browsers, JSON.parse(r.stdout)); } catch { browserProjects.forEach((b) => (browsers[b] = false)); }
    for (const [b, ok] of Object.entries(browsers)) if (!ok) problems.push(`Browser not installed: ${b} (run: npx playwright install ${b})`);
  }
  return { ok: !problems.length, problems, browsers };
}

/**
 * Validate automation. Returns { status: "PASSED" | "QUARANTINED" | "FAILED", quarantine: [files], ... }.
 * FAILED means hand-written automation is broken: the run must not start.
 */
export function validateAutomation({ projects = ["api", "chromium"], requiredCaseIds = [] } = {}) {
  log.step("Validating automation before execution");
  const cfg = readJson(p("config", "qa-pipeline-config.json")).validation;
  const generatedDirs = cfg.generatedTestDirs.map((d) => p(...d.split("/").filter(Boolean)));
  const generatedFiles = generatedDirs.flatMap(listFiles);
  const isGenerated = (file) => generatedFiles.some((g) => path.resolve(AGENT_ROOT, file) === g || file.endsWith(rel(g).replace(/^spendwise-qa-agent\//, "")));

  const steps = [];
  const quarantine = new Map(); // file -> reasons

  // 1-2. Syntax and types.
  const tc = typecheck();
  const genErr = tc.errors.filter((e) => isGenerated(e.file));
  const handErr = tc.errors.filter((e) => !isGenerated(e.file));
  genErr.forEach((e) => quarantine.set(path.resolve(AGENT_ROOT, e.file), [...(quarantine.get(path.resolve(AGENT_ROOT, e.file)) || []), `${e.code}: ${e.message} (line ${e.line})`]));
  steps.push({ step: "Syntax and type check (tsc --noEmit)", ok: tc.ok, detail: tc.ok ? "No errors" : `${handErr.length} error(s) in hand-written code, ${genErr.length} in generated code`, errors: tc.errors.slice(0, 30) });

  // 3. Lint: only if the project configures it.
  const hasLint = ["eslint.config.js", "eslint.config.mjs", ".eslintrc.json", ".eslintrc.cjs"].some((f) => fs.existsSync(p(f)));
  if (hasLint) {
    const r = spawnSync(NPX, ["eslint", "automation"], { cwd: AGENT_ROOT, encoding: "utf8" });
    steps.push({ step: "Lint (eslint)", ok: r.status === 0, detail: (r.stdout || "").split("\n").slice(-3).join(" ") });
  } else {
    steps.push({ step: "Lint", ok: true, skipped: true, detail: "No linter configured in spendwise-qa-agent (type checking is the static gate)." });
  }

  // 6. Safety scan of generated tests (done before discovery so unsafe files are never loaded).
  const findings = safetyScan(generatedFiles, cfg.forbiddenInGeneratedTests);
  findings.forEach((f) => { const abs = path.resolve(path.dirname(AGENT_ROOT), f.file); quarantine.set(abs, [...(quarantine.get(abs) || []), `${f.reason} (line ${f.line}: ${f.code})`]); });
  steps.push({ step: "Safety scan of generated tests", ok: !findings.length, detail: `${generatedFiles.length} generated file(s) scanned, ${findings.length} finding(s)`, findings });

  // 4. Discovery with quarantined files excluded.
  const qList = [...quarantine.keys()].map((f) => path.relative(AGENT_ROOT, f).split(path.sep).join("/"));
  const disc = discovery(qList);
  const titles = disc.tests.map((t) => t.title);
  const covered = new Set(disc.tests.flatMap((t) => t.covers || []));
  const missing = requiredCaseIds.filter((id) => !covered.has(id) && !titles.some((t) => t.includes(`[${id}]`)));
  steps.push({ step: "Test discovery (playwright --list)", ok: disc.ok, detail: `${disc.tests.length} test(s) discovered${missing.length ? `; ${missing.length} planned case(s) have no test` : ""}`, errors: disc.errors, missing });

  // 5. Dependencies and browsers.
  const deps = dependencies(projects);
  steps.push({ step: "Dependencies and browsers", ok: deps.ok, detail: deps.ok ? `npm packages OK; browsers: ${JSON.stringify(deps.browsers)}` : deps.problems.join("; ") });

  const handBroken = (cfg.failOnHandwrittenTypeErrors && handErr.length) || !disc.ok || !deps.ok;
  const status = handBroken ? "FAILED" : quarantine.size ? "QUARANTINED" : "PASSED";
  const result = {
    status, validatedAt: new Date().toISOString(), steps,
    quarantine: [...quarantine.entries()].map(([f, reasons]) => ({ file: path.relative(AGENT_ROOT, f).split(path.sep).join("/"), reasons })),
    discoveredTests: disc.tests.length, missingCaseIds: missing,
    reason: handBroken ? steps.filter((s) => !s.ok && !s.skipped).map((s) => `${s.step}: ${s.detail}`).join("; ") : null,
  };
  writeJson(p("reports", "json", "automation-validation-latest.json"), result);
  for (const s of steps) log[s.ok ? "ok" : "warn"](`${s.step}: ${s.detail}`);
  if (result.quarantine.length) log.warn(`Quarantined (not executed): ${result.quarantine.map((q) => q.file).join(", ")}`);
  log[status === "FAILED" ? "warn" : "ok"](`Automation validation: ${status}`);
  return result;
}
