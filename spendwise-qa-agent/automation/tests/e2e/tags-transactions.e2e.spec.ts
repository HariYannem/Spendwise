import { expect, test } from "../../fixtures";
import { GOA, seedGoaTrip } from "../../helpers/data-factory";
import { tc } from "../../helpers/tc";
import { AssistantPage } from "../../pages/AssistantPage";
import { TagsPage } from "../../pages/TagsPage";
import { TransactionsPage } from "../../pages/TransactionsPage";

test.describe("Tags & Trips UI: transactions and assistant", () => {
  test(...tc("UI-VIEW-TX"), async ({ authedPage: page, api }) => {
    const { trip } = await seedGoaTrip(api);
    const tags = new TagsPage(page);
    await tags.goto();
    await tags.openSummary(GOA.name);
    await tags.dialog.getByRole("link", { name: "View transactions" }).click();
    await expect(page).toHaveURL(new RegExp(`/transactions\\?tag=${trip.id}`));
    const txPage = new TransactionsPage(page);
    await expect(txPage.matching(4)).toBeVisible();
    await expect(page.getByLabel("Tag")).toHaveValue(trip.id);
    const rows = page.getByRole("row").filter({ hasText: "₹" });
    await expect(rows).toHaveCount(4);
    for (const row of await rows.all()) await expect(row).toContainText(GOA.name);
  });

  test(...tc("UI-PICKER"), async ({ authedPage: page, api }) => {
    await api.createTag({ name: "Goa trip" });
    const txPage = new TransactionsPage(page);
    await txPage.goto();
    await txPage.openAddForm();
    await txPage.fillBasics("650", "Cashew feni souvenirs", "Shopping");
    await txPage.pickExistingTag("goa", "Goa trip");
    await txPage.addNewTag("gifts");
    await expect(txPage.dialog.getByText("Goa trip", { exact: true })).toBeVisible();
    await expect(txPage.dialog.getByText("gifts", { exact: true })).toBeVisible();
    await expect(txPage.dialog.getByText("new", { exact: true })).toBeVisible();
    await txPage.save();
    const row = txPage.row("Cashew feni souvenirs");
    await expect(row).toContainText("Goa trip");
    await expect(row).toContainText("gifts");
    const names = (await api.expect(200, "GET", "/tags")).map((t: any) => t.name);
    expect(names).toContain("gifts");
  });

  test(...tc("UI-CHIP-FILTER"), async ({ authedPage: page, api }) => {
    const work = await api.createTag({ name: "work" });
    await api.createTx({ category: "Shopping", description: "Laptop stand", tagIds: [work.id] });
    await api.createTx({ category: "Shopping", description: "Socks" });
    const txPage = new TransactionsPage(page);
    await txPage.goto();
    await expect(txPage.matching(2)).toBeVisible();
    await page.getByTitle("Show transactions tagged work").click();
    await expect(txPage.matching(1)).toBeVisible();
    await expect(page).toHaveURL(/\?.*tag=/);
  });

  test(...tc("UI-ASSISTANT"), async ({ authedPage: page, api }) => {
    await seedGoaTrip(api);
    const assistant = new AssistantPage(page);
    await assistant.goto();
    await assistant.ask("How much did my Goa trip cost?");
    await expect(page.getByText(/Your Goa trip cost INR 23,564\.00 across 4 expenses/)).toBeVisible({ timeout: 20_000 });
  });
});
