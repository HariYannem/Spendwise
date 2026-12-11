import { deleteQaUsers } from "./db";

export default async function globalTeardown() {
  if (process.env.QA_KEEP_DATA === "1") return;
  const result = await deleteQaUsers().catch((e: Error) => ({ deleted: 0, skipped: `cleanup failed: ${e.message}` }));
  console.log(`[qa-agent] test data cleanup: ${result.deleted} QA user(s) deleted${result.skipped ? ` (${result.skipped})` : ""}`);
}
