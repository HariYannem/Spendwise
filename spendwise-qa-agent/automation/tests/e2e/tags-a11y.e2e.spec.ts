import AxeBuilder from "@axe-core/playwright";
import type { Page } from "@playwright/test";
import { expect, test } from "../../fixtures";
import { GOA, seedGoaTrip } from "../../helpers/data-factory";
import { tc } from "../../helpers/tc";
import { TagsPage } from "../../pages/TagsPage";
import { TransactionsPage } from "../../pages/TransactionsPage";

const FAILING_IMPACTS = ["serious", "critical"];

async function scan(page: Page, label: string, include?: string) {
  let builder = new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]);
  if (include) builder = builder.include(include);
  const result = await builder.analyze();
  const summary = result.violations.map((v) => ({ id: v.id, impact: v.impact, help: v.help, nodes: v.nodes.length, target: v.nodes[0]?.target.join(" ") }));
  test.info().annotations.push({ type: "axe", description: `${label}: ${JSON.stringify(summary)}` });
  return summary.filter((v) => FAILING_IMPACTS.includes(v.impact ?? ""));
}

test.describe("Tags & Trips UI: accessibility", () => {
  test(...tc("A11Y-AXE"), async ({ authedPage: page, api }) => {
    await seedGoaTrip(api, { tagged: false });
    const tags = new TagsPage(page);
    await tags.goto();
    const failures: Record<string, unknown> = {};
    failures["Tags page"] = await scan(page, "Tags page");
    await tags.startNewTrip();
    failures["New trip dialog"] = await scan(page, "New trip dialog", '[role="dialog"]');
    await page.keyboard.press("Escape");
    await expect(tags.dialog).toBeHidden();
    await tags.openSummary(GOA.name);
    failures["Summary dialog"] = await scan(page, "Summary dialog", '[role="dialog"]');
    await tags.addFromTripDates();
    failures["Candidates dialog"] = await scan(page, "Candidates dialog", '[role="dialog"]');
    expect(failures).toEqual({ "Tags page": [], "New trip dialog": [], "Summary dialog": [], "Candidates dialog": [] });
  });

  test(...tc("A11Y-KEYBOARD"), async ({ authedPage: page }) => {
    const txPage = new TransactionsPage(page);
    await txPage.goto();
    await txPage.openAddForm();
    await txPage.tagInput.fill("alpha");
    await txPage.tagInput.press("Enter");
    await txPage.tagInput.fill("beta");
    await txPage.tagInput.press("Comma");
    await expect(txPage.dialog.getByRole("button", { name: "Remove tag alpha" })).toBeVisible();
    await expect(txPage.dialog.getByRole("button", { name: "Remove tag beta" })).toBeVisible();
    await txPage.tagInput.press("Backspace");
    await expect(txPage.dialog.getByRole("button", { name: "Remove tag beta" })).toHaveCount(0);
    await expect(txPage.dialog.getByRole("button", { name: "Remove tag alpha" })).toBeVisible();
    await expect(txPage.dialog).toBeVisible();
  });
});
