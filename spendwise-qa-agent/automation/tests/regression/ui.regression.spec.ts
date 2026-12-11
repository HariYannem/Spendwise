import { expect, test } from "../../fixtures";
import { tc } from "../../helpers/tc";
import { LoginPage } from "../../pages/LoginPage";
import { TransactionsPage } from "../../pages/TransactionsPage";

test.describe("Regression: UI", () => {
  test(...tc("REG-UI-LOGIN", { covers: ["XB-TRIP-FLOW"] }), async ({ page, api }) => {
    const login = new LoginPage(page);
    await login.goto();
    await login.login(api.email, api.password);
    await expect(page).toHaveURL(/\/dashboard/);
    await expect(page.getByRole("link", { name: "Tags & Trips" })).toBeVisible();
  });

  test(...tc("REG-UI-ADD-TX"), async ({ authedPage: page }) => {
    const txPage = new TransactionsPage(page);
    await txPage.goto();
    await txPage.openAddForm();
    await txPage.fillBasics("120", "Coffee", "Food & Dining");
    await txPage.save();
    await expect(txPage.matching(1)).toBeVisible();
    await expect(txPage.row("Coffee").getByTitle(/Show transactions tagged/)).toHaveCount(0);
  });
});
