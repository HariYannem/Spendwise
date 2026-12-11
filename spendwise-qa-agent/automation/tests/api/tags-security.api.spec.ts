import crypto from "node:crypto";
import { expect, test } from "../../fixtures";
import { ApiClient } from "../../helpers/api-client";
import { tc } from "../../helpers/tc";

test.describe("Tags & Trips API: security and error handling", () => {
  test(...tc("SEC-UNAUTH"), async ({ request }) => {
    const id = crypto.randomUUID();
    const endpoints: [string, string, unknown?][] = [
      ["GET", "/tags"], ["POST", "/tags", { name: "x" }], ["GET", `/tags/${id}`], ["PATCH", `/tags/${id}`, { name: "x" }],
      ["DELETE", `/tags/${id}`], ["GET", `/tags/${id}/summary`], ["GET", `/tags/${id}/candidates`],
      ["POST", `/tags/${id}/transactions`, { add: [] }],
    ];
    for (const token of [null, "invalid.token.value"]) {
      const client = new ApiClient(request, token);
      for (const [method, path, data] of endpoints) {
        const r = await client.call(method, path, { data });
        expect(r.status, `${method} ${path} with ${token ? "invalid token" : "no token"}`).toBe(401);
      }
    }
  });

  test(...tc("SEC-ISOLATION"), async ({ api, makeUser }) => {
    const other = await makeUser("other");
    const trip = await api.createTag({ name: "Goa trip", start_date: "2026-12-19", end_date: "2026-12-30" });
    const checks: [string, string, unknown?][] = [
      ["GET", `/tags/${trip.id}`], ["PATCH", `/tags/${trip.id}`, { name: "hijacked" }], ["DELETE", `/tags/${trip.id}`],
      ["GET", `/tags/${trip.id}/summary`], ["GET", `/tags/${trip.id}/candidates`], ["POST", `/tags/${trip.id}/transactions`, { add: [] }],
    ];
    for (const [method, path, data] of checks) {
      expect((await other.call(method, path, { data })).status, `${method} ${path}`).toBe(404);
    }
    expect(await other.expect(200, "GET", "/tags")).toEqual([]);
    expect((await api.expect(200, "GET", `/tags/${trip.id}`)).name).toBe("Goa trip");
  });

  test(...tc("SEC-FOREIGN-TAG"), async ({ api, makeUser }) => {
    const other = await makeUser("other");
    const aliceTag = await api.createTag({ name: "private" });
    const r1 = await other.call("POST", "/transactions", { data: await other.txBody({ category: "Shopping", tagIds: [aliceTag.id] }) });
    expect(r1.status).toBe(400);
    expect(r1.body.detail).toBe("Tag not found");
    const own = await other.createTx({ category: "Shopping" });
    const r2 = await other.call("PATCH", `/transactions/${own.id}`, { data: { tag_ids: [aliceTag.id] } });
    expect(r2.status).toBe(400);
    expect((await other.expect(200, "GET", `/transactions/${own.id}`)).tags).toEqual([]);
    expect((await other.expect(200, "GET", "/transactions")).total).toBe(1);
  });

  test(...tc("SEC-FOREIGN-TX"), async ({ api, makeUser }) => {
    const other = await makeUser("other");
    const aliceTx = await api.createTx({ category: "Shopping" });
    const bobTag = await other.createTag({ name: "mine" });
    const res = await other.tagTransactions(bobTag.id, [aliceTx.id]);
    expect(res.added).toBe(0);
    expect((await api.expect(200, "GET", `/transactions/${aliceTx.id}`)).tags).toEqual([]);
  });

  test(...tc("ERR-HANDLING"), async ({ api }) => {
    const tag = await api.createTag({ name: "errs" });
    const cases: [string, Promise<{ status: number }>, number][] = [
      ["name is a number", api.call("POST", "/tags", { data: { name: 123 } }), 422],
      ["body is not JSON", api.call("POST", "/tags", { rawBody: "{not json" }), 422],
      ["id is not a UUID", api.call("GET", "/tags/not-a-uuid"), 422],
      ["unknown tag", api.call("GET", `/tags/${crypto.randomUUID()}`), 404],
      ["bulk add with a bad id", api.call("POST", `/tags/${tag.id}/transactions`, { data: { add: ["x"] } }), 422],
    ];
    for (const [label, p, status] of cases) {
      const r = await p;
      expect(r.status, label).toBe(status);
      expect(r.status, `${label}: no server error`).toBeLessThan(500);
    }
  });
});
