import { expect, test } from "../../fixtures";
import { seedGoaTrip } from "../../helpers/data-factory";
import { tc } from "../../helpers/tc";

test.describe("Tags & Trips integration: quick add, assistant, CSV export", () => {
  test(...tc("INT-QUICK-ADD"), async ({ api }) => {
    const goa = await api.createTag({ name: "Goa trip" });
    const body = await api.expect(200, "POST", "/ai/parse", { data: { text: "paid 2000 for dinner at Fisherman's Wharf #goa-trip #Family" } });
    expect(body.amount).toBe("2000.00");
    expect(body.description).not.toContain("#");
    expect(body.description.toLowerCase()).not.toContain("goa");
    expect(body.tags).toEqual([
      { id: goa.id, name: "Goa trip", color: goa.color },
      expect.objectContaining({ id: null, name: "Family" }),
    ]);
  });

  test(...tc("INT-ASSISTANT-COST"), async ({ api }) => {
    await seedGoaTrip(api);
    const res = await api.ask("How much did my Goa trip cost?");
    for (const part of ["INR 23,564.00", "4 expenses", "12 days", "Travel INR 19,664.00", "INR 16,436.00 under your INR 40,000.00 budget"]) {
      expect(res.reply).toContain(part);
    }
    expect(res.data_used[0].tool).toBe("tag_summary");
  });

  test(...tc("INT-ASSISTANT-DETAIL"), async ({ api }) => {
    await seedGoaTrip(api);
    expect((await api.ask("What did I spend most on during the Goa trip?")).reply).toContain("- Travel: INR 19,664.00 (83.4%)");
    const reply = (await api.ask("What were my biggest expenses on the goa trip?")).reply;
    expect(reply).toContain("Flight tickets IndiGo");
    expect(reply.indexOf("Flight tickets IndiGo")).toBeLessThan(reply.indexOf("Hotel booking MakeMyTrip"));
  });

  test(...tc("INT-ASSISTANT-COMPARE"), async ({ api }) => {
    await seedGoaTrip(api);
    const kerala = await api.createTag({ name: "Kerala trip", start_date: "2026-10-01", end_date: "2026-10-05" });
    await api.createTx({ category: "Travel", description: "Houseboat", amount: "3564.00", date: "2026-10-02", tagIds: [kerala.id] });
    const reply = (await api.ask("Compare my Goa trip with my Kerala trip")).reply;
    expect(reply).toContain("INR 23,564.00");
    expect(reply).toContain("INR 3,564.00");
    expect(reply).toContain("cost INR 20,000.00 more than");
  });

  test(...tc("INT-ASSISTANT-SAFETY"), async ({ api, makeUser }) => {
    const travelTag = await api.createTag({ name: "travel" });
    await api.createTx({ category: "Travel", description: "Train", amount: "700.00", date: "2026-11-10", tagIds: [travelTag.id] });
    const other = await makeUser("other");
    const theirs = await other.createTag({ name: "Goa trip" });
    await other.createTx({ category: "Travel", amount: "5000.00", date: "2026-12-20", tagIds: [theirs.id] });
    expect((await api.ask("How much did I spend on travel in November 2026?")).reply).toContain("INR 700.00 on Travel");
    const reply = (await api.ask("How much did my Goa trip cost?")).reply;
    expect(reply).not.toContain("5,000.00");
    expect(reply).not.toContain("tagged");
  });

  test(...tc("INT-CSV"), async ({ api }) => {
    const tag = await api.createTag({ name: "goa-trip" });
    await api.createTx({ category: "Shopping", date: "2026-11-15", tagIds: [tag.id] });
    const r = await api.call("GET", "/reports/monthly/export?month=2026-11");
    expect(r.status).toBe(200);
    const lines = r.text.replace(/^﻿/, "").trim().split(/\r?\n/);
    expect(lines[0].endsWith(",Tags")).toBe(true);
    expect(lines[1].endsWith(",goa-trip")).toBe(true);
  });
});
