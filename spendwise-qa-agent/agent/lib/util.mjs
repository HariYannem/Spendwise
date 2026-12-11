// Shared helpers: paths, JSON/CSV I/O, git, logging. No third-party dependencies.
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

export const AGENT_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..");
export const REPO_ROOT = path.resolve(AGENT_ROOT, "..");
export const p = (...parts) => path.join(AGENT_ROOT, ...parts);

export function readJson(file, fallback = undefined) {
  try {
    return JSON.parse(fs.readFileSync(file, "utf8"));
  } catch (err) {
    if (fallback !== undefined) return fallback;
    throw new Error(`Cannot read ${path.relative(REPO_ROOT, file)}: ${err.message}`);
  }
}

export function writeJson(file, data) {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, JSON.stringify(data, null, 2) + "\n");
  return file;
}

export function writeText(file, text) {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, text);
  return file;
}

/** RFC 4180 CSV. Cells starting with = + - @ are prefixed with ' so spreadsheets don't run them as formulas. */
export function toCsv(rows, columns) {
  const cell = (v) => {
    let s = v === null || v === undefined ? "" : Array.isArray(v) ? v.join(" | ") : String(v);
    if (/^[=+\-@\t\r]/.test(s)) s = `'${s}`;
    return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  };
  return [columns.map(cell).join(","), ...rows.map((r) => columns.map((c) => cell(r[c])).join(","))].join("\n") + "\n";
}

export function git(args, opts = {}) {
  try {
    return execFileSync("git", args, { cwd: REPO_ROOT, encoding: "utf8", stdio: ["ignore", "pipe", "pipe"], ...opts }).trim();
  } catch (err) {
    if (opts.allowFail) return "";
    throw new Error(`git ${args.join(" ")} failed: ${err.stderr || err.message}`);
  }
}

export function rel(file) {
  return path.relative(REPO_ROOT, file).split(path.sep).join("/");
}

export function parseArgs(argv) {
  const args = { _: [] };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a.startsWith("--")) {
      const [k, v] = a.slice(2).split("=");
      args[k] = v ?? (argv[i + 1] && !argv[i + 1].startsWith("--") ? argv[++i] : true);
    } else args._.push(a);
  }
  return args;
}

export const log = {
  info: (...m) => console.log("•", ...m),
  ok: (...m) => console.log("✔", ...m),
  warn: (...m) => console.warn("!", ...m),
  step: (...m) => console.log("\n==>", ...m),
};

export function nowStamp(d = new Date()) {
  return d.toISOString().replace(/[:.]/g, "-").replace("T", "_").slice(0, 19);
}

/** Never print secrets: hide passwords in URLs and values of keys that look secret. */
export function redact(text) {
  return String(text)
    .replace(/(\w+:\/\/[^:\s/]+:)[^@\s]+@/g, "$1***@")
    .replace(/((?:password|secret|token|api[_-]?key)["']?\s*[:=]\s*["']?)[^"',\s}]+/gi, "$1***")
    .replace(/Bearer\s+[A-Za-z0-9._-]+/g, "Bearer ***");
}
