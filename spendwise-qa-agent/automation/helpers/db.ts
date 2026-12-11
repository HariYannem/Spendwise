// Test-data cleanup. Deletes only users whose email starts with the QA prefix and ends with the QA
// domain; their transactions, tags, budgets etc. go with them (ON DELETE CASCADE). Never runs when the
// environment disallows cleanup.
import { Client } from "pg";
import { ENV, databaseUrl } from "./env";

export const QA_EMAIL_DOMAIN = "qa-agent.example.com";

export async function deleteQaUsers(): Promise<{ deleted: number; skipped?: string }> {
  const url = databaseUrl(ENV);
  if (!url) return { deleted: 0, skipped: "cleanup disabled or no database URL for this environment" };
  const client = new Client({ connectionString: url });
  await client.connect();
  try {
    const res = await client.query("DELETE FROM users WHERE email LIKE $1 AND email LIKE $2", [
      `${ENV.testUserEmailPrefix}%`,
      `%@${QA_EMAIL_DOMAIN}`,
    ]);
    return { deleted: res.rowCount ?? 0 };
  } finally {
    await client.end();
  }
}
