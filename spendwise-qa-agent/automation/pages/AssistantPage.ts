import type { Page } from "@playwright/test";

export class AssistantPage {
  constructor(private readonly page: Page) {}

  async goto() {
    await this.page.goto("/assistant");
  }

  async ask(question: string) {
    const box = this.page.getByPlaceholder(/Ask about your finances/i);
    await box.fill(question);
    await box.press("Enter");
  }
}
