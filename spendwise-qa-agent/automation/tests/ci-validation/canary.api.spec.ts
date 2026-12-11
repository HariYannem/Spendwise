// CI validation canary. Excluded from every normal run (see testIgnore in playwright.config.ts) and
// enabled only by QA_VALIDATION_CANARY=1 when validating the pipeline itself (ci-tests/scenarios.mjs).
// It really executes and really fails, so the failure path (evidence, classification, defect report,
// quality gate) is exercised with genuine Playwright output - it is labelled as a canary everywhere.
import { expect, test } from "../../fixtures";

test("[TC-CANARY-REG-001] Validation canary: critical regression check that is designed to fail",
  { tag: ["@regression", "@critical", "@api", "@canary"], annotation: [{ type: "severity", description: "Critical" }, { type: "priority", description: "P1" }] },
  async ({ api }) => {
    await api.createTx({ category: "Shopping", amount: "100.00" });
    const list = await api.expect(200, "GET", "/transactions");
    // Deliberately wrong expectation: the real total is 100.00.
    expect(list.total_expense, "canary: expected wrong total on purpose").toBe("999.00");
  });
