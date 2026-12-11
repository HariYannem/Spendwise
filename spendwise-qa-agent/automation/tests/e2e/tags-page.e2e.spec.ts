import { expect, test } from "../../fixtures";
import { GOA, seedGoaTrip } from "../../helpers/data-factory";
import { tc } from "../../helpers/tc";
import { TagsPage } from "../../pages/TagsPage";

test.describe("Tags & Trips UI: page, trip form, summary", () => {
  test(...tc("UI-NAV-EMPTY", { covers: ["XB-TRIP-FLOW"] }), async ({ authedPage: page }) => {
    await page.goto("/dashboard");
    const tags = new TagsPage(page);
    await tags.openFromMenu();
    await expect(page.getByRole("heading", { name: "Tags & trips" })).toBeVisible();
    await expect(page.getByText("No tags or trips yet")).toBeVisible();
    await expect(page.getByRole("button", { name: "New trip" }).first()).toBeVisible();
    await expect(page.getByRole("button", { name: "New tag" }).first()).toBeVisible();
  });

  test(...tc("UI-CREATE-TRIP", { covers: ["XB-TRIP-FLOW"] }), async ({ authedPage: page, api }) => {
    const tags = new TagsPage(page);
    await tags.goto();
    await tags.startNewTrip();
    await tags.fillTripForm({ name: GOA.name, start: GOA.start_date, end: "2026-12-01" });
    await tags.submitForm();
    await expect(tags.dialog.getByText("The last day must be on or after the first day")).toBeVisible();
    expect(await api.expect(200, "GET", "/tags")).toEqual([]);

    await tags.fillTripForm({ end: GOA.end_date, budget: "40000" });
    await tags.submitForm();
    await expect(page.getByText(/Created Goa trip/)).toBeVisible();
    await expect(tags.card(GOA.name)).toContainText("40,000.00");
  });

  test(...tc("UI-ADD-FROM-DATES"), async ({ authedPage: page, api }) => {
    await seedGoaTrip(api, { tagged: false });
    const tags = new TagsPage(page);
    await tags.goto();
    await tags.openSummary(GOA.name);
    await tags.addFromTripDates();
    await expect(tags.candidateCheckbox("House rent")).not.toBeChecked();
    await expect(tags.candidateCheckbox("Flight tickets IndiGo")).toBeChecked();
    await expect(tags.dialog.getByText(/4 of 5 selected/)).toBeVisible();
    await expect(tags.dialog.getByText("₹23,564.00")).toBeVisible();
    await tags.dialog.getByRole("button", { name: "Tag 4 transactions" }).click();
    await expect(tags.dialog.getByText("Biggest expenses")).toBeVisible();
    for (const text of ["₹23,564.00", "₹1,963.67", "₹16,436.00", "58.9%"]) await expect(tags.dialog).toContainText(text);
    await expect(tags.dialog).toContainText(/Expenses\s*4/);
  });

  test(...tc("UI-EDIT-DELETE"), async ({ authedPage: page, api }) => {
    const trip = await api.createTag(GOA);
    const tx = await api.createTx({ category: "Travel", date: "2026-12-20", tagIds: [trip.id] });
    const tags = new TagsPage(page);
    await tags.goto();
    await page.getByRole("button", { name: `Edit ${GOA.name}`, exact: true }).click();
    await tags.fillTripForm({ name: "Goa holiday" });
    await tags.submitForm();
    await expect(tags.card("Goa holiday")).toBeVisible();
    await page.getByRole("button", { name: "Delete Goa holiday", exact: true }).click();
    await tags.dialog.getByRole("button", { name: "Delete" }).click();
    await expect(page.getByText("Deleted Goa holiday. Its transactions are kept.")).toBeVisible();
    const kept = await api.expect(200, "GET", `/transactions/${tx.id}`);
    expect(kept.tags).toEqual([]);
  });
});
