// Environment configuration, safety checks and health checks.
import fs from "node:fs";
import path from "node:path";
import { AGENT_ROOT, p, readJson } from "./util.mjs";

export function loadExecutionConfig() {
  return readJson(p("config", "execution-config.json"));
}

export function loadEnvironment(name) {
  const envName = name || process.env.QA_ENV || loadExecutionConfig().defaultEnvironment;
  const file = p("config", "environments", `${envName}.json`);
  if (!fs.existsSync(file)) throw new Error(`Unknown environment "${envName}" (no ${file})`);
  const env = readJson(file);
  // Allow overrides from the shell / CI without editing files.
  env.baseUrl = process.env.QA_BASE_URL || env.baseUrl;
  env.apiUrl = process.env.QA_API_URL || env.apiUrl;
  env.healthUrl = process.env.QA_HEALTH_URL || env.healthUrl;
  if (env.isProduction) {
    throw new Error(`Refusing to run against "${envName}": it is marked as production. Use an approved test environment.`);
  }
  return env;
}

/** Database URL for test-data cleanup: QA_DATABASE_URL, else (local only) backend/.env DATABASE_URL. */
export function resolveDatabaseUrl(env) {
  if (!env.allowDataCleanup) return null;
  if (process.env[env.databaseUrlEnv]) return process.env[env.databaseUrlEnv];
  if (env.databaseUrlFromBackendEnv) {
    const file = path.resolve(AGENT_ROOT, env.databaseUrlFromBackendEnv);
    if (fs.existsSync(file)) {
      const line = fs.readFileSync(file, "utf8").split(/\r?\n/).find((l) => l.startsWith("DATABASE_URL="));
      if (line) return line.slice("DATABASE_URL=".length).trim().replace("postgresql+psycopg://", "postgresql://");
    }
  }
  return null;
}

async function probe(url, timeoutMs) {
  const started = Date.now();
  try {
    const res = await fetch(url, { signal: AbortSignal.timeout(timeoutMs) });
    const body = await res.text();
    return { url, ok: res.ok, status: res.status, ms: Date.now() - started, body: body.slice(0, 200) };
  } catch (err) {
    return { url, ok: false, status: null, ms: Date.now() - started, error: err.cause?.code || err.message };
  }
}

/** Step 1-2 of execution: is the environment up, and are its dependencies (database) healthy? */
export async function checkEnvironment(env, timeoutMs = 10000) {
  const [api, web] = await Promise.all([probe(env.healthUrl, timeoutMs), probe(env.baseUrl, timeoutMs)]);
  let database = "unknown";
  try {
    database = JSON.parse(api.body || "{}").database ?? "unknown";
  } catch {
    /* non-JSON health body */
  }
  const checks = [
    { name: "Backend API health", ...api },
    { name: "Database (via API health)", ok: api.ok && database === "ok", detail: `database=${database}` },
    { name: "Frontend web app", ...web },
  ];
  return { healthy: checks.every((c) => c.ok), checks, checkedAt: new Date().toISOString() };
}
