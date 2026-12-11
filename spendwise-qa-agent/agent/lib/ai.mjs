// Optional AI layer: asks Claude for a suspected root cause of each failed test.
// - Only hypotheses: AI never decides pass/fail, never changes a classification on its own, and never
//   produces code that is executed. Its output is shown separately from the collected evidence.
// - Only redacted data is sent: test title, expected result, error message, failing line and the
//   rule-based classification. No tokens, passwords or user data (tests use synthetic data).
// - If the service is unavailable (no credentials, network, API error, refusal), the policy in
//   config/qa-pipeline-config.json decides: "fallback-to-rules" (default) or "fail".
import { log, p, readJson, redact } from "./util.mjs";

const SYSTEM = `You are a senior SDET triaging failed automated tests for the Spendwise personal-finance app
(FastAPI + PostgreSQL backend, React frontend, Playwright tests). For each failure you get the test, its
expected result, the error, the failing line and a rule-based classification. Give the most likely root
cause as a hypothesis grounded only in the evidence provided, say how confident you are, and recommend
one concrete next step. If the evidence is insufficient, say so. Never claim to have reproduced anything.
Reply with JSON only: {"analyses":[{"id":string,"suspectedRootCause":string,"confidence":"Low"|"Medium"|"High",
"agreesWithClassification":boolean,"suggestedClassification":string|null,"recommendedAction":string}]}`;

function hasCredentials() {
  return !!(process.env.ANTHROPIC_API_KEY || process.env.ANTHROPIC_AUTH_TOKEN || process.env.ANTHROPIC_PROFILE);
}

/** Returns { status, model, analyses: {id -> analysis}, error? }. status: used | disabled | unavailable */
export async function aiHypotheses(failures) {
  const cfg = readJson(p("config", "qa-pipeline-config.json")).ai;
  const base = { model: cfg.model, analyses: {}, policy: cfg.onUnavailable };
  if (!failures.length) return { ...base, status: "not-needed" };
  if (cfg.enabled === false || process.env.QA_AI === "off") return { ...base, status: "disabled", reason: "AI analysis is turned off by configuration." };
  if (cfg.enabled === "auto" && !hasCredentials()) {
    return { ...base, status: "disabled", reason: "No Anthropic credentials in this environment (expected on forked PRs); rule-based analysis only." };
  }
  const items = failures.slice(0, cfg.maxFailuresAnalyzed).map((f, i) => ({
    id: String(i), testCaseId: f.testCaseId, test: f.title, project: f.project, ruleClassification: f.category,
    expected: f.expected, failedAt: f.failedAt, failedStep: f.failedStep, error: redact(f.error || "").slice(0, 2500),
    attempts: (f.attempts || []).map((a) => `${a.status}${a.error ? `: ${redact(a.error)}` : ""}`),
  }));
  try {
    const { default: Anthropic } = await import("@anthropic-ai/sdk");
    const client = new Anthropic({ timeout: cfg.timeoutMs, maxRetries: 2 });
    const response = await client.beta.messages.create({
      model: cfg.model,
      max_tokens: 16000,
      betas: ["server-side-fallback-2026-07-01"],
      fallbacks: "default",
      output_config: { effort: cfg.effort },
      system: SYSTEM,
      messages: [{ role: "user", content: `Failures:\n${JSON.stringify(items, null, 2)}` }],
    });
    if (response.stop_reason === "refusal") throw new Error(`model declined (${response.stop_details?.category ?? "no category"})`);
    const text = response.content.filter((b) => b.type === "text").map((b) => b.text).join("");
    const json = JSON.parse(text.slice(text.indexOf("{"), text.lastIndexOf("}") + 1));
    const analyses = {};
    for (const a of json.analyses || []) {
      const src = items[Number(a.id)];
      if (src) analyses[`${src.testCaseId}::${src.project}`] = { ...a, id: undefined, source: `AI hypothesis (${response.model})` };
    }
    log.ok(`AI root-cause hypotheses for ${Object.keys(analyses).length} failure(s) (${response.model})`);
    return { ...base, status: "used", model: response.model, analyses };
  } catch (err) {
    const Anthropic = await import("@anthropic-ai/sdk").then((m) => m.default).catch(() => null);
    const kind = !Anthropic ? "SDK not installed"
      : err instanceof Anthropic.AuthenticationError ? "authentication failed"
      : err instanceof Anthropic.RateLimitError ? "rate limited"
      : err instanceof Anthropic.APIConnectionError ? "service unreachable"
      : err instanceof Anthropic.APIError ? `API error ${err.status}`
      : "unexpected response";
    const message = `AI analysis unavailable (${kind}): ${redact(String(err.message || err)).split("\n")[0].slice(0, 200)}`;
    log.warn(`${message}. Policy: ${cfg.onUnavailable}.`);
    return { ...base, status: "unavailable", reason: message };
  }
}
