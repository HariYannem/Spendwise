import { expect, test } from "../../fixtures";
import { tc } from "../../helpers/tc";

test.describe("Tags & Trips API: create, list, update, delete", () => {
  test(...tc("API-CREATE-TAG"), async ({ api }) => {
    const tag = await api.createTag({ name: "  #Wedding ", color: "#e87ba4" });
    expect(tag).toMatchObject({ name: "Wedding", color: "#e87ba4", is_trip: false, transaction_count: 0 });
    const list = await api.expect(200, "GET", "/tags");
    expect(list.map((t: any) => t.id)).toContain(tag.id);
  });

  test(...tc("API-CREATE-TRIP"), async ({ api }) => {
    const trip = await api.createTag({ name: "Goa trip", start_date: "2026-12-19", end_date: "2026-12-30", budget: "40000" });
    expect(trip).toMatchObject({ is_trip: true, budget: "40000.00", start_date: "2026-12-19", end_date: "2026-12-30" });
  });

  test(...tc("API-LIST-ORDER"), async ({ api }) => {
    await api.createTag({ name: "Kerala", start_date: "2026-10-01", end_date: "2026-10-05" });
    await api.createTag({ name: "Goa", start_date: "2026-12-19", end_date: "2026-12-30" });
    await api.createTag({ name: "zeta" });
    const alpha = await api.createTag({ name: "alpha" });
    await api.createTx({ category: "Shopping", amount: "100.00", tagIds: [alpha.id] });
    await api.createTx({ category: "Shopping", amount: "250.00", tagIds: [alpha.id] });
    const list = await api.expect(200, "GET", "/tags");
    expect(list.map((t: any) => t.name)).toEqual(["Goa", "Kerala", "alpha", "zeta"]);
    expect(list.find((t: any) => t.name === "alpha")).toMatchObject({ transaction_count: 2, total_spent: "350.00" });
  });

  test(...tc("API-UPDATE"), async ({ api }) => {
    const trip = await api.createTag({ name: "Goa trip", start_date: "2026-12-19", end_date: "2026-12-30", budget: "40000" });
    const renamed = await api.expect(200, "PATCH", `/tags/${trip.id}`, { data: { name: "Goa holiday" } });
    expect(renamed.name).toBe("Goa holiday");
    const plain = await api.expect(200, "PATCH", `/tags/${trip.id}`, { data: { start_date: null, end_date: null, budget: null } });
    expect(plain).toMatchObject({ is_trip: false, budget: null });
  });

  test(...tc("API-DELETE-KEEPS-TX"), async ({ api }) => {
    const tag = await api.createTag({ name: "wedding" });
    const tx = await api.createTx({ category: "Shopping", tagIds: [tag.id] });
    expect((await api.call("DELETE", `/tags/${tag.id}`)).status).toBe(204);
    const kept = await api.expect(200, "GET", `/transactions/${tx.id}`);
    expect(kept.tags).toEqual([]);
    expect((await api.call("GET", `/tags/${tag.id}`)).status).toBe(404);
  });

  test(...tc("API-DUPLICATE"), async ({ api }) => {
    await api.createTag({ name: "Goa trip" });
    const other = await api.createTag({ name: "Other" });
    for (const name of ["goa trip", "GOA-TRIP", "goa_trip"]) {
      const r = await api.call("POST", "/tags", { data: { name } });
      expect(r.status, name).toBe(409);
      expect(r.body.detail).toBe("You already have a tag with this name");
    }
    const r = await api.call("PATCH", `/tags/${other.id}`, { data: { name: "goa trip" } });
    expect(r.status).toBe(409);
  });
});
