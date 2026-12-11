// Traceability: every automated test is declared with tc("<KEY>"), which takes its title, tags and
// requirement links from the generated test case (test-cases/**/<FEATURE>-*.json). The title starts
// with "[TC-...]" so results map back to test cases, requirements and defects.
import fs from "node:fs";
import path from "node:path";
import type { TestDetails } from "@playwright/test";
import { AGENT_ROOT } from "./env";

interface TestCase {
  "Test Case ID": string;
  Scenario: string;
  "Requirement IDs": string[];
  Priority: string;
  Severity: string;
  Tags: string[];
  "Test Data": string;
}

const cache = new Map<string, Map<string, TestCase>>();

function load(feature: string) {
  if (!cache.has(feature)) {
    const map = new Map<string, TestCase>();
    for (const folder of ["functional", "regression", "api", "integration"]) {
      const file = path.join(AGENT_ROOT, "test-cases", folder, `${feature}-${folder}.json`);
      if (!fs.existsSync(file)) continue;
      for (const c of JSON.parse(fs.readFileSync(file, "utf8")).cases as TestCase[]) map.set(c["Test Case ID"], c);
    }
    if (!map.size) throw new Error(`No generated test cases for ${feature}. Run: npm run generate-tests`);
    cache.set(feature, map);
  }
  return cache.get(feature)!;
}

export function testCase(id: string, feature = "TAG"): TestCase {
  const c = load(feature).get(id);
  if (!c) throw new Error(`Unknown test case ${id}. Regenerate test cases or fix the id.`);
  return c;
}

/** Returns [title, details] for test(...). `covers` lists extra case keys this test also evidences. */
export function tc(key: string, opts: { feature?: string; covers?: string[] } = {}): [string, TestDetails] {
  const feature = opts.feature ?? "TAG";
  const id = key.startsWith("TC-") ? key : `TC-${feature}-${key}`;
  const c = testCase(id, feature);
  const covers = (opts.covers ?? []).map((k) => (k.startsWith("TC-") ? k : `TC-${feature}-${k}`));
  covers.forEach((cid) => testCase(cid, feature));
  return [
    `[${id}] ${c.Scenario}`,
    {
      tag: c.Tags,
      annotation: [
        { type: "testCase", description: id },
        { type: "requirements", description: c["Requirement IDs"].join(",") },
        { type: "priority", description: c.Priority },
        { type: "severity", description: c.Severity },
        ...covers.map((cid) => ({ type: "covers", description: cid })),
      ],
    },
  ];
}
