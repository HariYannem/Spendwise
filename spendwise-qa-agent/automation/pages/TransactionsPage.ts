import { expect, type Locator, type Page } from "@playwright/test";

export class TransactionsPage {
  readonly dialog: Locator;
  readonly tagInput: Locator;

  constructor(private readonly page: Page) {
    this.dialog = page.getByRole("dialog");
    this.tagInput = this.dialog.getByLabel("Add a tag");
  }

  async goto(query = "") {
    await this.page.goto(`/transactions${query}`);
  }

  matching(count: number) {
    return this.page.getByText(`(${count} matching)`);
  }

  row(text: string) {
    return this.page.getByRole("row").filter({ hasText: text });
  }

  async openAddForm() {
    await this.page.getByRole("button", { name: "Add transaction" }).first().click();
    await expect(this.dialog).toBeVisible();
  }

  async fillBasics(amount: string, description: string, category: string) {
    await this.dialog.getByLabel("Amount", { exact: true }).fill(amount);
    await this.dialog.getByLabel("Description").fill(description);
    await this.dialog.getByLabel("Category").selectOption({ label: category });
  }

  async pickExistingTag(typed: string, name: string) {
    await this.tagInput.fill(typed);
    await this.dialog.getByRole("listbox").getByRole("option", { name }).click();
  }

  async addNewTag(name: string, key: "Enter" | "," = "Enter") {
    await this.tagInput.fill(name);
    await this.tagInput.press(key === "," ? "Comma" : "Enter");
  }

  async save() {
    await this.dialog.getByRole("button", { name: "Add transaction" }).click();
    await expect(this.dialog).toBeHidden();
  }
}
