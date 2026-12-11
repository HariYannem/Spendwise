import crypto from "node:crypto";
import { expect, test } from "../../fixtures";
import { tc } from "../../helpers/tc";

test.describe("Tags & Trips API: tags on transactions", () => {
  test(...tc("API-TX-TAGS"), async ({ api }) => {
    const work = await api.createTag({ name: "work" });
    const goa = await api.createTag({ name: "goa-trip" });
    const tx = await api.createTx({ category: "Shopping", tagIds: [work.id, goa.id] });
    expect(tx.tags.map((t: any) => t.name)).toEqual(["goa-trip", "work"]);
  });

  test(...tc("API-TX-PATCH"), async ({ api }) => {
    const work = await api.createTag({ name: "work" });
    const goa = await api.createTag({ name: "goa-trip" });
    const tx = await api.createTx({ category: "Shopping", tagIds: [work.id, goa.id] });
    const names = (b: any) => b.tags.map((t: any) => t.name);
    expect(names(await api.expect(200, "PATCH", `/transactions/${tx.id}`, { data: { tag_ids: [work.id] } }))).toEqual(["work"]);
    expect(names(await api.expect(200, "PATCH", `/transactions/${tx.id}`, { data: { amount: "123.45" } }))).toEqual(["work"]);
    expect(names(await api.expect(200, "PATCH", `/transactions/${tx.id}`, { data: { tag_ids: [] } }))).toEqual([]);
  });

  test(...tc("API-TX-UNKNOWN-TAG"), async ({ api }) => {
    const r = await api.call("POST", "/transactions", { data: await api.txBody({ category: "Shopping", tagIds: [crypto.randomUUID()] }) });
    expect(r.status).toBe(400);
    expect(r.body.detail).toBe("Tag not found");
    expect((await api.expect(200, "GET", "/transactions")).total).toBe(0);
  });

  test(...tc("API-FILTER"), async ({ api }) => {
    const tag = await api.createTag({ name: "work" });
    await api.createTx({ category: "Shopping", amount: "100.00", tagIds: [tag.id] });
    await api.createTx({ category: "Shopping", amount: "250.00", tagIds: [tag.id] });
    const untagged = await api.createTx({ category: "Shopping", amount: "999.00" });
    const list = await api.expect(200, "GET", `/transactions?tag_id=${tag.id}`);
    expect(list.total).toBe(2);
    expect(list.total_expense).toBe("350.00");
    expect(list.items.map((t: any) => t.id)).not.toContain(untagged.id);
  });

  test(...tc("API-IDEMPOTENT"), async ({ api }) => {
    const tag = await api.createTag({ name: "work" });
    const body = await api.txBody({ category: "Shopping", tagIds: [tag.id] });
    const headers = { "Idempotency-Key": crypto.randomUUID() };
    const first = await api.call("POST", "/transactions", { data: body, headers });
    const retry = await api.call("POST", "/transactions", { data: body, headers });
    expect([first.status, retry.status]).toEqual([201, 201]);
    expect(retry.body.id).toBe(first.body.id);
    const changed = await api.call("POST", "/transactions", { data: { ...body, tag_ids: [] }, headers });
    expect(changed.status).toBe(409);
  });
});
