import { expect, type Locator, type Page } from "@playwright/test";

export interface TripInput {
  name: string;
  start: string;
  end: string;
  budget?: string;
}

export class TagsPage {
  readonly dialog: Locator;

  constructor(private readonly page: Page) {
    this.dialog = page.getByRole("dialog");
  }

  async goto() {
    await this.page.goto("/tags");
    await expect(this.page.getByRole("heading", { name: "Tags & trips" })).toBeVisible();
  }

  async openFromMenu() {
    await this.page.getByRole("link", { name: "Tags & Trips" }).click();
    await expect(this.page).toHaveURL(/\/tags$/);
  }

  card(name: string) {
    // A tag card is the block that holds the tag's own Edit button.
    return this.page.locator(".card").filter({ has: this.page.getByRole("button", { name: `Edit ${name}`, exact: true }) });
  }

  async fillTripForm(t: Partial<TripInput>) {
    if (t.name !== undefined) await this.dialog.getByLabel("Name").fill(t.name);
    if (t.start !== undefined) await this.dialog.getByLabel("First day").fill(t.start);
    if (t.end !== undefined) await this.dialog.getByLabel("Last day").fill(t.end);
    if (t.budget !== undefined) await this.dialog.getByLabel("Budget (optional)").fill(t.budget);
  }

  async startNewTrip() {
    await this.page.getByRole("button", { name: "New trip" }).first().click();
    await expect(this.dialog).toBeVisible();
  }

  async submitForm() {
    await this.dialog.getByRole("button", { name: /^(Create trip|Create tag|Save changes)$/ }).click();
  }

  async openSummary(name: string) {
    await this.card(name).getByRole("button", { name: "View summary" }).click();
    await expect(this.dialog).toBeVisible();
  }

  async addFromTripDates() {
    await this.dialog.getByRole("button", { name: "Add transactions from trip dates" }).first().click();
    await expect(this.dialog.getByText(/selected/)).toBeVisible();
  }

  candidateCheckbox(description: string) {
    return this.dialog.getByRole("listitem").filter({ hasText: description }).getByRole("checkbox");
  }
}
