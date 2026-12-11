#!/usr/bin/env node
// Spendwise QA agent command line. Each command maps to one phase; run commands chain
// run -> analyze failures -> release readiness -> reports.
import fs from "node:fs";
import { analyzeFailures, latestRun } from "./lib/analyze.mjs";
import { discover } from "./lib/discover.mjs";
import { computeMetrics, releaseReadiness } from "./lib/gates.mjs";
import { generateAutomation } from "./lib/generate-automation.mjs";
import { generateTests } from "./lib/generate-tests.mjs";
import { analyzeFeature, detectChanges } from "./lib/impact.mjs";
import { validateAutomation } from "./lib/validate.mjs";
import { generateReport } from "./lib/report.mjs";
import { appendHistory, run } from "./lib/run.mjs";
import { log, p, parseArgs } from "./lib/util.mjs";

const HELP = `Spendwise QA agent

Usage: npm run <command> -- [options]     (or: node agent/cli.mjs <command> [options])

  discover              Build the application knowledge base (modules, APIs, pages, tests)
  analyze-feature       Feature Impact Analysis of changes vs main (--base <ref>, --feature <ID>)
  generate-tests        Generate test cases from knowledge-base/requirements/<ID>.json (--feature TAG)
  generate-automation   Map test cases to scripts; stub the missing ones (--feature TAG)
  run-smoke             Run @smoke tests (api + chromium)
  run-feature-tests     Run every test for a feature (--feature TAG)
  run-regression        Run @regression tests
  run-all               Run everything incl. Firefox and WebKit
  run --mode <mode>     Any mode from config/execution-config.json (e.g. cross-browser, api, e2e)
  analyze-failures      Classify failures and write defect reports for the latest run
  generate-report       Rebuild HTML/JSON/CSV/Allure reports for the latest run
  release-readiness     Evaluate quality gates for the latest run

CI/CD:
  detect-changes        Change detection + impact report (--base <ref> --head <ref> --event <e> --changed-files a,b)
  validate-automation   Type check, safety scan, discovery and dependency check of the automation
  ci                    Full CI pipeline via the adapter (see docs/cicd.md; same flags as agent/cicd/adapter.mjs)
  pr-summary            Print the PR summary for reports/ci/qa-result.json

Options: --env <name> (default local; QA_ENV), --feature <ID> (default TAG; "none" = all features),
         --project <p1,p2> to override projects, --no-fail to exit 0 even if tests fail.`;

async function finish(runRecord, feature) {
  const analysis = await analyzeFailures(runRecord, { feature });
  const metrics = computeMetrics(runRecord, analysis, feature);
  const readiness = releaseReadiness(runRecord, analysis, metrics);
  return { analysis, metrics, readiness };
}

async function runMode(mode, args, feature) {
  // Fresh Allure results per run so the Allure report shows this run only.
  fs.rmSync(p("reports", "allure", "allure-results"), { recursive: true, force: true });
  const runRecord = await run({ mode, feature, envName: args.env, projects: args.project ? String(args.project).split(",") : undefined });
  const { analysis, metrics, readiness } = await finish(runRecord, feature);
  appendHistory({ runId: runRecord.runId, mode, feature, at: runRecord.startedAt, passRate: metrics.passRate, passed: metrics.passed,
    failed: metrics.failed, blocked: metrics.blocked, notRun: metrics.notRun, decision: readiness.decision });
  const out = generateReport({ runRecord, analysis, metrics, readiness, feature });
  log.step(`Summary: ${metrics.passed} passed, ${metrics.failed} failed, ${metrics.blocked} blocked, ${metrics.notRun} not run` +
    ` (of ${metrics.inScope} cases in scope) · pass rate ${metrics.passRate === null ? "n/a" : `${metrics.passRate}%`} · ${readiness.decision}`);
  log.info(`Open ${out.html}`);
  const bad = metrics.failed > 0 || metrics.blocked > 0 || !!runRecord.blockedReason;
  if (bad && !args["no-fail"]) process.exitCode = 1;
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  const cmd = args._[0];
  const feature = args.feature === "none" ? null : args.feature || "TAG";
  switch (cmd) {
    case "discover": return discover();
    case "analyze-feature": return analyzeFeature({ base: args.base, feature: args.feature });
    case "generate-tests": return generateTests({ feature });
    case "generate-automation": return generateAutomation({ feature });
    case "run-smoke": return runMode("smoke", args, feature);
    case "run-feature-tests": return runMode("feature", args, feature);
    case "run-regression": return runMode("regression", args, feature);
    case "run-all": return runMode("all", args, feature);
    case "run": return runMode(args.mode || "feature", args, feature);
    case "analyze-failures": return analyzeFailures(latestRun(), { feature: latestRun().feature || feature });
    case "detect-changes": return detectChanges({ base: args.base, head: args.head, eventName: args.event || "local",
      changedFiles: args["changed-files"] ? String(args["changed-files"]).split(",") : undefined });
    case "validate-automation": {
      const v = validateAutomation();
      if (v.status === "FAILED") process.exitCode = 1;
      return;
    }
    case "ci":
    case "pr-summary": {
      const { spawnSync } = await import("node:child_process");
      const script = cmd === "ci" ? p("agent", "cicd", "adapter.mjs") : p("agent", "cicd", "pr-comment.mjs");
      const rest = cmd === "ci" ? process.argv.slice(3) : [args._[1] || p("reports", "ci", "qa-result.json")];
      const r = spawnSync(process.execPath, [script, ...rest], { stdio: "inherit" });
      process.exitCode = r.status ?? 1;
      return;
    }
    case "release-readiness":
    case "generate-report": {
      const runRecord = latestRun();
      const f = runRecord.feature || feature;
      const { analysis, metrics, readiness } = await finish(runRecord, f);
      if (cmd === "generate-report") generateReport({ runRecord, analysis, metrics, readiness, feature: f });
      else console.log(`Outcome: ${readiness.outcome} · ${readiness.finalRecommendation}`);
      return;
    }
    default:
      console.log(HELP);
      if (cmd && cmd !== "help") process.exitCode = 2;
  }
}

main().catch((err) => {
  console.error(`\n✖ ${err.message}`);
  process.exitCode = 1;
});
