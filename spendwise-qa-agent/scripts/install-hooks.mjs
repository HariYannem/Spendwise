// Installs the optional pre-push hook (copies scripts/hooks/pre-push into .git/hooks). Never overwrites
// an existing hook that is not ours.
import fs from "node:fs";
import path from "node:path";
import { execFileSync } from "node:child_process";

const top = execFileSync("git", ["rev-parse", "--show-toplevel"], { encoding: "utf8" }).trim();
const hooksDir = execFileSync("git", ["rev-parse", "--git-path", "hooks"], { cwd: top, encoding: "utf8" }).trim();
const dest = path.resolve(top, hooksDir, "pre-push");
const src = path.join(top, "spendwise-qa-agent", "scripts", "hooks", "pre-push");
if (fs.existsSync(dest) && !fs.readFileSync(dest, "utf8").includes("spendwise-qa-agent")) {
  console.error(`A different pre-push hook already exists at ${dest}; not overwriting it.`);
  process.exit(1);
}
if (process.argv.includes("--uninstall")) {
  if (fs.existsSync(dest)) fs.rmSync(dest);
  console.log("pre-push hook removed");
} else {
  fs.copyFileSync(src, dest);
  fs.chmodSync(dest, 0o755);
  console.log(`pre-push hook installed at ${dest}`);
}
