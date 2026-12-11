// Test-side view of the environment config (config/environments/<QA_ENV>.json + QA_* overrides).
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

export const AGENT_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..");

export interface QaEnvironment {
  name: string;
  baseUrl: string;
  apiUrl: string;
  healthUrl: string;
  allowDataCleanup: boolean;
  databaseUrlEnv: string;
  databaseUrlFromBackendEnv: string | null;
  testUserEmailPrefix: string;
  isProduction: boolean;
}

export function loadEnv(): QaEnvironment {
  const exec = JSON.parse(fs.readFileSync(path.join(AGENT_ROOT, "config", "execution-config.json"), "utf8"));
  const name = process.env.QA_ENV || exec.defaultEnvironment;
  const env: QaEnvironment = JSON.parse(fs.readFileSync(path.join(AGENT_ROOT, "config", "environments", `${name}.json`), "utf8"));
  env.baseUrl = process.env.QA_BASE_URL || env.baseUrl;
  env.apiUrl = (process.env.QA_API_URL || env.apiUrl).replace(/\/$/, "");
  env.healthUrl = process.env.QA_HEALTH_URL || env.healthUrl;
  if (env.isProduction) throw new Error(`Environment "${name}" is marked as production; the QA agent will not run against it.`);
  return env;
}

export function databaseUrl(env: QaEnvironment): string | null {
  if (!env.allowDataCleanup) return null;
  if (process.env[env.databaseUrlEnv]) return process.env[env.databaseUrlEnv]!;
  if (!env.databaseUrlFromBackendEnv) return null;
  const file = path.resolve(AGENT_ROOT, env.databaseUrlFromBackendEnv);
  if (!fs.existsSync(file)) return null;
  const line = fs.readFileSync(file, "utf8").split(/\r?\n/).find((l) => l.startsWith("DATABASE_URL="));
  return line ? line.slice("DATABASE_URL=".length).trim().replace("postgresql+psycopg://", "postgresql://") : null;
}

export const ENV = loadEnv();
