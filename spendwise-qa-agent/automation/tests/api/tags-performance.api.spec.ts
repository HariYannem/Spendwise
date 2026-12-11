// Performance smoke (not a load test): latency of the tag list and a trip summary with 300 tagged
// transactions, on the environment under test. Threshold comes from the test case data.
import { expect, test } from "../../fixtures";
import { testCase, tc } from "../../helpers/tc";

test.describe("Tags & Trips API: performance smoke", () => {
  test(...tc("PERF-SMOKE"), async ({ api }) => {
    test.setTimeout(180_000);
    const data = JSON.parse(testCase("TC-TAG-PERF-SMOKE")["Test Data"]);
    const trip = await api.createTag({ name: "Perf trip", start_date: "2026-12-01", end_date: "2026-12-31", budget: "500000" });
    const categories = ["Travel", "Food & Dining", "Transportation", "Shopping", "Entertainment"];
    const ids: string[] = [];
    // Seed one at a time: this test measures read latency, not write concurrency.
    for (let i = 0; i < data.transactions; i++) {
      const t = await api.createTx({ category: categories[i % 5], amount: `${100 + (i % 37)}.50`, date: `2026-12-${String(1 + (i % 31)).padStart(2, "0")}` });
      ids.push(t.id);
    }
    await api.tagTransactions(trip.id, ids);
    const timings: Record<string, number[]> = { "GET /tags": [], "GET /tags/{id}/summary": [] };
    for (let i = 0; i < data.samples; i++) {
      const list = await api.call("GET", "/tags");
      const summary = await api.call("GET", `/tags/${trip.id}/summary`);
      expect([list.status, summary.status]).toEqual([200, 200]);
      timings["GET /tags"].push(list.ms);
      timings["GET /tags/{id}/summary"].push(summary.ms);
    }
    test.info().annotations.push({ type: "timingsMs", description: JSON.stringify(timings) });
    for (const [name, ms] of Object.entries(timings)) {
      expect(Math.max(...ms), `${name} slowest of ${data.samples} (ms): ${ms.join(", ")}`).toBeLessThan(data.thresholdMs);
    }
  });
});
