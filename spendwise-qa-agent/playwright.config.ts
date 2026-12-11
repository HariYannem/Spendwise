// Playwright configuration for the Spendwise QA agent. The agent (agent/cli.mjs) sets QA_RUN_ID and
// picks projects/grep per execution mode; running `npx playwright test` directly also works.
import fs from "node:fs";
import path from "node:path";
import { defineConfig, devices } from "@playwright/test";
import { AGENT_ROOT, ENV } from "./automation/helpers/env";

const exec = JSON.parse(fs.readFileSync(path.join(AGENT_ROOT, "config", "execution-config.json"), "utf8"));
const pipeline = JSON.parse(fs.readFileSync(path.join(AGENT_ROOT, "config", "qa-pipeline-config.json"), "utf8"));
const isCI = !!process.env.CI;
const runId = process.env.QA_RUN_ID || "adhoc";

const API_TESTS = [/\.api\.spec\.ts$/, /transactions\.regression\.spec\.ts$/];
const UI_TESTS = [/\.e2e\.spec\.ts$/, /ui\.regression\.spec\.ts$/];
// Files that failed automation validation (set by the agent) are never loaded.
const QUARANTINE = (process.env.QA_QUARANTINE || "").split(",").filter(Boolean).map((f) => path.resolve(AGENT_ROOT, f));
// The CI validation canary (a deliberately failing test) only runs when explicitly enabled.
const IGNORE = [...QUARANTINE, ...(process.env.QA_VALIDATION_CANARY === "1" ? [] : ["**/ci-validation/**"])];
const retries = Math.min(isCI ? exec.retries.ci : exec.retries.local, pipeline.execution.maxRetries);

export default defineConfig({
  testDir: "./automation/tests",
  testIgnore: IGNORE,
  globalTimeout: pipeline.execution.globalTimeoutMinutes * 60_000,
  outputDir: `./evidence/test-results/${runId}`,
  fullyParallel: true,
  forbidOnly: isCI,
  retries,
  workers: isCI ? exec.workers.ci : exec.workers.local,
  timeout: exec.timeouts.testMs,
  expect: { timeout: exec.timeouts.expectMs },
  globalSetup: "./automation/helpers/global-setup.ts",
  globalTeardown: "./automation/helpers/global-teardown.ts",
  reporter: [
    ["list"],
    ["json", { outputFile: `reports/json/playwright-${runId}.json` }],
    ["junit", { outputFile: `reports/junit/results-${runId}.xml` }],
    ["html", { outputFolder: `reports/html/playwright-${runId}`, open: "never" }],
    ["allure-playwright", { resultsDir: "reports/allure/allure-results", detail: false, suiteTitle: false }],
  ],
  use: {
    baseURL: ENV.baseUrl,
    screenshot: exec.artifacts.screenshots,
    trace: exec.artifacts.trace,
    video: exec.artifacts.video,
    actionTimeout: 10_000,
    navigationTimeout: 20_000,
    viewport: { width: 1360, height: 900 },
  },
  projects: [
    { name: "api", testMatch: API_TESTS },
    { name: "chromium", testMatch: UI_TESTS, use: { ...devices["Desktop Chrome"], viewport: { width: 1360, height: 900 } } },
    { name: "firefox", testMatch: UI_TESTS, grep: /@crossbrowser/, use: { ...devices["Desktop Firefox"], viewport: { width: 1360, height: 900 } } },
    { name: "webkit", testMatch: UI_TESTS, grep: /@crossbrowser/, use: { ...devices["Desktop Safari"], viewport: { width: 1360, height: 900 } } },
  ],
});
