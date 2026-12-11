// Phase 2: Git-based change detection and feature impact analysis.
// Works on an explicit revision range (CI: push before..after, PR base..head) or, locally, on the
// merge-base with main plus the uncommitted working tree. Produces the Change Impact Report and the
// test selection plan that the CI adapter executes.
import fs from "node:fs";
import path from "node:path";
import { MODULES, moduleFor, routesIn } from "./discover.mjs";
import { REPO_ROOT, git, log, nowStamp, p, readJson, rel, writeJson, writeText } from "./util.mjs";

// Which modules read the data of which: a change on the left can break the ones on the right.
export const DEPENDENTS = {
  AUTH: ["CAT", "TXN", "TAG", "BUD", "GOAL", "DASH", "REP", "FC", "IMP", "AST"],
  CAT: ["TXN", "BUD", "DASH", "REP", "ML", "AST", "IMP"],
  TXN: ["TAG", "BUD", "DASH", "REP", "FC", "AST", "NOTIF", "IMP", "ML"],
  TAG: ["TXN", "REP", "AST"],
  BUD: ["DASH", "FC", "NOTIF", "AST", "REP"],
  GOAL: ["DASH", "FC", "AST"],
  ML: ["TXN", "IMP", "AST"],
  IMP: ["TXN"],
  REP: [],
  AST: [],
  UI: ["TXN", "TAG", "BUD", "GOAL", "DASH", "REP", "FC", "IMP", "AST", "GUIDE", "AUTH", "CAT"],
  PLAT: MODULES.map((m) => m.id).filter((id) => id !== "PLAT"),
};
// Money, identity and data-integrity paths are business-critical.
export const CRITICAL = new Set(["AUTH", "TXN", "BUD", "PLAT"]);
export const CHANGE_TYPES = ["NEW FEATURE", "MODIFIED FEATURE", "BUG FIX", "REFACTORING", "CONFIGURATION CHANGE", "TEST-ONLY CHANGE", "UNKNOWN CHANGE"];
const RISK = ["Low", "Medium", "High", "Critical"];
const maxRisk = (a, b) => (RISK.indexOf(a) >= RISK.indexOf(b) ? a : b);

const pipelineConfig = () => readJson(p("config", "qa-pipeline-config.json"));
const ZERO_SHA = /^0{40}$/;

/** Feature specs available in the knowledge base (featureId -> spec). */
export function featureSpecs() {
  const dir = p("knowledge-base", "requirements");
  if (!fs.existsSync(dir)) return {};
  return Object.fromEntries(fs.readdirSync(dir).filter((f) => f.endsWith(".json"))
    .map((f) => readJson(path.join(dir, f))).map((s) => [s.featureId, { ...s, moduleIds: s.moduleIds || [s.featureId] }]));
}

/** Pick the revisions to compare for an event. Never silently compares the wrong range. */
export function resolveRevisions({ base, head, eventName, defaultBranch = "main", before, workingTree = false } = {}) {
  const exists = (rev) => !!rev && !!git(["rev-parse", "--verify", "--quiet", `${rev}^{commit}`], { allowFail: true });
  const headRev = head && exists(head) ? head : "HEAD";
  const notes = [];
  let baseRev = base && exists(base) ? base : null;
  if (!baseRev && before && !ZERO_SHA.test(before) && exists(before)) baseRev = before;
  if (base && !baseRev) notes.push(`Base ${base} is not in the local history (shallow clone?); using the merge-base instead.`);
  if (!baseRev) {
    const headSha = git(["rev-parse", headRev], { allowFail: true });
    const candidates = [`origin/${defaultBranch}`, defaultBranch]
      .map((ref) => ({ ref, mb: git(["merge-base", headRev, ref], { allowFail: true }) }))
      .filter((c) => c.mb && (workingTree || c.mb !== headSha)); // locally, HEAD itself is a valid base for uncommitted work
    // The newest merge-base is the one the others are ancestors of (local main can be ahead of origin/main).
    const isAncestor = (a, b) => { try { git(["merge-base", "--is-ancestor", a, b]); return true; } catch { return false; } };
    const best = candidates.find((c) => candidates.every((o) => o === c || isAncestor(o.mb, c.mb)));
    if (best) { baseRev = best.mb; notes.push(`Base = merge-base(${headRev}, ${best.ref}).`); }
  }
  if (!baseRev) {
    baseRev = git(["rev-parse", "--verify", "--quiet", `${headRev}~1`], { allowFail: true }) || headRev;
    notes.push(`No distinct base found (event ${eventName || "local"}); comparing with the parent commit.`);
  }
  return { base: baseRev, head: headRev, notes };
}

function listChanges(base, head, workingTree) {
  const args = workingTree ? ["diff", "--name-status", "-M", base] : ["diff", "--name-status", "-M", base, head];
  const tracked = git(args, { allowFail: true }).split("\n").filter(Boolean).map((l) => {
    const [status, a, b] = l.split("\t");
    return { status: status[0], file: b || a, from: b ? a : undefined };
  });
  const untracked = workingTree
    ? git(["ls-files", "--others", "--exclude-standard"], { allowFail: true }).split("\n").filter(Boolean).map((file) => ({ status: "A", file }))
    : [];
  return [...tracked, ...untracked].filter((c) => !/(__pycache__|\.pyc$|^frontend\/dist\/|\.DS_Store|node_modules\/|^spendwise-qa-agent\/(reports|evidence|defects)\/)/.test(c.file));
}

function contentAt(rev, file, workingTree) {
  if (workingTree) {
    const f = path.join(REPO_ROOT, file);
    return fs.existsSync(f) ? fs.readFileSync(f, "utf8") : "";
  }
  return git(["show", `${rev}:${file}`], { allowFail: true });
}

const FN_PATTERNS = [
  /^\s*(?:async\s+)?def\s+(\w+)/, /^\s*class\s+(\w+)/, /^\s*(?:export\s+)?(?:async\s+)?function\s+(\w+)/,
  /^\s*(?:export\s+)?const\s+(\w+)\s*=\s*(?:async\s*)?(?:\([^)]*\)|\w+)\s*=>/, /^\s*(?:export\s+)?(?:interface|type)\s+(\w+)/,
];
const fnName = (line) => { for (const re of FN_PATTERNS) { const m = re.exec(line); if (m) return m[1]; } return null; };

/** Changed functions/classes (from hunk headers and changed definition lines) and line counts. */
function diffDetails(base, head, file, workingTree, status) {
  if (status === "D" || /\.(png|jpe?g|svg|docx|pdf|lock)$/.test(file)) return { functions: [], added: 0, removed: 0 };
  const args = workingTree ? ["diff", "-U0", base, "--", file] : ["diff", "-U0", base, head, "--", file];
  let text = git(args, { allowFail: true });
  if (!text && status === "A" && workingTree) text = contentAt(head, file, true).split("\n").map((l) => `+${l}`).join("\n");
  const functions = new Set();
  let added = 0;
  let removed = 0;
  for (const line of text.split("\n")) {
    if (line.startsWith("@@")) { const ctx = line.replace(/^@@[^@]*@@\s?/, ""); const n = fnName(ctx); if (n) functions.add(n); continue; }
    if (line.startsWith("+++") || line.startsWith("---")) continue;
    if (line.startsWith("+")) { added++; const n = fnName(line.slice(1)); if (n) functions.add(n); }
    else if (line.startsWith("-")) { removed++; const n = fnName(line.slice(1)); if (n) functions.add(n); }
  }
  return { functions: [...functions].slice(0, 40), added, removed };
}

function endpointDiff(base, head, file, workingTree) {
  if (!/backend\/app\/api\/routes\/.+\.py$/.test(file)) return { added: [], removed: [] };
  const now = routesIn(contentAt(head, file, workingTree));
  const before = routesIn(git(["show", `${base}:${file}`], { allowFail: true }));
  const key = (r) => `${r.method} ${r.path}`;
  const b = new Set(before.map(key));
  const n = new Set(now.map(key));
  return { added: now.filter((r) => !b.has(key(r))).map(key), removed: before.filter((r) => !n.has(key(r))).map(key) };
}

function dependencyChanges(base, head, files, workingTree) {
  const out = [];
  for (const f of files.filter((c) => /(^|\/)(requirements[^/]*\.txt|package\.json)$/.test(c.file))) {
    const before = git(["show", `${base}:${f.file}`], { allowFail: true });
    const after = contentAt(head, f.file, workingTree);
    if (f.file.endsWith(".txt")) {
      const set = (t) => new Set(t.split("\n").map((l) => l.trim()).filter((l) => l && !l.startsWith("#")));
      const [b, a] = [set(before), set(after)];
      [...a].filter((x) => !b.has(x)).forEach((x) => out.push({ file: f.file, change: "added/changed", package: x }));
      [...b].filter((x) => !a.has(x)).forEach((x) => out.push({ file: f.file, change: "removed/changed", package: x }));
    } else {
      const deps = (t) => { try { const j = JSON.parse(t || "{}"); return { ...j.dependencies, ...j.devDependencies }; } catch { return {}; } };
      const [b, a] = [deps(before), deps(after)];
      for (const k of new Set([...Object.keys(a), ...Object.keys(b)])) if (a[k] !== b[k]) out.push({ file: f.file, change: !b[k] ? "added" : !a[k] ? "removed" : "version", package: `${k} ${b[k] || "-"} -> ${a[k] || "-"}` });
    }
  }
  return out;
}

function fileKind(file, cfg) {
  const any = (list) => list.some((re) => new RegExp(re).test(file));
  if (any(cfg.configPaths)) return "configuration";
  if (any(cfg.testPaths) || file.startsWith("spendwise-qa-agent/")) return "test";
  if (any(cfg.docPaths) || /content\/.+\.json$/.test(file)) return "documentation";
  if (/alembic\/versions\//.test(file)) return "database migration";
  if (/backend\/app\/api\/routes\//.test(file)) return "API route";
  if (/backend\/app\/models\//.test(file)) return "data model";
  if (/backend\/app\/schemas\//.test(file)) return "validation / API schema";
  if (/backend\/app\/services\//.test(file)) return "business logic";
  if (/frontend\/src\/pages\//.test(file)) return "UI page";
  if (/frontend\/src\/components\//.test(file)) return "UI component";
  if (/frontend\/src\/(api|hooks|types|lib|utils)\//.test(file)) return "frontend data layer";
  return "source";
}

function classifyChange(files, commits, cfg) {
  const kinds = new Set(files.map((f) => f.kind));
  const nonTrivial = files.filter((f) => !["test", "configuration", "documentation"].includes(f.kind));
  const reasons = [];
  if (!nonTrivial.length) {
    if ([...kinds].every((k) => k === "test")) return { type: "TEST-ONLY CHANGE", reasons: ["Only test or QA-tooling files changed."] };
    return { type: "CONFIGURATION CHANGE", reasons: ["Only configuration or documentation changed (no application code)."] };
  }
  const newApis = files.flatMap((f) => f.endpoints.added);
  const newRouteFile = files.some((f) => f.status === "A" && f.kind === "API route");
  const newPage = files.some((f) => f.status === "A" && f.kind === "UI page");
  const newTables = files.some((f) => f.kind === "database migration" && f.status === "A" && /create_table/.test(f.excerpt || ""));
  const addedShare = nonTrivial.filter((f) => f.status === "A").length / nonTrivial.length;
  if (newRouteFile || newPage || newTables || (newApis.length && addedShare >= 0.5)) {
    if (newRouteFile) reasons.push("New API route module.");
    if (newPage) reasons.push("New UI page.");
    if (newTables) reasons.push("Migration creates tables.");
    if (newApis.length) reasons.push(`${newApis.length} new endpoint(s).`);
    return { type: "NEW FEATURE", reasons };
  }
  const subjects = commits.map((c) => c.subject).join("\n");
  if (new RegExp(cfg.bugFixPattern, "i").test(subjects) && !newApis.length) return { type: "BUG FIX", reasons: ["Commit message describes a fix and no endpoints were added."] };
  if (nonTrivial.every((f) => f.status === "R") || (new RegExp(cfg.refactorPattern, "i").test(subjects) && !newApis.length && !kinds.has("database migration")))
    return { type: "REFACTORING", reasons: ["Renames/restructuring without new endpoints or schema changes (from file status and commit message)."] };
  reasons.push(`Changed: ${[...kinds].join(", ")}.`);
  if (newApis.length) reasons.push(`${newApis.length} new endpoint(s) in an existing module.`);
  return { type: "MODIFIED FEATURE", reasons };
}

function riskFor(moduleId, type, files, deps) {
  let risk = { "NEW FEATURE": "High", "MODIFIED FEATURE": "Medium", "BUG FIX": "Medium", REFACTORING: "Medium", "CONFIGURATION CHANGE": "Low", "TEST-ONLY CHANGE": "Low", "UNKNOWN CHANGE": "High" }[type];
  if (CRITICAL.has(moduleId) && !["CONFIGURATION CHANGE", "TEST-ONLY CHANGE"].includes(type)) risk = maxRisk(risk, "High");
  if (files.some((f) => f.kind === "database migration")) risk = "Critical";
  if (files.some((f) => f.endpoints.removed.length)) risk = maxRisk(risk, "High");
  if (deps.some((d) => !d.file.startsWith("spendwise-qa-agent/")) && moduleId === "PLAT") risk = maxRisk(risk, "High");
  return risk;
}

/** Detect and analyse changes. Returns the Change Impact Report (also written to reports/json). */
export function detectChanges({ base, head, eventName = "local", prId = null, branch, sha, before, changedFiles, workingTree, write = true } = {}) {
  const cfg = pipelineConfig();
  const dc = cfg.changeDetection;
  const local = workingTree ?? (eventName === "local");
  const rev = resolveRevisions({ base, head, eventName, defaultBranch: cfg.defaultBranch, before, workingTree: local });
  log.step(`Change detection: ${eventName} ${rev.base.slice(0, 10)}..${local ? "working tree" : rev.head.slice(0, 10)}`);

  let changes = listChanges(rev.base, rev.head, local);
  if (Array.isArray(changedFiles) && changedFiles.length) {
    const wanted = new Set(changedFiles);
    const known = new Map(changes.map((c) => [c.file, c]));
    changes = [...wanted].map((f) => known.get(f) || { status: fs.existsSync(path.join(REPO_ROOT, f)) ? "M" : "D", file: f });
  }
  const commits = git(["log", "--format=%H%x09%s", `${rev.base}..${rev.head}`], { allowFail: true }).split("\n").filter(Boolean)
    .map((l) => { const [h, ...s] = l.split("\t"); return { sha: h, subject: s.join("\t") }; });

  const files = changes.map((c) => {
    const kind = fileKind(c.file, dc);
    const details = diffDetails(rev.base, rev.head, c.file, local, c.status);
    const excerpt = kind === "database migration" ? contentAt(rev.head, c.file, local).slice(0, 4000) : undefined;
    return { ...c, kind, modules: moduleFor(c.file).map((m) => m.id), endpoints: endpointDiff(rev.base, rev.head, c.file, local), ...details, excerpt };
  });
  const deps = dependencyChanges(rev.base, rev.head, files, local);

  const specs = featureSpecs();
  const byModule = new Map();
  for (const f of files) {
    const ids = f.file.startsWith("spendwise-qa-agent/") ? ["QA"] : f.modules.length ? f.modules : f.kind === "test" ? ["QA"] : ["configuration", "documentation"].includes(f.kind) ? ["CONFIG"] : ["UNMAPPED"];
    for (const id of ids) {
      if (!byModule.has(id)) byModule.set(id, []);
      byModule.get(id).push(f);
    }
  }

  const features = [...byModule.entries()].map(([id, fs_]) => {
    const mod = MODULES.find((m) => m.id === id);
    const cls = id === "UNMAPPED" ? { type: "UNKNOWN CHANGE", reasons: ["Files not mapped to any known module."] }
      : id === "QA" ? { type: "TEST-ONLY CHANGE", reasons: ["QA agent, automation or test-case files only (no application code)."] }
      : classifyChange(fs_, commits, dc);
    const spec = Object.values(specs).find((s) => s.moduleIds.includes(id));
    const risk = riskFor(id, cls.type, fs_, deps);
    return {
      featureId: id, featureName: mod?.name || { QA: "QA automation / tests", CONFIG: "Configuration & documentation", UNMAPPED: "Unmapped files" }[id] || id,
      changeType: cls.type, classificationReasons: cls.reasons, riskLevel: risk,
      changedFiles: fs_.map((f) => ({ status: f.status, file: f.file, kind: f.kind, linesAdded: f.added, linesRemoved: f.removed })),
      changedFunctions: [...new Set(fs_.flatMap((f) => f.functions))].slice(0, 40),
      endpoints: { added: fs_.flatMap((f) => f.endpoints.added), removed: fs_.flatMap((f) => f.endpoints.removed) },
      schemaChanges: fs_.filter((f) => ["database migration", "data model"].includes(f.kind)).map((f) => f.file),
      validationChanges: fs_.filter((f) => f.kind === "validation / API schema").map((f) => f.file),
      businessRuleChanges: fs_.filter((f) => f.kind === "business logic").map((f) => f.file),
      requirementSpec: spec ? rel(p("knowledge-base", "requirements", `${spec.featureId}.json`)) : null,
      requirementIds: spec ? spec.requirements.map((r) => r.id) : [],
      existingBackendTests: mod?.tests || [],
      regressionModules: DEPENDENTS[id] || [],
    };
  });

  // Regression scope and whether the analysis is certain enough to stay targeted.
  const appFeatures = features.filter((f) => !["QA", "CONFIG"].includes(f.featureId));
  const broaden = [];
  if (features.some((f) => f.changeType === "UNKNOWN CHANGE")) broaden.push("UNKNOWN CHANGE");
  if (deps.some((d) => !d.file.startsWith("spendwise-qa-agent/"))) broaden.push("dependency change");
  if (byModule.has("PLAT")) broaden.push("platform change");
  const noSpec = appFeatures.filter((f) => !f.requirementSpec && !["CONFIGURATION CHANGE", "TEST-ONLY CHANGE"].includes(f.changeType));
  if (noSpec.length) broaden.push("feature without requirement spec");
  const full = broaden.some((b) => dc.broadenToFullRegressionWhen.includes(b));
  const regressionModules = [...new Set(appFeatures.flatMap((f) => [f.featureId, ...f.regressionModules]))];
  const overallRisk = features.reduce((r, f) => maxRisk(r, f.riskLevel), "Low");

  const report = {
    generatedAt: new Date().toISOString(),
    event: { name: eventName, prId, branch: branch || git(["rev-parse", "--abbrev-ref", "HEAD"], { allowFail: true }), commit: sha || git(["rev-parse", rev.head], { allowFail: true }) },
    base: rev.base, head: rev.head, includesWorkingTree: local, revisionNotes: rev.notes,
    commits, changedFiles: files.map((f) => ({ status: f.status, file: f.file, from: f.from, kind: f.kind, modules: f.modules, linesAdded: f.added, linesRemoved: f.removed })),
    dependencyChanges: deps,
    features: features.sort((a, b) => RISK.indexOf(b.riskLevel) - RISK.indexOf(a.riskLevel)),
    affectedModules: [...new Set(appFeatures.map((f) => f.featureId))],
    riskLevel: overallRisk,
    regression: { full, reasons: broaden, modules: regressionModules },
    coverageGaps: noSpec.map((f) => `${f.featureId} (${f.featureName}): no requirement spec in knowledge-base/requirements, so no test cases are generated for it (requirements are not invented). ${f.existingBackendTests.length ? `Existing backend tests: ${f.existingBackendTests.join(", ")}.` : ""}`),
    assumptions: [
      "Requirements come from knowledge-base/requirements/*.json (built from README, user guide and code validation); there are no user stories in the repository.",
      "Module mapping uses path patterns (agent/lib/discover.mjs); a file can affect several modules.",
      "Change type is inferred from file status, endpoints, migrations and commit messages; it is a heuristic, shown with its reasons.",
    ],
  };
  report.recommendedTests = recommendTests(report);

  if (write) {
    const stamp = nowStamp();
    writeJson(p("reports", "json", `impact-analysis-${stamp}.json`), report);
    writeJson(p("reports", "json", "impact-analysis-latest.json"), report);
    writeText(p("reports", "json", "impact-analysis-latest.md"), impactMarkdown(report));
    writeText(p("reports", "json", `impact-analysis-${stamp}.md`), impactMarkdown(report));
  }
  for (const f of report.features.slice(0, 10)) log.info(`${f.featureId.padEnd(8)} ${f.changeType.padEnd(20)} risk ${f.riskLevel.padEnd(8)} ${f.changedFiles.length} file(s)`);
  log.ok(`Risk ${overallRisk}; regression ${full ? `FULL (${broaden.join(", ")})` : `targeted: ${regressionModules.join(", ") || "none"}`}`);
  return report;
}

function recommendTests(r) {
  const recs = ["Smoke tests (@smoke) on every event."];
  for (const f of r.features) {
    if (f.changeType === "TEST-ONLY CHANGE") recs.push("Validate automation (type check + discovery) and run the changed tests.");
    else if (f.changeType === "CONFIGURATION CHANGE") recs.push("Smoke tests; full regression if dependencies changed.");
    else if (f.requirementSpec) recs.push(`${f.featureId}: all generated test cases (${f.changeType.toLowerCase()}).`);
  }
  if (r.regression.full) recs.push(`Full regression (${r.regression.reasons.join(", ")}).`);
  else if (r.regression.modules.length) recs.push(`Impacted regression for modules: ${r.regression.modules.join(", ")}.`);
  if (r.coverageGaps.length) recs.push("Write requirement specs for modules without one (see coverage gaps).");
  return [...new Set(recs)];
}

function impactMarkdown(r) {
  const rows = (pairs) => [`| Field | Value |`, `|---|---|`, ...pairs.map(([k, v]) => `| ${k} | ${String(v ?? "").replace(/\|/g, "\\|").replace(/\n/g, "<br>")} |`)];
  return [
    `# Change Impact Report`, ``,
    ...rows([
      ["Commit ID", r.event.commit], ["Branch Name", r.event.branch], ["Pull Request ID", r.event.prId ?? "–"], ["Event", r.event.name],
      ["Compared", `${r.base.slice(0, 12)}..${r.includesWorkingTree ? "working tree" : r.head.slice(0, 12)}`],
      ["Changed Files", r.changedFiles.length], ["Affected Features", r.features.map((f) => `${f.featureId} (${f.changeType})`).join(", ")],
      ["Affected Modules", r.affectedModules.join(", ") || "none"], ["Risk Level", `**${r.riskLevel}**`],
      ["Recommended Tests", r.recommendedTests.join("<br>")],
      ["Regression Impact", r.regression.full ? `Full regression: ${r.regression.reasons.join(", ")}` : `Targeted: ${r.regression.modules.join(", ") || "none"}`],
    ]), ``,
    ...r.features.flatMap((f) => [
      `## ${f.featureId} – ${f.featureName}: ${f.changeType} (risk ${f.riskLevel})`, ``, ...f.classificationReasons.map((x) => `- ${x}`),
      ...(f.endpoints.added.length ? [`- New endpoints: ${f.endpoints.added.map((e) => "`" + e + "`").join(", ")}`] : []),
      ...(f.endpoints.removed.length ? [`- Removed endpoints: ${f.endpoints.removed.map((e) => "`" + e + "`").join(", ")}`] : []),
      ...(f.schemaChanges.length ? [`- Schema: ${f.schemaChanges.join(", ")}`] : []),
      ...(f.validationChanges.length ? [`- Validation: ${f.validationChanges.join(", ")}`] : []),
      ...(f.changedFunctions.length ? [`- Functions/components: ${f.changedFunctions.slice(0, 20).join(", ")}`] : []),
      `- Requirement spec: ${f.requirementSpec || "none"}`, ``,
      ...f.changedFiles.map((c) => `  - ${c.status} ${c.file} (${c.kind}, +${c.linesAdded}/-${c.linesRemoved})`), ``,
    ]),
    ...(r.dependencyChanges.length ? [`## Dependency changes`, ...r.dependencyChanges.map((d) => `- ${d.file}: ${d.change} ${d.package}`), ``] : []),
    ...(r.coverageGaps.length ? [`## Coverage gaps`, ...r.coverageGaps.map((g) => `- ${g}`), ``] : []),
    ...(r.revisionNotes.length ? [`## Revision notes`, ...r.revisionNotes.map((n) => `- ${n}`), ``] : []),
    `## Assumptions`, ...r.assumptions.map((a) => `- ${a}`), ``,
  ].join("\n");
}

/** Back-compatible entry point for the `analyze-feature` command. */
export function analyzeFeature({ base, feature } = {}) {
  const report = detectChanges({ base, eventName: "local" });
  if (feature) report.features = report.features.filter((f) => f.featureId === feature);
  log.ok(`Impact report: ${rel(p("reports", "json", "impact-analysis-latest.md"))}`);
  return report;
}
