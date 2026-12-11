// CI validation canary (UI). Same rules as canary.api.spec.ts: excluded from normal runs, enabled only
// by QA_VALIDATION_CANARY=1. It fails on purpose in a real browser so the pipeline's screenshot, trace
// and log capture can be verified with genuine Playwright artifacts.
import { expect, test } from "../../fixtures";

test("[TC-CANARY-UI-001] Validation canary: UI check that is designed to fail",
  { tag: ["@e2e", "@canary"], annotation: [{ type: "severity", description: "Medium" }, { type: "priority", description: "P3" }] },
  async ({ authedPage: page }) => {
    await page.goto("/dashboard");
    // Deliberately wrong expectation: this heading does not exist.
    await expect(page.getByRole("heading", { name: "Canary heading that does not exist" }), "canary: missing heading on purpose").toBeVisible({ timeout: 3000 });
  });
