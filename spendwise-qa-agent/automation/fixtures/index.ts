// Fixtures: `api` is a fresh signed-in user; `makeUser` creates more (e.g. a second user for
// isolation tests); `authedPage` is a browser page already signed in as the `api` user.
import { test as base, expect, type Page } from "@playwright/test";
import type { ApiClient } from "../helpers/api-client";
import { registerUser } from "../helpers/data-factory";

type Fixtures = {
  api: ApiClient;
  makeUser: (label?: string) => Promise<ApiClient>;
  authedPage: Page;
};

export const test = base.extend<Fixtures>({
  makeUser: async ({ playwright }, use) => {
    const contexts: Awaited<ReturnType<typeof playwright.request.newContext>>[] = [];
    await use(async (label = "user") => {
      const ctx = await playwright.request.newContext();
      contexts.push(ctx);
      return registerUser(ctx, label);
    });
    await Promise.all(contexts.map((c) => c.dispose()));
  },
  api: async ({ makeUser }, use) => {
    await use(await makeUser("main"));
  },
  authedPage: async ({ page, api }, use) => {
    await page.addInitScript((token) => window.localStorage.setItem("spendwise_token", token), api.token!);
    const errors: string[] = [];
    page.on("pageerror", (e) => errors.push(String(e)));
    await use(page);
    if (errors.length) test.info().annotations.push({ type: "browserErrors", description: errors.join("\n").slice(0, 2000) });
  },
});

export { expect };
