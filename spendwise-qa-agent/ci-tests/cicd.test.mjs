// Unit tests for the CI/CD integration (no running app needed): node --test ci-tests/
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { test } from "node:test";
import { buildPlan, casesInFiles, resolveInputs } from "../agent/cicd/adapter.mjs";
import { clean, MARKER, renderPrComment, validateResult } from "../agent/cicd/pr-comment.mjs";
import { aiHypotheses } from "../agent/lib/ai.mjs";
import { detectChanges } from "../agent/lib/impact.mjs";
import { AGENT_ROOT, REPO_ROOT, git } from "../agent/lib/util.mjs";

const HEAD = git(["rev-parse", "HEAD"]);
const tmp = (name, content) => { const f = path.join(fs.mkdtempSync(path.join(os.tmpdir(), "qa-ci-")), name); fs.writeFileSync(f, content); return f; };

// ------------------------------------------------------------ inputs and event mapping

test("GitHub push to a feature branch maps to event push with before..sha", () => {
  const event = tmp("event.json", JSON.stringify({ before: "a".repeat(40) }));
  const i = resolveInputs([], { GITHUB_ACTIONS: "true", GITHUB_EVENT_NAME: "push", GITHUB_EVENT_PATH: event, GITHUB_SHA: HEAD, GITHUB_REF_NAME: "featuredev", GITHUB_WORKSPACE: REPO_ROOT, GITHUB_REPOSITORY: "o/r", GITHUB_RUN_ID: "42", CI: "true" });
  assert.equal(i.event, "push");
  assert.equal(i.commitSha, HEAD);
  assert.equal(i.before, "a".repeat(40));
  assert.equal(i.environment, "ci");
  assert.equal(i.ci.runUrl, "https://github.com/o/r/actions/runs/42");
});

test("push to main is treated as a merge (post-merge validation)", () => {
  const i = resolveInputs([], { GITHUB_ACTIONS: "true", GITHUB_EVENT_NAME: "push", GITHUB_SHA: HEAD, GITHUB_REF_NAME: "main", GITHUB_WORKSPACE: REPO_ROOT });
  assert.equal(i.event, "merge");
});

test("pull_request payload gives PR id, head/base SHAs and fork flag", () => {
  const event = tmp("event.json", JSON.stringify({ pull_request: { number: 7, head: { sha: HEAD, ref: "feat", repo: { full_name: "someone/fork" } }, base: { sha: "b".repeat(40), ref: "main" } } }));
  const i = resolveInputs([], { GITHUB_ACTIONS: "true", GITHUB_EVENT_NAME: "pull_request", GITHUB_EVENT_PATH: event, GITHUB_SHA: "c".repeat(40), GITHUB_REPOSITORY: "o/r", GITHUB_WORKSPACE: REPO_ROOT });
  assert.equal(i.event, "pull_request");
  assert.equal(i.prId, 7);
  assert.equal(i.commitSha, HEAD, "the PR head is tested and reported, not the merge ref");
  assert.equal(i.baseSha, "b".repeat(40));
  assert.equal(i.branch, "feat");
  assert.equal(i.ci.fork, true);
});

test("workflow_dispatch maps to manual; --input JSON and flags are honoured", () => {
  const input = tmp("in.json", JSON.stringify({ mode: "smoke", prId: 3, changedFiles: ["README.md"] }));
  const i = resolveInputs(["--input", input, "--env", "local"], { GITHUB_ACTIONS: "true", GITHUB_EVENT_NAME: "workflow_dispatch", GITHUB_SHA: HEAD, GITHUB_REF_NAME: "x", GITHUB_WORKSPACE: REPO_ROOT });
  assert.equal(i.event, "manual");
  assert.equal(i.mode, "smoke");
  assert.equal(i.prId, 3);
  assert.deepEqual(i.changedFiles, ["README.md"]);
});

test("the adapter refuses to operate on another repository path", () => {
  assert.throws(() => resolveInputs(["--repo", os.tmpdir()], {}), /not the repository this agent belongs to/);
});

test("unknown mode is rejected", () => {
  assert.throws(() => resolveInputs(["--mode", "everything"], {}), /Unknown mode/);
});

// ------------------------------------------------------------ change classification

const detect = (files) => detectChanges({ base: HEAD, head: HEAD, eventName: "pull_request", changedFiles: files, workingTree: false, write: false });

test("documentation-only change is CONFIGURATION CHANGE and stays targeted", () => {
  const r = detect(["README.md"]);
  assert.deepEqual(r.features.map((f) => [f.featureId, f.changeType]), [["CONFIG", "CONFIGURATION CHANGE"]]);
  assert.equal(r.regression.full, false);
  assert.deepEqual(r.affectedModules, []);
});

test("QA agent files are TEST-ONLY, never mapped to the product module they test", () => {
  const r = detect(["spendwise-qa-agent/automation/tests/api/tags-crud.api.spec.ts"]);
  assert.deepEqual(r.features.map((f) => f.changeType), ["TEST-ONLY CHANGE"]);
});

test("unmapped file is UNKNOWN CHANGE and broadens to full regression", () => {
  const r = detect(["some/unmapped/file.xyz"]);
  assert.equal(r.features[0].changeType, "UNKNOWN CHANGE");
  assert.equal(r.regression.full, true);
  assert.ok(r.regression.reasons.includes("UNKNOWN CHANGE"));
});

test("tags backend change maps to TAG with a requirement spec and its dependents", () => {
  const r = detect(["backend/app/services/tag_service.py"]);
  const tag = r.features.find((f) => f.featureId === "TAG");
  assert.ok(tag, "TAG feature detected");
  assert.match(tag.requirementSpec, /TAG\.json$/);
  assert.ok(r.regression.modules.includes("TAG"));
  assert.ok(["Medium", "High", "Critical"].includes(r.riskLevel));
});

// ------------------------------------------------------------ plan selection

const impactFor = (type, full = false) => ({
  features: type ? [{ featureId: "TAG", changeType: type }] : [{ featureId: "CONFIG", changeType: "CONFIGURATION CHANGE" }],
  regression: { full, reasons: full ? ["platform change"] : [], modules: type ? ["TAG"] : [] },
  changedFiles: [],
});
const inputs = (mode = "auto", event = "pull_request") => ({ mode, event });
const everyCaseOnce = (plan) => {
  const seen = plan.phases.filter((ph) => ph.grep !== null).flatMap((ph) => ph.caseIds);
  assert.equal(seen.length, new Set(seen).size, "a test case is planned in more than one phase");
};

test("new feature PR: smoke, new-feature, impacted regression and API phases; no case twice", () => {
  const plan = buildPlan({ impact: impactFor("NEW FEATURE"), inputs: inputs(), features: ["TAG"] });
  assert.deepEqual(plan.phases.map((p) => p.name), ["C-smoke", "D-new-feature", "F-impacted-regression", "G-api-integration"]);
  assert.equal(plan.scope, "impacted");
  everyCaseOnce(plan);
});

test("modified feature uses the modified-feature phase instead", () => {
  const plan = buildPlan({ impact: impactFor("MODIFIED FEATURE"), inputs: inputs(), features: ["TAG"] });
  assert.ok(plan.phases.some((p) => p.name === "E-modified-feature"));
  assert.ok(!plan.phases.some((p) => p.name === "D-new-feature"));
});

test("docs-only change runs smoke only (no unrelated regression)", () => {
  const plan = buildPlan({ impact: impactFor(null), inputs: inputs(), features: ["TAG"] });
  assert.deepEqual(plan.phases.map((p) => p.name), ["C-smoke"]);
});

test("uncertain change (full regression) runs smoke then everything else", () => {
  const plan = buildPlan({ impact: impactFor("MODIFIED FEATURE", true), inputs: inputs(), features: ["TAG"] });
  assert.deepEqual(plan.phases.map((p) => p.name), ["C-smoke", "H-full-regression"]);
  assert.match(plan.scopeReason, /platform change/);
});

test("merge to main uses the full scope with all browsers", () => {
  const plan = buildPlan({ impact: impactFor("MODIFIED FEATURE"), inputs: inputs("auto", "merge"), features: ["TAG"] });
  assert.equal(plan.scope, "full");
  assert.deepEqual(plan.projects, ["api", "chromium", "firefox", "webkit"]);
});

test("quarantined cases are never planned", () => {
  const all = buildPlan({ impact: impactFor("NEW FEATURE"), inputs: inputs(), features: ["TAG"] });
  const victim = all.phases.find((p) => p.name === "D-new-feature").caseIds[0];
  const plan = buildPlan({ impact: impactFor("NEW FEATURE"), inputs: inputs(), features: ["TAG"], quarantinedCaseIds: [victim] });
  assert.ok(!plan.selectedCaseIds.includes(victim));
  assert.ok(plan.quarantinedCaseIds.includes(victim));
});

test("casesInFiles resolves tc() keys to full test case ids", () => {
  const ids = casesInFiles(["automation/tests/e2e/tags-page.e2e.spec.ts"], ["TAG"]);
  assert.ok(ids.includes("TC-TAG-UI-CREATE-TRIP"));
});

// ------------------------------------------------------------ PR comment

const sample = () => ({
  schemaVersion: 1, generatedAt: "2026-12-11T00:00:00Z",
  trace: { commitSha: "9194f2519ddfbbf3f6bbbf98e6afe1c8dd4b8cad", branch: "feat", prId: 7, event: "pull_request", ciRunId: "42", ciRunUrl: "https://github.com/o/r/actions/runs/42" },
  input: { environment: "ci" },
  featureAnalysis: { riskLevel: "High", changedFiles: 3, features: [{ id: "TAG", name: "Tags & Trips", changeType: "NEW FEATURE" }] },
  execution: { scope: "impacted", projects: ["api"], environmentHealthy: true, phases: [{ name: "F-impacted-regression", status: "Executed", failed: 0 }],
    metrics: { inScope: 10, passed: 9, failed: 1, blocked: 0, skipped: 0, notRun: 0, flaky: 0, passRate: 90 } },
  failureAnalysis: { ai: { status: "disabled" }, failures: [{ testCaseId: "TC-1", project: "api", classification: "APPLICATION DEFECT", confidence: "High", actual: "boom @octocat <script>", ruleCategory: "Application Defect" }], openDefects: [{ severity: "High" }] },
  gate: { outcome: "FAIL", decision: "NOT READY", finalRecommendation: "NOT READY FOR RELEASE", reasons: ["Blocking gate G1 failed"] },
});

test("comment uses the template fields with real values", () => {
  const c = renderPrComment(sample());
  assert.ok(c.startsWith(MARKER));
  for (const f of ["SPENDWISE AUTONOMOUS QA REPORT", "**Build:**", "**Commit:**", "**Environment:**", "**New Features:**", "**Modified Features:**", "Total Tests", "Pass Rate", "**Critical Defects:**", "**High-Severity Defects:** 1", "**Regression Status:**", "QA Recommendation: NOT READY FOR RELEASE", "**Detailed Report:**", "**Pipeline Execution Link:** https://github.com/o/r/actions/runs/42"]) {
    assert.ok(c.includes(f), `missing ${f}`);
  }
  assert.match(c, /\| 10 \| 9 \| 1 \| 0 \| 0 \| 0 \| 90% \|/);
});

test("comment neutralises mentions and markup from untrusted data", () => {
  const c = renderPrComment(sample());
  assert.ok(!c.includes("@octocat"));
  assert.ok(!c.includes("<script>"));
  assert.equal(clean("a|b`c"), "a\\|b\\`c");
});

test("invalid or forged JSON shows no results", () => {
  const bad = { ...sample(), gate: { outcome: "PASS!!", finalRecommendation: "SHIP IT" } };
  assert.ok(validateResult(bad).length);
  const c = renderPrComment(bad);
  assert.match(c, /could not be validated/);
  assert.ok(!c.includes("| 10 |"));
});

test("links not pointing at this GitHub run are dropped", () => {
  const r = sample();
  r.trace.ciRunUrl = "https://evil.example/actions/runs/1";
  assert.ok(!renderPrComment(r).includes("evil.example"));
});

test("unexecuted runs never show numbers as results", () => {
  const r = sample();
  delete r.execution.metrics;
  assert.match(renderPrComment(r), /not executed/);
});

test("stale result for an older commit is refused by the CLI (exit 3)", () => {
  const f = tmp("qa-result.json", JSON.stringify(sample()));
  const out = spawnSync(process.execPath, [path.join(AGENT_ROOT, "agent/cicd/pr-comment.mjs"), f, "--expect-sha", "a".repeat(40)], { encoding: "utf8" });
  assert.equal(out.status, 3);
  assert.match(out.stderr, /Stale result/);
});

// ------------------------------------------------------------ AI fallback

test("AI unavailable falls back to rules without failing", async () => {
  const saved = { ...process.env };
  try {
    delete process.env.QA_AI;
    process.env.ANTHROPIC_API_KEY = "sk-ant-invalid-for-test";
    process.env.ANTHROPIC_BASE_URL = "http://127.0.0.1:9"; // nothing listens on the discard port
    const r = await aiHypotheses([{ testCaseId: "TC-X", title: "t", project: "api", category: "Application Defect", error: "e", attempts: [] }]);
    assert.equal(r.status, "unavailable");
    assert.equal(r.policy, "fallback-to-rules");
    assert.deepEqual(r.analyses, {});
  } finally {
    process.env = saved;
  }
});

test("AI is disabled (not failed) when no credentials exist, e.g. fork PRs", async () => {
  const saved = { ...process.env };
  try {
    for (const k of ["ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE", "QA_AI"]) delete process.env[k];
    const r = await aiHypotheses([{ testCaseId: "TC-X", title: "t", project: "api", error: "e" }]);
    assert.equal(r.status, "disabled");
  } finally {
    process.env = saved;
  }
});

// ------------------------------------------------------------ workflow static checks (no actionlint available)

const wf = (n) => fs.readFileSync(path.join(REPO_ROOT, ".github", "workflows", n), "utf8");

test("every action is pinned to a full commit SHA", () => {
  for (const n of ["spendwise-ai-qa.yml", "spendwise-ai-qa-report.yml"]) {
    for (const m of wf(n).matchAll(/uses:\s*([^\s#]+)/g)) assert.match(m[1], /@[0-9a-f]{40}$/, `${n}: ${m[1]} is not SHA-pinned`);
  }
});

test("least privilege: QA run is read-only; only the report workflow can write", () => {
  const qa = wf("spendwise-ai-qa.yml");
  assert.match(qa, /^permissions:\n {2}contents: read$/m);
  assert.ok(!/:\s*write/.test(qa), "the workflow that runs PR code must not have write permissions");
  assert.ok(!qa.includes("pull_request_target"), "pull_request_target with PR code is unsafe");
  assert.match(qa, /persist-credentials: false/);
  const rep = wf("spendwise-ai-qa-report.yml");
  assert.match(rep, /^permissions: \{\}$/m);
  assert.match(rep, /workflow_run:/);
  assert.ok(!/ref:\s*\$\{\{\s*github\.event\.workflow_run/.test(rep), "report workflow must not check out PR code");
});

test("untrusted PR fields are never interpolated into shell scripts", () => {
  for (const n of ["spendwise-ai-qa.yml", "spendwise-ai-qa-report.yml"]) {
    const text = wf(n);
    for (const bad of ["pull_request.title", "pull_request.body", "head_commit.message", "pull_request.head.ref", "workflow_run.head_branch }}\""]) {
      const lines = text.split("\n").filter((l) => l.includes(bad) && !/^\s*(group|#)/.test(l.trim()) && !l.includes("group:"));
      assert.equal(lines.length, 0, `${n} interpolates ${bad}: ${lines.join(" / ")}`);
    }
  }
});

test("reports, artifacts and the gate step always run; timeouts and concurrency are set", () => {
  const qa = wf("spendwise-ai-qa.yml");
  const uploads = qa.split("\n- ").length && [...qa.matchAll(/- name: (Upload[^\n]*)\n\s+if: always\(\)/g)];
  assert.ok(uploads.length >= 4, "all upload steps use if: always()");
  assert.match(qa, /- name: Enforce quality gate\n\s+if: always\(\)/);
  assert.match(qa, /timeout-minutes: 60/);
  assert.match(qa, /cancel-in-progress:/);
  assert.match(qa, /retention-days: 14/);
});
