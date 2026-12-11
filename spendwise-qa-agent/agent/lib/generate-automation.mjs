// Phase 4: map test cases to automation scripts. Automated cases are found by their "[TC-...]" id in
// test titles (tests are declared with tc("<KEY>")) or by a `covers` annotation. Cases with no script
// get a reviewable test.fixme stub in automation/tests/generated/ so the gap is visible and runs as
// "skipped", never as passed. Stubs are never overwritten once a human edits them (marker line).
import fs from "node:fs";
import path from "node:path";
import { loadCases } from "./generate-tests.mjs";
import { log, p, rel, writeJson, writeText } from "./util.mjs";

const STUB_MARKER = "// qa-agent: generated stub - delete this line once you implement the test";

function scanScripts() {
  const root = p("automation", "tests");
  const files = [];
  const walk = (dir) => {
    for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
      const f = path.join(dir, e.name);
      if (e.isDirectory()) walk(f);
      else if (/\.spec\.ts$/.test(e.name)) files.push(f);
    }
  };
  walk(root);
  const found = new Map(); // case id -> [files]
  const addFound = (id, f) => found.set(id, [...new Set([...(found.get(id) || []), rel(f)])]);
  for (const f of files) {
    const src = fs.readFileSync(f, "utf8");
    if (src.includes(STUB_MARKER)) continue;
    for (const m of src.matchAll(/tc\("([A-Z0-9-]+)"(?:,\s*\{[^}]*covers:\s*\[([^\]]*)\])?/g)) {
      const id = m[1].startsWith("TC-") ? m[1] : `TC-TAG-${m[1]}`;
      addFound(id, f);
      for (const c of (m[2] || "").matchAll(/"([A-Z0-9-]+)"/g)) addFound(c[1].startsWith("TC-") ? c[1] : `TC-TAG-${c[1]}`, f);
    }
    // Data-driven validation spec: every id in its data file is a test.
    if (/TAG-validation-cases\.json/.test(src)) {
      const data = JSON.parse(fs.readFileSync(p("automation", "test-data", "TAG-validation-cases.json"), "utf8"));
      data.forEach((c) => addFound(c.id, f));
    }
  }
  return found;
}

export function generateAutomation({ feature = "TAG" } = {}) {
  log.step(`Mapping ${feature} test cases to automation`);
  const cases = loadCases(feature);
  if (!cases.length) throw new Error("No test cases. Run generate-tests first.");
  const found = scanScripts();
  const mapping = cases.map((c) => ({
    testCaseId: c["Test Case ID"], scenario: c.Scenario, requirements: c["Requirement IDs"],
    scripts: found.get(c["Test Case ID"]) || [], automated: found.has(c["Test Case ID"]),
  }));
  const missing = mapping.filter((m) => !m.automated);

  const stubFile = p("automation", "tests", "generated", `${feature.toLowerCase()}-pending.api.spec.ts`);
  if (missing.length) {
    const body = [
      STUB_MARKER,
      `// Test cases without automation yet. test.fixme() reports them as skipped (never passed).`,
      `import { test } from "../../fixtures";`, `import { tc } from "../../helpers/tc";`, ``,
      ...missing.map((m) => `test.fixme(...tc("${m.testCaseId}"), async () => {\n  // TODO: ${m.scenario}\n});\n`),
    ].join("\n");
    writeText(stubFile, body);
    log.warn(`${missing.length} case(s) without automation; stubs in ${rel(stubFile)}`);
  } else if (fs.existsSync(stubFile) && fs.readFileSync(stubFile, "utf8").includes(STUB_MARKER)) {
    fs.rmSync(stubFile);
  }

  const out = { featureId: feature, generatedAt: new Date().toISOString(), total: mapping.length,
    automated: mapping.length - missing.length, missing: missing.map((m) => m.testCaseId), mapping };
  writeJson(p("knowledge-base", `${feature}-automation-map.json`), out);
  log.ok(`${out.automated}/${out.total} test cases have automation (${rel(p("knowledge-base", `${feature}-automation-map.json`))})`);
  return out;
}
