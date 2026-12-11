// Runs once before the suite: refuse production, check the environment is up. If it isn't, fail fast
// with a clear environment error rather than letting every test fail on its own.
import { ENV } from "./env";

export default async function globalSetup() {
  if (process.env.QA_SKIP_GLOBAL_SETUP === "1") return;
  const res = await fetch(ENV.healthUrl, { signal: AbortSignal.timeout(10_000) }).catch((e: Error) => {
    throw new Error(`ENVIRONMENT: backend health check failed at ${ENV.healthUrl}: ${(e.cause as { code?: string })?.code || e.message}`);
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok || body.database !== "ok") {
    throw new Error(`ENVIRONMENT: backend unhealthy (${res.status}, database=${body.database ?? "unknown"})`);
  }
}
