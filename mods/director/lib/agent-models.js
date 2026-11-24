// The models and reasoning levels an automation can ask its agent for. The runner (director/bin/director-automation)
// passes them as flags: codex -m and -c model_reasoning_effort, copilot --model and --reasoning-effort,
// claude --model and --effort. Empty means the agent's own default: the model it last used, or what its
// config file names (Codex: ~/.codex/config.toml), which is how unattended runs end up on the most expensive one.

/** Suggested model names per agent (any name the agent accepts can be typed). Newest first within a family. */
export const MODELS = {
  claude: ["claude-fable-5-2", "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"],
  codex: ["gpt-6-astra", "gpt-6.1-sol", "gpt-6-sol", "gpt-6-luna"],
  copilot: ["gpt-6.1-sol", "gpt-6-sol", "claude-sonnet-5-5", "claude-opus-5-5"],
};
/** Reasoning levels per agent, as its CLI takes them. */
export const LEVELS = {
  claude: ["low", "medium", "high", "xhigh", "max"],
  codex: ["minimal", "low", "medium", "high", "xhigh"],
  copilot: ["minimal", "low", "medium", "high", "xhigh", "max"],
};
/** The same check the runner makes: a name can't start with "-" (an option) or hold anything but these characters. */
export const MODEL_RE = /^[A-Za-z0-9][A-Za-z0-9._:/[\]-]{0,79}$/;
export const LEVEL_RE = /^[a-z]{3,10}$/;

/** Validates what the form holds; returns { model, reasoning } (null for empty) or throws a sentence for the form. */
export function checkModelFields(model, reasoning) {
  const m = String(model ?? "").trim(), l = String(reasoning ?? "").trim().toLowerCase();
  if (m && !MODEL_RE.test(m)) throw new Error("Model: letters, digits and . _ : / - only, starting with a letter or digit");
  if (l && !LEVEL_RE.test(l)) throw new Error("Reasoning: a word such as low, medium or high");
  return { model: m || null, reasoning: l || null };
}

/** "gpt-6.1-sol · medium reasoning", "gpt-6.1-sol", "medium reasoning" or "the agent's own default". */
export function describeModel(a) {
  const parts = [a.model, a.reasoning ? `${a.reasoning} reasoning` : null].filter(Boolean);
  return parts.length ? parts.join(" · ") : "the agent's own default (what it last used)";
}
