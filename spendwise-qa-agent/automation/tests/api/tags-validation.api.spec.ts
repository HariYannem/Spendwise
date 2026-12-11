// Data-driven boundary-value and equivalence-partitioning tests. The cases are generated from the field
// rules in knowledge-base/requirements/TAG.json by `npm run generate-tests`
// (automation/test-data/TAG-validation-cases.json); each one has its own test case id.
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { expect, test } from "../../fixtures";
import type { ApiClient } from "../../helpers/api-client";
import { AGENT_ROOT } from "../../helpers/env";
import { tc } from "../../helpers/tc";

interface ValidationCase {
  id: string;
  endpoint: string;
  field: string;
  base: Record<string, unknown>;
  value: any;
  merge: boolean;
  replaceBase: boolean;
  expectedStatus: number;
}

const cases: ValidationCase[] = JSON.parse(
  fs.readFileSync(path.join(AGENT_ROOT, "automation", "test-data", "TAG-validation-cases.json"), "utf8"),
);

async function items(api: ApiClient, factory: string, count: number) {
  if (factory === "uuid") return Array.from({ length: count }, () => crypto.randomUUID());
  const ids: string[] = [];
  for (let i = 0; i < count; i++) ids.push((await api.createTag({ name: `t${i}` })).id);
  return ids;
}

test.describe("Tags & Trips API: field validation (generated)", () => {
  for (const c of cases) {
    test(...tc(c.id), async ({ api }) => {
      if (c.endpoint === "POST /api/tags") {
        const body = c.replaceBase ? c.value : c.merge ? { ...c.base, ...c.value } : { ...c.base, [c.field]: c.value };
        const r = await api.call("POST", "/tags", { data: body });
        expect(r.status, r.text.slice(0, 300)).toBe(c.expectedStatus);
        const count = (await api.expect(200, "GET", "/tags")).length;
        expect(count, "tags saved").toBe(c.expectedStatus === 201 ? 1 : 0);
      } else if (c.endpoint === "POST /api/transactions") {
        const tagIds = await items(api, c.value.factory, c.value.count);
        const r = await api.call("POST", "/transactions", { data: await api.txBody({ category: "Shopping", tagIds }) });
        expect(r.status, r.text.slice(0, 300)).toBe(c.expectedStatus);
        if (r.status === 201) expect(r.body.tags).toHaveLength(c.value.count);
      } else if (c.endpoint === "POST /api/tags/{id}/transactions") {
        const tag = await api.createTag({ name: "bulk" });
        const ids = await items(api, c.value.factory, c.value.count);
        const r = await api.call("POST", `/tags/${tag.id}/transactions`, { data: { add: ids } });
        expect(r.status, r.text.slice(0, 300)).toBe(c.expectedStatus);
      } else {
        throw new Error(`AUTOMATION: no driver for endpoint ${c.endpoint}`);
      }
    });
  }
});
