// Phase 3: turn a feature spec (knowledge-base/requirements/<FEATURE>.json) into test cases in the
// standard format. Hand-written scenarios come from the spec; boundary-value and equivalence cases are
// derived automatically from its field rules. Output: JSON + CSV per test-case folder, and the
// data-driven validation cases that the automation reads (automation/test-data/<FEATURE>-validation-cases.json).
import fs from "node:fs";
import { log, p, readJson, rel, toCsv, writeJson, writeText } from "./util.mjs";

export const TC_COLUMNS = [
  "Test Case ID", "Feature ID", "Module", "Scenario", "Description", "Requirement IDs", "Preconditions", "Test Data",
  "Steps", "Expected Result", "Actual Result", "Priority", "Severity", "Test Type", "Tags", "Automation Status",
  "Automation Script", "Execution Status", "Defect ID", "Evidence", "Execution Date",
];

const pad = (n) => String(n).padStart(2, "0");
const addDays = (iso, days) => {
  const d = new Date(`${iso}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + days);
  return d.toISOString().slice(0, 10);
};

/** Boundary-value + equivalence cases for one field rule. Each case: title, body, expected status. */
export function deriveFieldCases(rule) {
  const out = [];
  const add = (technique, title, value, status, extra = {}) =>
    out.push({ technique, title, field: rule.field, value, status, ...extra });
  switch (rule.type) {
    case "string": {
      add("Boundary Value", `${rule.field}: empty (min-1) is rejected`, "", 422);
      add("Boundary Value", `${rule.field}: ${rule.minLength} character (min) is accepted`, "a".repeat(rule.minLength), 201);
      add("Boundary Value", `${rule.field}: ${rule.maxLength} characters (max) is accepted`, "b".repeat(rule.maxLength), 201);
      add("Boundary Value", `${rule.field}: ${rule.maxLength + 1} characters (max+1) is rejected`, "c".repeat(rule.maxLength + 1), 422);
      add("Boundary Value", `${rule.field}: ${rule.maxLength} characters plus surrounding spaces and # is accepted`, ` #${"d".repeat(rule.maxLength)}  `, 201);
      for (const v of rule.valid || []) add("Equivalence Partitioning", `${rule.field}: valid class '${v}'`, v, 201);
      for (const v of rule.invalid || []) add("Equivalence Partitioning", `${rule.field}: invalid class '${v}'`, v, 422);
      break;
    }
    case "hexColor":
      for (const v of rule.valid || []) add("Equivalence Partitioning", `${rule.field}: valid colour '${v}'`, v, 201);
      for (const v of rule.invalid || []) add("Equivalence Partitioning", `${rule.field}: invalid colour '${v}'`, v, 422);
      break;
    case "money": {
      const intDigits = rule.maxDigits - rule.decimals;
      const max = `${"9".repeat(intDigits)}.${"9".repeat(rule.decimals)}`;
      add("Boundary Value", `${rule.field}: 0 (below minimum) is rejected`, "0", 422);
      add("Boundary Value", `${rule.field}: 0.01 (minimum) is accepted`, "0.01", 201);
      add("Boundary Value", `${rule.field}: ${max} (maximum) is accepted`, max, 201);
      add("Boundary Value", `${rule.field}: 1${"0".repeat(intDigits)}.00 (max+1) is rejected`, `1${"0".repeat(intDigits)}.00`, 422);
      add("Boundary Value", `${rule.field}: three decimal places is rejected`, "10.005", 422);
      add("Equivalence Partitioning", `${rule.field}: negative amount is rejected`, "-50", 422);
      add("Equivalence Partitioning", `${rule.field}: text is rejected`, "lots", 422);
      break;
    }
    case "dateRange": {
      const s = rule.start;
      const range = (days) => ({ [rule.startField]: s, [rule.endField]: addDays(s, days) });
      add("Boundary Value", "trip: end one day before start is rejected", range(-1), 422, { merge: true });
      add("Boundary Value", "trip: same start and end day (1-day trip) is accepted", range(0), 201, { merge: true });
      add("Boundary Value", `trip: ${rule.maxSpanDays} days apart (maximum) is accepted`, range(rule.maxSpanDays), 201, { merge: true });
      add("Boundary Value", `trip: ${rule.maxSpanDays + 1} days apart (max+1) is rejected`, range(rule.maxSpanDays + 1), 422, { merge: true });
      add("Equivalence Partitioning", "trip: invalid calendar date is rejected", { [rule.startField]: "2026-02-30", [rule.endField]: "2026-03-02" }, 422, { merge: true });
      break;
    }
    case "list":
      add("Boundary Value", `${rule.field}: ${rule.maxItems} items (maximum) is accepted`, { count: rule.maxItems, factory: rule.itemFactory }, rule.endpoint.startsWith("POST /api/tags/") ? 200 : 201);
      add("Boundary Value", `${rule.field}: ${rule.maxItems + 1} items (max+1) is rejected`, { count: rule.maxItems + 1, factory: rule.itemFactory }, 422);
      break;
    case "custom":
      for (const c of rule.cases) add("Equivalence Partitioning", c.title, c.body, c.status, { merge: true, replaceBase: true });
      break;
    default:
      throw new Error(`Unknown field rule type ${rule.type}`);
  }
  return out.map((c, i) => ({ ...c, id: `TC-${rule.requirement.split("-")[0]}-BV-${rule.id.toUpperCase()}-${pad(i + 1)}` }));
}

function scenarioToCase(spec, s, testType) {
  return {
    "Test Case ID": `TC-${spec.featureId}-${s.key}`,
    "Feature ID": spec.featureId,
    Module: s.module || spec.module,
    Scenario: s.scenario,
    Description: s.description,
    "Requirement IDs": s.requirements,
    Preconditions: s.preconditions || ["Signed-in test user"],
    "Test Data": s.testData ? JSON.stringify(s.testData) : "",
    Steps: s.steps,
    "Expected Result": s.expected,
    "Actual Result": "",
    Priority: s.priority,
    Severity: s.severity,
    "Test Type": testType || s.types.join(", "),
    Tags: [...new Set([...(s.tags || []), `@feature-${spec.featureId}`])],
    "Automation Status": s.automation ? "Automated" : "Manual",
    "Automation Script": s.automation ? `${s.automation.file} > ${s.automation.title}` : "",
    "Execution Status": "Not Run",
    "Defect ID": "",
    Evidence: "",
    "Execution Date": "",
  };
}

const FOLDER_FOR = { api: "api", integration: "integration", functional: "functional", regression: "regression" };

export function generateTests({ feature = "TAG" } = {}) {
  const specFile = p("knowledge-base", "requirements", `${feature}.json`);
  if (!fs.existsSync(specFile)) throw new Error(`No feature spec at ${rel(specFile)}. Write one first (see docs/execution-guide.md).`);
  const spec = readJson(specFile);
  log.step(`Generating test cases for ${spec.featureId} – ${spec.featureName}`);

  const buckets = { api: [], integration: [], functional: [], regression: [] };
  for (const s of spec.scenarios) buckets[FOLDER_FOR[s.category]].push(scenarioToCase(spec, s));
  for (const r of spec.regression || []) {
    buckets.regression.push(scenarioToCase(spec, { ...r, types: ["Regression"], preconditions: ["Signed-in test user"] }, "Regression"));
  }

  // Derived boundary/equivalence cases: one test case per derived input, plus a data file for the automation.
  const validationData = [];
  for (const rule of spec.fieldRules || []) {
    for (const c of deriveFieldCases(rule)) {
      validationData.push({ id: c.id, rule: rule.id, endpoint: rule.endpoint, field: c.field, technique: c.technique, title: c.title,
        base: rule.base || {}, value: c.value, merge: !!c.merge, replaceBase: !!c.replaceBase, expectedStatus: c.status });
      const shown = typeof c.value === "object" ? JSON.stringify(c.value) : JSON.stringify(c.value);
      buckets.api.push({
        "Test Case ID": c.id, "Feature ID": spec.featureId, Module: spec.module, Scenario: c.title,
        Description: `${c.technique} on ${rule.endpoint} ${c.field} (auto-derived from field rule '${rule.id}').`,
        "Requirement IDs": [rule.requirement], Preconditions: ["Signed-in test user"],
        "Test Data": shown.length > 120 ? `${shown.slice(0, 117)}...` : shown,
        Steps: [`Send ${rule.endpoint} with ${c.field} = the test data (other fields valid)`],
        "Expected Result": `HTTP ${c.status}${c.status >= 400 ? "; nothing is created and the error names the problem" : "; the value is saved"}.`,
        "Actual Result": "", Priority: c.status >= 400 ? "P2" : "P3", Severity: "Medium",
        "Test Type": `${c.technique}, ${c.status >= 400 ? "Negative" : "Positive"}, API`,
        Tags: ["@api", "@validation", "@functional", `@feature-${spec.featureId}`],
        "Automation Status": "Automated", "Automation Script": `automation/tests/api/tags-validation.api.spec.ts > ${c.id}`,
        "Execution Status": "Not Run", "Defect ID": "", Evidence: "", "Execution Date": "",
      });
    }
  }
  writeJson(p("automation", "test-data", `${feature}-validation-cases.json`), validationData);

  const written = [];
  let total = 0;
  for (const [folder, cases] of Object.entries(buckets)) {
    if (!cases.length) continue;
    total += cases.length;
    written.push(rel(writeJson(p("test-cases", folder, `${feature}-${folder}.json`), { featureId: feature, generatedAt: new Date().toISOString(), cases })));
    written.push(rel(writeText(p("test-cases", folder, `${feature}-${folder}.csv`), toCsv(cases, TC_COLUMNS))));
  }

  // Requirement coverage at design time: every requirement should have at least one case.
  const all = Object.values(buckets).flat();
  const covered = new Set(all.flatMap((c) => c["Requirement IDs"]));
  const uncovered = spec.requirements.filter((r) => !covered.has(r.id)).map((r) => r.id);
  const byType = {};
  for (const c of all) for (const t of c["Test Type"].split(", ")) byType[t] = (byType[t] || 0) + 1;
  const summary = { featureId: feature, total, byFolder: Object.fromEntries(Object.entries(buckets).map(([k, v]) => [k, v.length])),
    byType, requirements: spec.requirements.length, uncoveredRequirements: uncovered, files: written };
  writeJson(p("test-cases", `${feature}-summary.json`), summary);

  log.ok(`${total} test cases (${Object.entries(summary.byFolder).map(([k, v]) => `${k} ${v}`).join(", ")})`);
  if (uncovered.length) log.warn(`Requirements with no test case: ${uncovered.join(", ")}`);
  return summary;
}

/** Load every generated case for a feature (all folders). */
export function loadCases(feature = "TAG") {
  return Object.keys(FOLDER_FOR).flatMap((folder) =>
    readJson(p("test-cases", folder, `${feature}-${folder}.json`), { cases: [] }).cases);
}
