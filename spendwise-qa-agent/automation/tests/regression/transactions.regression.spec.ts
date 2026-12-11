// Regression around the Tags change: transactions, duplicate-safe create, quick add, the assistant and
// the CSV export must behave as before for users who don't use tags.
import crypto from "node:crypto";
import { expect, test } from "../../fixtures";
import { tc } from "../../helpers/tc";

test.describe("Regression: transactions and dependants", () => {
  test(...tc("REG-TX-NO-TAGS"), async ({ api }) => {
    const created = await api.createTx({ category: "Food & Dining", description: "Groceries" });
    expect(created.tags).toEqual([]);
    const updated = await api.expect(200, "PATCH", `/transactions/${created.id}`, { data: { description: "Groceries and fruit" } });
    expect(updated.description).toBe("Groceries and fruit");
    expect((await api.call("DELETE", `/transactions/${created.id}`)).status).toBe(204);
  });

  test(...tc("REG-TX-TOTALS"), async ({ api }) => {
    const tag = await api.createTag({ name: "work" });
    await api.createTx({ category: "Salary", type: "income", amount: "1000.00" });
    await api.createTx({ category: "Shopping", amount: "300.00", tagIds: [tag.id] });
    await api.createTx({ category: "Shopping", amount: "200.00" });
    const list = await api.expect(200, "GET", "/transactions");
    expect(list).toMatchObject({ total: 3, total_income: "1000.00", total_expense: "500.00" });
  });

  test(...tc("REG-IDEMPOTENT"), async ({ api }) => {
    const body = await api.txBody({ category: "Shopping" });
    const headers = { "Idempotency-Key": crypto.randomUUID() };
    const a = await api.expect(201, "POST", "/transactions", { data: body, headers });
    const b = await api.expect(201, "POST", "/transactions", { data: body, headers });
    expect(b.id).toBe(a.id);
    expect((await api.expect(200, "GET", "/transactions")).total).toBe(1);
  });

  test(...tc("REG-QUICK-ADD"), async ({ api }) => {
    const p = await api.expect(200, "POST", "/ai/parse", { data: { text: "paid 450 for lunch at Swiggy yesterday on UPI" } });
    expect(p).toMatchObject({ amount: "450.00", description: "Lunch at Swiggy", payment_method: "upi", tags: [] });
  });

  test(...tc("REG-ASSISTANT-CATEGORY"), async ({ api }) => {
    await api.createTx({ category: "Food & Dining", amount: "450.00", date: "2026-11-12" });
    expect((await api.ask("How much did I spend on food in November 2026?")).reply).toContain("INR 450.00 on Food & Dining");
  });

  test(...tc("REG-CSV-COLUMNS"), async ({ api }) => {
    await api.createTx({ category: "Shopping", date: "2026-11-15" });
    const r = await api.call("GET", "/reports/monthly/export?month=2026-11");
    expect(r.status).toBe(200);
    expect(r.text.replace(/^﻿/, "").split(/\r?\n/)[0]).toBe("Date,Type,Category,Description,Amount,Payment Method,Notes,Tags");
  });
});
