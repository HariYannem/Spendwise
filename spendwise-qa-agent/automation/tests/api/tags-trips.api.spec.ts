import { expect, test } from "../../fixtures";
import { seedGoaTrip } from "../../helpers/data-factory";
import { tc } from "../../helpers/tc";

test.describe("Tags & Trips API: trip summary, candidates, bulk tagging", () => {
  test(...tc("INT-SUMMARY"), async ({ api }) => {
    const { trip } = await seedGoaTrip(api);
    const s = await api.expect(200, "GET", `/tags/${trip.id}/summary`);
    expect(s).toMatchObject({
      total_spent: "23564.00", expense_count: 4, days: 12, per_day: "1963.67", budget_remaining: "16436.00", budget_percent: "58.9",
    });
    expect(s.by_category.map((c: any) => [c.name, c.amount])).toEqual([
      ["Travel", "19664.00"], ["Food & Dining", "2400.00"], ["Transportation", "1500.00"],
    ]);
    expect(s.by_category[0].percent).toBe("83.4");
    expect(s.top_expenses[0].description).toBe("Flight tickets IndiGo - holiday");
  });

  test(...tc("INT-CANDIDATES"), async ({ api }) => {
    const trip = await api.createTag({ name: "Goa trip", start_date: "2026-12-19", end_date: "2026-12-30" });
    await api.createTx({ category: "Transportation", description: "Airport cab", date: "2026-12-19" });
    await api.createTx({ category: "Food & Dining", description: "Farewell dinner", date: "2026-12-30" });
    await api.createTx({ category: "Housing", description: "Rent", amount: "22000.00", date: "2026-12-20" });
    await api.createTx({ category: "Food & Dining", description: "Lunch before", date: "2026-12-18" });
    await api.createTx({ category: "Entertainment", description: "New year party", date: "2026-12-31" });
    await api.createTx({ category: "Salary", type: "income", description: "Salary", amount: "50000.00", date: "2026-12-20" });
    const c = await api.expect(200, "GET", `/tags/${trip.id}/candidates`);
    expect(c.items.map((i: any) => i.transaction.description)).toEqual(["Airport cab", "Rent", "Farewell dinner"]);
    expect(Object.fromEntries(c.items.map((i: any) => [i.transaction.description, i.suggested])))
      .toEqual({ "Airport cab": true, Rent: false, "Farewell dinner": true });
  });

  test(...tc("INT-CANDIDATES-NOT-TRIP"), async ({ api }) => {
    const tag = await api.createTag({ name: "plain" });
    const r = await api.call("GET", `/tags/${tag.id}/candidates`);
    expect(r.status).toBe(400);
    expect(String(r.body.detail).toLowerCase()).toContain("trip");
  });

  test(...tc("INT-BULK"), async ({ api }) => {
    const trip = await api.createTag({ name: "Goa trip", start_date: "2026-12-19", end_date: "2026-12-30" });
    const a = await api.createTx({ category: "Travel", date: "2026-12-20" });
    const b = await api.createTx({ category: "Travel", date: "2026-12-21" });
    expect(await api.tagTransactions(trip.id, [a.id, b.id])).toEqual({ added: 2, removed: 0, transaction_count: 2 });
    expect(await api.tagTransactions(trip.id, [a.id], [b.id])).toEqual({ added: 0, removed: 1, transaction_count: 1 });
  });
});
