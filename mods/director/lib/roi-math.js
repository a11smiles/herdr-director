// The arithmetic of the ROI view, after "Economics of Agent Value" (§4, §5). Pure functions only:
// no herdr or gpui imports, so `node tests/unit/roi-math.test.mjs` can check it against the
// paper's worked examples. lib/roi.js loads the data; views/roi.js draws what buildRoi() returns.
//
// Notation (§4.1): P period, O attempts, R first-pass acceptance, A = O × R accepted outcomes,
// TCAD = C_tok + C_hum + C_cmp + C_lic + C_ena, U = TCAD ÷ A, N = A × (U₀ − U₁) (cost avoidance).

export const DAY = 86400000;
export const MONTH_DAYS = 365.25 / 12; // 30.4375: a monthly figure apportioned to a period of days

import { githubCost } from "./ghbilling.js";

// ---------- §4.3–4.8: the core equations ----------

/** TCAD = C_tok + C_hum + C_cmp + C_lic + C_ena, with GitHub's billed platform cost (gh: Actions minutes,
 *  Code Quality AI credits, its and Advanced Security's licenses) as its own line. Missing parts count as 0. */
export const tcad = (c) => (c.tok || 0) + (c.hum || 0) + (c.cmp || 0) + (c.lic || 0) + (c.gh || 0) + (c.ena || 0);

/** A = O × R. */
export const accepted = (O, R) => O * R;

/** U = TCAD ÷ A, or null when nothing was accepted (U is undefined, not infinite, on the page). */
export const unitCost = (total, A) => (A > 0 ? total / A : null);

/** N = A × (U₀ − U₁): baseline-relative contribution, a cost-avoidance figure (not cash). */
export const netContribution = (A, U0, U1) => (U0 == null || U1 == null ? null : A * (U0 - U1));

/** V = A × U₀. */
export const grossValue = (A, U0) => (U0 == null ? null : A * U0);

/** §4.8: ΔN between two periods = volume + rate + interaction. */
export function deltaN(A1, U1, A2, U2, U0) {
  if ([A1, U1, A2, U2, U0].some((x) => x == null || !Number.isFinite(x))) return null;
  const volume = (A2 - A1) * (U0 - U1);
  const rate = A1 * (U1 - U2);
  const interaction = (A2 - A1) * (U1 - U2);
  return { volume, rate, interaction, total: volume + rate + interaction };
}

/** §4.6: R_rolled = R₁ × R₂ × … × Rₙ, over the stages that have a rate. */
export const rolled = (rates) => {
  const known = rates.filter((r) => r != null && Number.isFinite(r));
  return known.length ? known.reduce((a, r) => a * r, 1) : null;
};

/** §4.7: U₂ < U₁ ⟺ C₂ ÷ C₁ < R₂ ÷ R₁, with the ceiling 1 ÷ R₁ on any justifiable cost multiple. */
export function escalation(C1, R1, C2, R2) {
  if (!(C1 > 0) || !(R1 > 0) || C2 == null || R2 == null) return null;
  const cRatio = C2 / C1, rRatio = R2 / R1;
  return { cRatio, rRatio, passes: cRatio < rRatio, ceiling: 1 / R1 };
}

/** §5.2: cost per attempt = TCAD ÷ O; for a loop, U = cost per run ÷ R. */
export const costPerAttempt = (total, O) => (O > 0 ? total / O : null);

// ---------- §4.9: time rules ----------

/** A monthly amount apportioned to a period of days. */
export const apportion = (monthly, days) => (Number(monthly) || 0) * (days / MONTH_DAYS);

/** The share of a cost spent at `startMs` and amortized straight-line over lifeDays that falls in [pStart, pEnd). */
export function amortize(cost, startMs, lifeDays, pStart, pEnd) {
  if (!(cost > 0) || !(lifeDays > 0) || !Number.isFinite(startMs)) return 0;
  const end = startMs + lifeDays * DAY;
  const overlap = Math.max(0, Math.min(end, pEnd) - Math.max(startMs, pStart));
  return cost * (overlap / (lifeDays * DAY));
}

// ---------- token prices (API-equivalent shadow figures; never part of TCAD) ----------

/** Dollars for a token count at per-million prices {input, cachedInput, output}. Cache writes are
 *  priced as input and reasoning as output; a missing cachedInput price falls back to input. */
export function tokenPrice(tokens, price) {
  if (!price) return null;
  const pin = Number(price.input) || 0, pout = Number(price.output) || 0;
  const pcache = price.cachedInput == null ? pin : Number(price.cachedInput) || 0;
  const t = tokens ?? {};
  return ((t.input || 0) * pin + (t.cacheWrite || 0) * pin + (t.cachedInput || 0) * pcache + ((t.output || 0) + (t.reasoning || 0)) * pout) / 1e6;
}

/** Finds a price for a model key: exact, then case-insensitive, then the longest table key the model starts with. */
export function priceFor(table, model) {
  if (!table || !model) return null;
  if (table[model]) return table[model];
  const name = String(model).toLowerCase();
  const m = name.startsWith("claude-") ? name.replace(/(\d)\.(?=\d)/g, "$1-") : name;
  let best = null;
  for (const [k, v] of Object.entries(table)) {
    const kl = k.toLowerCase();
    if (kl === name) return v;
    const literal = name.startsWith(kl);
    if ((literal || m.startsWith(kl)) && (!best || kl.length > best[0].length ||
        (kl.length === best[0].length && literal))) best = [kl, v];
  }
  return best ? best[1] : null;
}

// ---------- local inference: estimated API-equivalent cost avoided (CONTRACT §7) ----------

/**
 * Estimated savings from local models. lines: §7 inference lines (any period); the caller filters.
 * conf: { apiEquivalent, localDisplaces, localDefaultDisplaces, localCost, sampleMinutes }.
 * days: the ISO days to report, in order. Returns per-day and per-model figures:
 *   gross  = Σ promptTokens × input price + outputTokens × output price of the displaced paid model
 *   power  = watts ÷ 1000 × hours a server on that machine was up × kwhPrice
 *   hardware = hardware ÷ lifeMonths, apportioned per day, from the machine's first sample day
 *   net    = gross − power − hardware
 * Local running cost is shared among a machine-day's models by their tokens.
 */
export function localSavings(lines, conf, days) {
  const prices = conf.apiEquivalent ?? {};
  const displaces = conf.localDisplaces ?? {};
  const sampleH = (conf.sampleMinutes ?? 5) / 60;
  const daySet = new Set(days);
  const byDay = Object.fromEntries(days.map((d) => [d, { prompt: 0, output: 0, gross: 0, power: 0, hardware: 0, upHours: 0, models: {} }]));
  const models = {}; // model -> { prompt, output, gross, cost, displaced, priced }
  const slots = {}; // machine|day -> Set of up sample slots
  const mdTokens = {}; // machine|day -> { model: tokens }
  const firstDay = {}; // machine -> first day seen
  const unpriced = new Set();
  for (const l of lines) {
    const day = String(l.at ?? "").slice(0, 10);
    const machine = l.machine ?? "unknown";
    if (!firstDay[machine] || day < firstDay[machine]) firstDay[machine] = day;
    if (!daySet.has(day)) continue;
    const model = l.model ?? "unknown";
    const displaced = displaces[model] ?? conf.localDefaultDisplaces ?? null;
    const price = displaced ? priceFor(prices, displaced) : null;
    const p = Number(l.promptTokens) || 0, o = Number(l.outputTokens) || 0;
    const m = (models[model] ??= { model, prompt: 0, output: 0, gross: 0, cost: 0, displaced, priced: Boolean(price) });
    m.prompt += p; m.output += o;
    const g = price ? (p * (Number(price.input) || 0) + o * (Number(price.output) || 0)) / 1e6 : 0;
    if (!price && p + o > 0) unpriced.add(model);
    m.gross += g;
    const d = byDay[day];
    d.prompt += p; d.output += o; d.gross += g;
    const dm = (d.models[model] ??= { prompt: 0, output: 0, gross: 0 });
    dm.prompt += p; dm.output += o; dm.gross += g;
    const key = `${machine}|${day}`;
    if (l.up !== false) {
      const t = Date.parse(l.at);
      if (Number.isFinite(t)) (slots[key] ??= new Set()).add(Math.floor(t / (sampleH * 3600000)));
    }
    const mt = (mdTokens[key] ??= {});
    mt[model] = (mt[model] ?? 0) + p + o;
  }
  // Running cost per machine-day, shared among that day's models by tokens.
  const costs = conf.localCost ?? {};
  const machinesSeen = Object.keys(firstDay);
  for (const machine of machinesSeen) {
    const lc = costs[machine] ?? null;
    for (const day of days) {
      if (day < firstDay[machine]) continue;
      const key = `${machine}|${day}`;
      const upH = (slots[key]?.size ?? 0) * sampleH;
      byDay[day].upHours += upH;
      if (!lc) continue;
      const power = ((Number(lc.watts) || 0) / 1000) * upH * (Number(lc.kwhPrice) || 0);
      const hardware = Number(lc.lifeMonths) > 0 ? (Number(lc.hardware) || 0) / Number(lc.lifeMonths) / MONTH_DAYS : 0;
      byDay[day].power += power; byDay[day].hardware += hardware;
      const mt = mdTokens[key] ?? {};
      const tot = Object.values(mt).reduce((a, b) => a + b, 0);
      for (const [model, n] of Object.entries(mt)) if (tot > 0 && models[model]) models[model].cost += (power + hardware) * (n / tot);
    }
  }
  let cum = 0;
  const series = days.map((day) => {
    const d = byDay[day];
    const net = d.gross - d.power - d.hardware;
    cum += net;
    return { day, ...d, net, cumulative: cum };
  });
  const total = series.reduce((a, d) => ({ prompt: a.prompt + d.prompt, output: a.output + d.output, gross: a.gross + d.gross, power: a.power + d.power, hardware: a.hardware + d.hardware, upHours: a.upHours + d.upHours }),
    { prompt: 0, output: 0, gross: 0, power: 0, hardware: 0, upHours: 0 });
  total.net = total.gross - total.power - total.hardware;
  for (const m of Object.values(models)) m.net = m.gross - m.cost;
  return { series, models: Object.values(models).sort((a, b) => (b.prompt + b.output) - (a.prompt + a.output)), total, unpriced: [...unpriced], costed: machinesSeen.filter((m) => costs[m]), uncosted: machinesSeen.filter((m) => !costs[m]) };
}

// ---------- metadata blocks in PR descriptions (CONTRACT §3, §4, §5) ----------

/** The JSON of `<!-- <name>:\n{...}\n-->` (the last one in the text), or null. */
export function parseBlock(body, name) {
  if (!body) return null;
  // From the last opening marker to the next "-->": an earlier opening with no end of its own (a cut-off copy)
  // must not swallow the real block.
  const open = new RegExp(`<!--\\s*${name}:`, "g");
  let m, at = -1;
  while ((m = open.exec(body))) at = m.index + m[0].length;
  if (at < 0) return null;
  const end = body.indexOf("-->", at);
  if (end < 0) return null;
  try { return JSON.parse(body.slice(at, end).trim()); } catch { return null; }
}

/** Review verdicts in comment bodies: markers first (§5); without any, "Not Ready" / "Ready" comments (best effort). */
export function parseVerdicts(comments) {
  const markers = [];
  const loose = [];
  for (const c of comments ?? []) {
    const body = c.body ?? "";
    const re = /<!--\s*review-verdict\s+head=([0-9a-f]{7,40})\s+verdict=(Ready|Not Ready)\s+at=(\S+)\s*-->/g;
    let m, any = false;
    while ((m = re.exec(body))) { any = true; markers.push({ verdict: m[2], at: Date.parse(m[3]) || Date.parse(c.createdAt) || null, source: "marker" }); }
    if (any) continue;
    const at = Date.parse(c.createdAt) || null;
    if (/\bnot ready\b/i.test(body)) loose.push({ verdict: "Not Ready", at, source: "comment" });
    else if (/^\s*(\*\*)?ready\b/i.test(body) || /\bverdict:?\s*\**ready\b/i.test(body)) loose.push({ verdict: "Ready", at, source: "comment" });
  }
  const list = markers.length ? markers : loose;
  return list.sort((a, b) => (a.at ?? 0) - (b.at ?? 0));
}

/** Issue and PR numbers a body refers to in its own repo: "#123" and github.com/<repo>/(issues|pull)/123. */
export function referencedNumbers(body, repo) {
  const out = new Set();
  if (!body) return out;
  for (const m of body.matchAll(/(?:^|[^\w/&])#(\d+)\b/g)) out.add(Number(m[1]));
  if (repo) {
    const esc = repo.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    for (const m of body.matchAll(new RegExp(`github\\.com/${esc}/(?:issues|pull)/(\\d+)`, "gi"))) out.add(Number(m[1]));
    for (const m of body.matchAll(new RegExp(`(?:^|[^\\w/.-])${esc}#(\\d+)\\b`, "gi"))) out.add(Number(m[1]));
  }
  return out;
}

/** Commit SHAs (7–40 hex, with at least one digit and one letter) a text names. */
export function referencedShas(text) {
  const out = [];
  if (!text) return out;
  for (const m of text.matchAll(/(?:^|[^0-9a-z])([0-9a-f]{7,40})(?![0-9a-z])/gi)) {
    const h = m[1].toLowerCase();
    if (/[0-9]/.test(h) && /[a-f]/.test(h)) out.push(h);
  }
  return out;
}

// ---------- durability evidence (§4.2, §7.2): reverts, attributed bugs and hotfixes ----------

const CAUSE = /(caused by|introduced (?:by|in)|regression (?:from|in|of|by)|regressed (?:by|in)|broken by|broke|culprit(?:s)?(?: is| was| were|:)?)/gi;
const NEGATED = /(?:\bnot|n't|\bnever|\bno longer)\s+(?:\w+\s+)?$/i;

/** References that follow a cause phrase ("caused by #12", "regression from abc1234"), skipping negated ones. */
export function causeRefs(text, repo) {
  const nums = new Set(), shas = [], phrases = [];
  if (!text) return { nums, shas, phrases };
  for (const m of text.matchAll(CAUSE)) {
    const before = text.slice(Math.max(0, m.index - 24), m.index);
    if (NEGATED.test(before)) continue;
    let tail = text.slice(m.index + m[0].length, m.index + m[0].length + 100);
    const cut = tail.search(/[;\n]|\.\s|\.$/);
    if (cut >= 0) tail = tail.slice(0, cut);
    const n = referencedNumbers(` ${tail}`, repo), h = referencedShas(tail);
    if (!n.size && !h.length) continue;
    for (const x of n) nums.add(x);
    shas.push(...h);
    phrases.push(`${m[0]}${tail}`.trim().slice(0, 120));
  }
  return { nums, shas, phrases };
}

/**
 * One piece of evidence that could show a change didn't stand: a revert (PR or commit), a Bug,
 * or a PR that says what it fixes. src: { kind: "pr"|"commit"|"bug", number?, sha?, title, body, labels, createdAt, url }.
 */
export function evidenceOf(src, repo) {
  const title = src.title ?? "", body = src.body ?? "";
  const text = `${title}\n${body}`;
  const firstLine = (src.kind === "commit" ? body.split("\n")[0] : title) ?? "";
  const revert = /^\s*revert\b/i.test(firstLine) || /^\s*revert\b/i.test(title);
  const labels = (src.labels ?? []).map((l) => String(l).toLowerCase());
  return {
    kind: src.kind, number: src.number ?? null, sha: src.sha ?? null, url: src.url ?? null,
    title: (title || firstLine).slice(0, 140), createdAt: src.createdAt,
    revert, revertRefs: revert ? revertTargets(title, body, repo) : null,
    cause: causeRefs(text, repo),
    regressionLabel: labels.includes("regression"),
    refs: { nums: referencedNumbers(text, repo), shas: referencedShas(text) },
  };
}

/** What a revert names: its title and its "Reverts …" / "This reverts commit …" lines, not every mention. */
function revertTargets(title, body, repo) {
  const lines = [title, ...String(body ?? "").split("\n").filter((l) => /^\s*(this\s+)?reverts?\b/i.test(l)).map((l) => l.split(/\.\s/)[0])].join("\n");
  return { nums: referencedNumbers(lines, repo), shas: referencedShas(lines) };
}

const shaHit = (shas, pr) => {
  const full = [pr.mergeSha, pr.headSha].filter(Boolean).map((x) => x.toLowerCase());
  return shas.some((h) => full.some((f) => f.startsWith(h)));
};

/**
 * An index of evidence by what its text names: PR/issue numbers, and SHA prefixes (7 characters). Every rule in
 * evidenceAgainst() needs the evidence to name the PR's number or one of its SHAs, and refs holds every name in
 * the text, so looking candidates up here gives the same answers as scanning all evidence, without the scan.
 */
export function indexEvidence(list) {
  const byNum = new Map(), bySha = new Map();
  for (const ev of list ?? []) {
    for (const n of ev.refs?.nums ?? []) { if (!byNum.has(n)) byNum.set(n, []); byNum.get(n).push(ev); }
    for (const h of ev.refs?.shas ?? []) { const k = h.slice(0, 7); if (!bySha.has(k)) bySha.set(k, []); bySha.get(k).push(ev); }
  }
  return (pr) => {
    const out = new Set(byNum.get(pr.number) ?? []);
    for (const sha of [pr.mergeSha, pr.headSha]) for (const ev of bySha.get(String(sha ?? "").slice(0, 7).toLowerCase()) ?? []) out.add(ev);
    return [...out];
  };
}

/** Why an evidence item says this PR didn't stand, or null. */
export function evidenceAgainst(pr, ev) {
  if (ev.kind === "pr" && ev.number === pr.number) return null;
  if (ev.kind === "commit" && ev.sha && [pr.mergeSha, pr.headSha].includes(ev.sha)) return null;
  const names = (r) => r && (r.nums.has(pr.number) || shaHit(r.shas, pr));
  const what = ev.kind === "commit" ? `commit ${String(ev.sha ?? "").slice(0, 7)}` : ev.kind === "bug" ? `Bug #${ev.number}` : `PR #${ev.number}`;
  if (ev.revert && names(ev.revertRefs)) return { rule: "revert", text: `Reverted by ${what}: ${ev.title}`, url: ev.url, at: ev.createdAt };
  if (names(ev.cause)) return { rule: "cause", text: `${what} attributes cause: "${ev.cause.phrases[0] ?? ""}"`, url: ev.url, at: ev.createdAt };
  if (ev.regressionLabel && names(ev.refs)) return { rule: "regression-label", text: `${what} is labeled regression and links it: ${ev.title}`, url: ev.url, at: ev.createdAt };
  return null;
}

// ---------- train PR bodies (until train-metadata, CONTRACT §4, is written) ----------

const ADMIN = /head changed|not ready|already|stale|superseded|conflict-free|withdrawn|out of scope|draft|no longer ready/i;
const FAILURE = /fail|introduced|culprit|regress|broke|break|error|timeout|crash/i;

/** Included PRs (the "| #n |" table rows) and left-out PRs ("- #a, #b: reason") from a train PR's description. */
export function parseTrainBody(body) {
  const included = [], leftOut = [];
  if (!body) return { included, leftOut };
  let section = null;
  const addOut = (text) => {
    const i = text.indexOf(":");
    const head = i >= 0 ? text.slice(0, i) : text, reason = i >= 0 ? text.slice(i + 1).trim() : "";
    for (const m of head.matchAll(/#(\d+)/g)) leftOut.push({ pr: Number(m[1]), reason: reason.slice(0, 200), failure: FAILURE.test(reason) && !ADMIN.test(reason) });
  };
  for (const raw of body.split("\n")) {
    const line = raw.trim();
    // Section labels as a heading ("## Included PRs"), bold ("**Included PRs**") or plain text.
    const label = line.replace(/^#+\s*/, "").replace(/^\*\*/, "");
    if (/^included prs?\b/i.test(label)) { section = "in"; continue; }
    const out = /^left out\b:?\s*(.*)$/i.exec(label);
    if (out) { section = "out"; if (out[1] && !/^none\b/i.test(out[1])) addOut(out[1]); continue; }
    if (/^<details|^#+\s/.test(line)) { section = null; continue; }
    if (section === "in") {
      // A table row "| #n | ..." or a list item "- #n — sha — ...": the first number is the PR.
      const m = /^\|\s*#(\d+)\s*\|/.exec(line) ?? /^[-*]\s*#(\d+)\b/.exec(line);
      if (m) { const pr = Number(m[1]); if (!included.includes(pr)) included.push(pr); }
      else if (line && !line.startsWith("|")) section = null;
    } else if (section === "out") {
      if (line.startsWith("-") || line.startsWith("*")) addOut(line.replace(/^[-*]\s*/, ""));
      else if (line) section = null;
    }
  }
  return { included, leftOut };
}

// ---------- task types ----------

export const TASK_TYPES = ["documentation", "bug", "feature", "tooling/chore", "other"];

/** documentation, bug, feature, tooling/chore or other, from the closing issue's type and labels (then the PR's labels). */
export function taskType(pr, enablementLabels = []) {
  const labels = new Set([...(pr.labels ?? []), ...(pr.closing ?? []).flatMap((c) => c.labels ?? [])].map((l) => String(l).toLowerCase()));
  const types = new Set((pr.closing ?? []).map((c) => String(c.type ?? "").toLowerCase()).filter(Boolean));
  const has = (...xs) => xs.some((x) => labels.has(x));
  if (has("documentation", "docs", "doc")) return "documentation";
  if (types.has("bug") || has("bug", "defect", "regression")) return "bug";
  if (has("tooling", "chore", "stream:tools", "ci", "build", "dependencies", ...enablementLabels.map((l) => l.toLowerCase()))) return "tooling/chore";
  if (types.has("feature") || types.has("requirement") || types.has("task") || has("feature", "enhancement")) return "feature";
  return "other";
}

// ---------- §4.2: acceptance ----------

/**
 * Settles one task PR. pr: { number, createdAt, mergedAt, state, verdicts, changesRequested, mergeSha, headSha }.
 * trains: its train memberships [{ t, role: "included" | "left", reason, failure }]. evidence: the repo's
 * evidenceOf() items. A PR regressed only when, inside the window after merge, a revert names it, a Bug or
 * PR attributes cause to it (#n or its merge/head SHA after "caused by", "introduced by", "regression
 * from", "broke", "culprit"), or a Bug labeled regression links it. A Bug that merely mentions it doesn't count.
 * Returns { outcome, mergedAt, corrective, reasons, via, evidence }.
 * outcome: "open" | "rejected" | "pending" | "regressed" | "corrected" | "accepted".
 */
export function settle(pr, trains, evidence, now, stabilizationDays) {
  const included = trains.filter((m) => m.role !== "left");
  const mergedTrain = included.map((m) => m.t).filter((t) => t.mergedAt).sort((a, b) => a.mergedAt - b.mergedAt)[0] ?? null;
  const mergedAt = pr.mergedAt ?? mergedTrain?.mergedAt ?? null;
  const via = pr.mergedAt ? "direct" : mergedTrain ? "train" : null;
  const reasons = [];
  const before = (x) => x.at == null || mergedAt == null || x.at <= mergedAt;
  if ((pr.verdicts ?? []).some((v) => v.verdict === "Not Ready" && before(v))) reasons.push("Not Ready verdict");
  if ((pr.changesRequested ?? []).some((at) => mergedAt == null || at == null || at <= mergedAt)) reasons.push("changes requested");
  const dropped = trains.find((m) => (m.role === "left" && m.failure) || (m.role !== "left" && !m.t.mergedAt && m.t.state === "CLOSED"));
  if (dropped) reasons.push(dropped.role === "left" ? `left out of train #${dropped.t.number}: ${dropped.reason}` : `dropped: train #${dropped.t.number} closed`);
  const corrective = reasons.length > 0;
  if (!mergedAt) return { outcome: pr.state === "OPEN" ? "open" : "rejected", mergedAt: null, corrective, reasons, via, evidence: [] };
  const windowEnd = mergedAt + stabilizationDays * DAY;
  const found = [];
  for (const ev of evidence ?? []) {
    if (!(ev.createdAt >= mergedAt && ev.createdAt <= Math.min(windowEnd, now))) continue;
    const hit = evidenceAgainst(pr, ev);
    if (hit) found.push(hit);
  }
  if (found.length) return { outcome: "regressed", mergedAt, corrective, reasons: [...reasons, found[0].rule], via, evidence: found };
  if (now < windowEnd) return { outcome: "pending", mergedAt, corrective, reasons, via, evidence: [] };
  return { outcome: corrective ? "corrected" : "accepted", mergedAt, corrective, reasons, via, evidence: [] };
}

/** O, R and A for a set of settled attempts. R counts only decided attempts (not open, not pending). */
export function acceptance(settled) {
  const n = (k) => settled.filter((s) => s.outcome === k).length;
  const counts = { open: n("open"), pending: n("pending"), rejected: n("rejected"), regressed: n("regressed"), corrected: n("corrected"), accepted: n("accepted") };
  // Merged with no corrective cycle and nothing against it yet: accepted provisionally. The stabilization
  // window can still take it back (a revert or a bug blaming it), so it's counted, and shown as provisional.
  counts.provisional = settled.filter((s) => s.outcome === "pending" && !s.corrective).length;
  const O = settled.length;
  const decided = counts.rejected + counts.regressed + counts.corrected + counts.accepted + counts.pending;
  const R = decided > 0 ? (counts.accepted + counts.provisional) / decided : null;
  return { O, decided, R, A: R == null ? null : accepted(O, R), counts };
}

// ---------- the whole view ----------

const sum = (xs, f = (x) => x) => xs.reduce((a, x) => a + (Number(f(x)) || 0), 0);
const tokTotal = (t) => (t ? (t.input || 0) + (t.cachedInput || 0) + (t.cacheWrite || 0) + (t.output || 0) + (t.reasoning || 0) : 0);
/** The agent a ledger line ran as: its `agent` (the session ledger records it exactly as the harness named it), else,
 * for a line written before the ledger had `agent`, its `role`; an unknown agent is labeled with its harness. */
const agentOf = (l) => {
  const a = typeof l.agent === "string" && l.agent.trim() ? l.agent.trim() : (typeof l.role === "string" && l.role.trim() ? l.role.trim() : "unknown");
  return a === "unknown" ? `unknown (${l.harness ?? "unknown harness"})` : a;
};
export const isoDay = (ms) => new Date(ms).toISOString().slice(0, 10);
const daysBetween = (startMs, endMs) => { const out = []; for (let t = Date.parse(isoDay(startMs)); t < endMs; t += DAY) out.push(isoDay(t)); return out; };

/** A PR's agent work, from its pr-metadata (agents[]). */
function metaWork(meta) {
  const agents = Array.isArray(meta?.agents) ? meta.agents : [];
  return { active: sum(agents, (a) => a.activeSeconds), tokens: sum(agents, (a) => tokTotal(a.tokens)), agents };
}

/** "<harness> · <model>" of the developer that did a PR's work (the most active one). A PR's acceptance judges its
 * developer; the other roles (architect, security, project management…) don't write the change, so they are never
 * the key. Returns "no-developer" when the metadata names agents but no developer, null when nothing was recorded. */
// The same harness is written "Claude Code" in a PR's metadata and "claude-code" in the ledger: one name, lower case with hyphens.
export const harnessName = (h) => String(h ?? "").trim().toLowerCase().replace(/\s+/g, "-") || "unknown";
export function agentKey(meta, ledgerSessions) {
  const agents = Array.isArray(meta?.agents) ? meta.agents : [];
  const top = agents.filter((a) => a.role === "developer").sort((a, b) => (b.activeSeconds || 0) - (a.activeSeconds || 0))[0];
  if (top) return `${harnessName(top.harness)} · ${top.model ?? "unknown"}`;
  if (agents.length) return "no-developer";
  const s = [...(ledgerSessions ?? [])].sort((a, b) => (b.activeSeconds || 0) - (a.activeSeconds || 0))[0];
  if (s) return `${harnessName(s.harness)} · ${topModel(s) ?? "unknown"}`;
  return null;
}
const topModel = (line) => [...(line.models ?? [])].sort((a, b) => (b.calls || 0) - (a.calls || 0))[0]?.model ?? null;

/** Splits a ledger line's tokens across its models by calls. */
function tokensByModel(line) {
  const ms = (line.models ?? []).filter((m) => m?.model);
  const total = tokTotal(line.tokens);
  if (!ms.length) return [{ model: "unknown", share: 1, total, tokens: line.tokens ?? {} }];
  const calls = sum(ms, (m) => m.calls);
  return ms.map((m) => {
    const share = calls > 0 ? (m.calls || 0) / calls : 1 / ms.length;
    const t = {};
    for (const [k, v] of Object.entries(line.tokens ?? {})) t[k] = (Number(v) || 0) * share;
    return { model: m.model, share, total: total * share, tokens: t };
  });
}

/**
 * Overages (C_tok cash) in [pStart, pEnd). A number is a flat monthly figure, apportioned. A list holds dated
 * entries, {month: "YYYY-MM", provider, amount} (or {date, amount}): each month's amount is spread over that
 * month's days and counted for the days that fall in the period. An entry may name its `account` (see ACCOUNTS).
 * Returns { total, byProvider, byAccount } (byAccount: "" holds what names no account).
 */
export function overagesInPeriod(overages, pStart, pEnd) {
  const days = (pEnd - pStart) / DAY;
  if (typeof overages === "number") return { total: apportion(overages, days), byProvider: overages ? { all: apportion(overages, days) } : {}, byAccount: overages ? { "": apportion(overages, days) } : {} };
  const byProvider = {}, byAccount = {};
  let total = 0;
  for (const o of Array.isArray(overages) ? overages : []) {
    const amount = Number(o.amount) || 0;
    if (!amount) continue;
    let start, end;
    const m = /^(\d{4})-(\d{2})$/.exec(String(o.month ?? ""));
    if (m) { start = Date.UTC(+m[1], +m[2] - 1, 1); end = Date.UTC(+m[1], +m[2], 1); }
    else { const t = Date.parse(o.date); if (!Number.isFinite(t)) continue; start = t; end = t + DAY; }
    const overlap = Math.max(0, Math.min(end, pEnd) - Math.max(start, pStart));
    const part = amount * overlap / (end - start);
    if (part <= 0) continue;
    total += part;
    const k = o.provider || "other";
    byProvider[k] = (byProvider[k] ?? 0) + part;
    const a = typeof o.account === "string" ? o.account : "";
    byAccount[a] = (byAccount[a] ?? 0) + part;
  }
  return { total, byProvider, byAccount };
}

/** Default minutes of the owner's time per event, for C_hum (activity-based, §2.1 and §7.3). */
export const HUMAN_MINUTES = { question: 10, merge: 5, train: 0, alert: 2 };

/**
 * The owner's time in the period, at the loaded rate: counted events × minutes each, plus a fixed weekly
 * figure for oversight that leaves no event (directing agents, reading reports). events: { question, merge,
 * train, alert } counts. Agent runtime is never human time: it's in tokens and licenses.
 */
export function humanCost(conf, events, days, oversightDays = days, oversightShare = 1) {
  const per = { ...HUMAN_MINUTES, ...(conf.humanMinutes ?? {}) };
  const rows = Object.keys(per).map((k) => ({ kind: k, count: events?.[k] ?? null, minutes: Number(per[k]) || 0,
    hours: ((events?.[k] ?? 0) * (Number(per[k]) || 0)) / 60 }));
  const weekly = Number(conf.oversightHoursWeekly) || 0;
  const hours = sum(rows, (r) => r.hours) + weekly * oversightDays / 7 * oversightShare;
  const rate = Number(conf.loadedRate) || 0;
  return { hours, cost: rate * hours, rate, rows, weeklyHours: weekly * oversightDays / 7 * oversightShare, oversightDays, oversightShare };
}

// ---------- accounts: one subscription's cost, shared by usage between the projects that use it ----------
// An account is a plan you pay for: the default Claude account ("claude"), each Claude identity ("claude:<key>"),
// Codex ("codex") and Copilot ("copilot"). A plan line, an overage or the compute line names the account it
// belongs to; one that names none (the lines written before accounts existed) stays whole in every project's cost,
// as it always did, until it is assigned. An assigned line is charged to a project by that project's share of the
// account's tokens in the period: its tokens ÷ every token the account used, including other repositories' and
// sessions that belong to no project. Usage that belongs to no tracked project is never charged to one.

/** compute's account when it is deliberately tied to none: it stays whole, like an unassigned line. */
export const NOT_TIED = "none";
export const DEFAULT_ACCOUNT = "claude";

/** The accounts a cost line can belong to: [{ key, name }], from the configured Claude identities. */
export function accountList(identities = []) {
  return [{ key: DEFAULT_ACCOUNT, name: "Claude · default account" },
    ...(identities ?? []).filter((i) => i?.key).map((i) => ({ key: `claude:${i.key}`, name: `Claude · ${i.name || i.key}` })),
    { key: "codex", name: "Codex" }, { key: "copilot", name: "Copilot" }];
}

/** An account's display name; an account no longer configured (an identity removed) keeps a readable name. */
export function accountName(key, names = []) {
  return (names ?? []).find((a) => a.key === key)?.name ?? (String(key).startsWith("claude:") ? `Claude · ${String(key).slice(7)}` : String(key));
}

/** A config folder in one comparable form: under the home folder as "~/…", no trailing slash. */
export function normalizeDir(dir, home) {
  let d = String(dir ?? "").trim().replace(/\/+$/, "");
  const h = String(home ?? "").replace(/\/+$/, "");
  if (h && (d === h || d.startsWith(`${h}/`))) d = `~${d.slice(h.length)}`;
  return d;
}

/**
 * A function from a ledger row to the account that ran it, or null when that can't be told. Codex and Copilot rows
 * are those harnesses' accounts. A Claude row's `account` (the config folder its transcript came from; written by
 * the collector) is matched to the default folder (~/.claude) or an identity's configDir; a row without one (older
 * rows) takes the identity its repository is configured with (repoIdentity(repo): a key, null for the default
 * account, undefined for a repository not configured), and a row with neither belongs to no account.
 */
export function accountResolver({ identities = [], repoIdentity = () => undefined, home = "" } = {}) {
  const dirs = new Map(identities.filter((i) => i?.key && i.configDir).map((i) => [normalizeDir(String(i.configDir).replace(/^~(?=\/|$)/, home), home), `claude:${i.key}`]));
  dirs.set("~/.claude", DEFAULT_ACCOUNT);
  return (row) => {
    if (row?.harness === "codex") return "codex";
    if (row?.harness === "copilot-cli") return "copilot";
    if (row?.harness !== "claude-code") return null;
    if (typeof row.account === "string" && row.account) return dirs.get(normalizeDir(row.account, home)) ?? null;
    if (!row.repo) return null;
    const id = repoIdentity(row.repo); // undefined: a repository outside the tracked projects, which has no identity either
    return id ? `claude:${id}` : DEFAULT_ACCOUNT;
  };
}

/**
 * Gives a row that names no repository the one it ran in, when its folder says so without guessing: a Herdr worktree
 * (`~/.herdr/worktrees/<folder>/…`, whose git remote can't be read once the worktree is removed) belongs to the one
 * repository whose clone folder is named <folder>. folders: [{ repo, names }]. A name two repositories share, or none,
 * leaves the row as it was. Returns new rows; the input is untouched.
 */
export function resolveRepos(rows, folders) {
  const byName = new Map();
  for (const f of folders ?? []) for (const n of f.names ?? []) byName.set(n, byName.has(n) && byName.get(n) !== f.repo ? null : f.repo);
  return (rows ?? []).map((r) => {
    if (r.repo || typeof r.cwd !== "string") return r;
    const m = /\/\.herdr\/worktrees\/([^/]+)\//.exec(r.cwd);
    const repo = m ? byName.get(m[1]) : null;
    return repo ? { ...r, repo, repoFrom: "worktree" } : r;
  });
}

/** The account a legacy cost line (one that names none) belongs to: Codex and ChatGPT lines to Codex, Copilot lines to
 *  Copilot, anything else, Claude or not recognised, to the default Claude account. */
export function legacyAccount(name) {
  const n = String(name ?? "");
  return /codex|chatgpt|openai/i.test(n) ? "codex" : /copilot/i.test(n) ? "copilot" : DEFAULT_ACCOUNT;
}

/**
 * The roi settings with every cost line given its account. Config written before accounts has global plan lines,
 * overages and compute with none: each is the default Claude account's (a Codex or Copilot line, by its name or
 * provider, is that harness's account). A line that names an account keeps it; "none" for compute keeps it unsplit.
 * Returns new objects: the config is never rewritten by reading it; the per-account shape is saved with Cost inputs.
 */
export function withAccounts(roi) {
  const out = { ...roi };
  out.licenses = (Array.isArray(roi.licenses) ? roi.licenses : []).map((l) => (typeof l.account === "string" && l.account ? l : { ...l, account: legacyAccount(l.name) }));
  if (Array.isArray(roi.overages)) out.overages = roi.overages.map((o) => (typeof o.account === "string" && o.account ? o : { ...o, account: legacyAccount(o.provider) }));
  else if (Number(roi.overages)) out.overagesAccount = typeof roi.overagesAccount === "string" && roi.overagesAccount ? roi.overagesAccount : DEFAULT_ACCOUNT; // a flat monthly figure
  out.computeAccount = typeof roi.computeAccount === "string" && roi.computeAccount ? roi.computeAccount : DEFAULT_ACCOUNT;
  return out;
}

/**
 * What an account-assigned cost line costs one project. plans, overages and compute are { account: amount } for
 * the period (an account "" is not an account: skipped). allRows is every ledger row of the period (any repository,
 * and sessions with none), mineRows this project's; tokens are counted as the rest of ROI counts them. Per account:
 * share = project tokens ÷ account tokens (0 when the account had no tokens: nothing is charged, never a division
 * by zero), charged = cost × share. `shares` ({ account: fraction }) replaces the computed shares, so a trend
 * bucket can be charged at its period's share. Returns { rows, charged: { plans, overages, compute }, unattributed }:
 * unattributed is each account's tokens from sessions that belong to no project, charged to none.
 */
export function splitByAccount({ plans = {}, overages = {}, compute = {}, names = [], allRows = [], mineRows = [], accountOf: resolver, shares = null }) {
  const accountOf = resolver ?? (() => null);
  const count = (rows, only) => {
    const out = {};
    for (const r of rows) { const a = accountOf(r); if (a && (!only || only(r))) out[a] = (out[a] ?? 0) + tokTotal(r.tokens); }
    return out;
  };
  const all = count(allRows), mine = count(mineRows), none = count(allRows, (r) => !r.repo);
  const keys = [];
  for (const m of [plans, overages, compute]) for (const [k, v] of Object.entries(m)) if (k && Number(v) && !keys.includes(k)) keys.push(k);
  const rank = (k) => { const i = (names ?? []).findIndex((a) => a.key === k); return i < 0 ? 1e9 : i; };
  keys.sort((a, b) => rank(a) - rank(b) || a.localeCompare(b));
  const charged = { plans: 0, overages: 0, compute: 0 };
  const rows = keys.map((account) => {
    const p = plans[account] ?? 0, o = overages[account] ?? 0, c = compute[account] ?? 0;
    const tokens = all[account] ?? 0, own = mine[account] ?? 0;
    const share = shares ? (shares[account] ?? 0) : tokens > 0 ? own / tokens : 0;
    charged.plans += p * share; charged.overages += o * share; charged.compute += c * share;
    return { account, name: accountName(account, names), plans: p, overages: o, compute: c, cost: p + o + c, tokens, mine: own, unattributed: none[account] ?? 0,
      share, charged: (p + o + c) * share, note: tokens > 0 ? null : "no usage in the period: nothing charged" };
  });
  const unattributed = Object.entries(none).filter(([, t]) => t > 0).map(([account, tokens]) => ({ account, name: accountName(account, names), tokens }))
    .sort((a, b) => rank(a.account) - rank(b.account) || a.account.localeCompare(b.account));
  return { rows, charged, unattributed };
}

/** The days of [pStart, pEnd) a plan is charged: all of them, or only those on or after its optional "from" month ("YYYY-MM", UTC). An invalid "from" is ignored. */
export function planDays(from, pStart, pEnd) {
  const m = typeof from === "string" ? /^(\d{4})-(0[1-9]|1[0-2])$/.exec(from.trim()) : null;
  const days = (pEnd - pStart) / DAY;
  if (!m) return days;
  return Math.max(0, Math.min(days, (pEnd - Date.UTC(+m[1], +m[2] - 1, 1)) / DAY));
}

const MONTH_KEY = /^(\d{4})-(0[1-9]|1[0-2])$/;

/** The valid entries of a plan's `months` ({ "YYYY-MM": amount paid }): bad keys and amounts (negative, not a number) are dropped, never thrown on. */
export function planMonths(months) {
  const out = {};
  if (!months || typeof months !== "object" || Array.isArray(months)) return out;
  for (const [k, v] of Object.entries(months)) {
    if (!MONTH_KEY.test(k) || v == null || v === "" || typeof v === "boolean" || typeof v === "object") continue;
    const n = Number(v);
    if (Number.isFinite(n) && n >= 0) out[k] = n;
  }
  return out;
}

/**
 * What one plan line costs in [pStart, pEnd). Without valid `months` that is the flat monthly figure apportioned by
 * days (apportion × planDays), exactly as before. With them each calendar month the period touches (UTC) costs
 * months[m] when present, else `monthly` (0 for a month before `from`), and the period is charged that cost × the
 * days of the period inside the month ÷ the days of the month, the way overages are.
 */
export function planCost(l, pStart, pEnd) {
  const months = planMonths(l?.months);
  if (!Object.keys(months).length) return apportion(l?.monthly, planDays(l?.from, pStart, pEnd));
  if (!(pEnd > pStart) || !Number.isFinite(pStart) || !Number.isFinite(pEnd)) return 0;
  const f = typeof l.from === "string" ? MONTH_KEY.exec(l.from.trim()) : null;
  const fromKey = f ? `${f[1]}-${f[2]}` : null;
  const monthly = Number(l.monthly) || 0;
  let total = 0;
  const first = new Date(pStart), last = new Date(pEnd - 1);
  for (let y = first.getUTCFullYear(), mo = first.getUTCMonth(); y < last.getUTCFullYear() || (y === last.getUTCFullYear() && mo <= last.getUTCMonth()); mo++) {
    if (mo > 11) { mo = 0; y++; }
    const key = `${y}-${String(mo + 1).padStart(2, "0")}`;
    const cost = key in months ? months[key] : fromKey && key < fromKey ? 0 : monthly;
    const start = Date.UTC(y, mo, 1), end = Date.UTC(y, mo + 1, 1);
    total += cost * Math.max(0, Math.min(end, pEnd) - Math.max(start, pStart)) / (end - start);
  }
  return total;
}

/**
 * The part of the owner's weekly oversight allowance one project carries: it is one person's hours, so each project is charged its
 * share of the tracked projects' agent activity in the window from when oversight starts (its ledger activeSeconds ÷ all tracked projects'), never the whole
 * allowance in every project. No activity anywhere in the window, or no list of tracked projects: the whole allowance, as before.
 */
export function oversightShare(data, inWindow, mine) {
  const tracked = data.trackedRepos;
  if (!data.allLedger || !tracked?.length) return 1;
  const active = (rows) => sum(rows, (l) => Number(l.activeSeconds) || 0);
  const isTracked = (l) => l.repo && tracked.some((r) => sameRepo(r, l.repo));
  const all = active(data.allLedger.filter((l) => inWindow(l) && isTracked(l)));
  return all > 0 ? Math.min(1, active(mine.filter((l) => isTracked(l) && inWindow(l))) / all) : 1;
}

// ---------- the kind of work an agent session did ----------
/** The kinds of agent work Cost by line splits the agents' spend into, in chart order. */
export const WORK_KINDS = [
  { key: "planning", name: "Planning (agents)", what: "architect, project-manager and issue-plan-author sessions, and plan review (codex-plan-reviewer)" },
  { key: "development", name: "Development (agents)", what: "developer sessions (any developer agent)" },
  { key: "qa", name: "QA (agents)", what: "qa-analyst sessions" },
  { key: "review", name: "Review (agents)", what: "code, security, conformance and delivery review (reviewer role other than plan review)" },
  { key: "other", name: "Other agent work", what: "Director/lead sessions, business-analyst, document-writer, designer, performance-coach, general-purpose, fork, explore, web-fetch and any session with no or an unknown role" },
];
/** role (or, for a row with no role, its agent) -> kind. A reviewer whose agent is a plan reviewer is Planning. */
export const WORK_KIND_OF_ROLE = { architect: "planning", "project-manager": "planning", "issue-plan-author": "planning", developer: "development", "qa-analyst": "qa", reviewer: "review" };
export function workKind(row) {
  const role = String(row?.role ?? "").trim().toLowerCase(), agent = String(row?.agent ?? "").trim().toLowerCase();
  if (/plan-review/.test(agent)) return "planning";
  const r = role && role !== "unknown" ? role : agent;
  return WORK_KIND_OF_ROLE[r] ?? "other";
}

/** The period's cost components before enablement is moved out (accrual), from config. */
function directCosts(conf, pStart, pEnd, O, ledgerLines, events, github, activityFrom, usage) {
  const days = (pEnd - pStart) / DAY;
  const notes = [];
  const over = overagesInPeriod(conf.overages, pStart, pEnd);
  if (typeof conf.overages === "number" && conf.overagesAccount && over.total) over.byAccount = { [conf.overagesAccount]: over.total };
  // Plans, overages and compute that belong to an account are charged by usage (splitByAccount); the rest stays whole.
  const plansBy = {};
  for (const l of conf.licenses ?? []) { const a = typeof l.account === "string" ? l.account : ""; plansBy[a] = (plansBy[a] ?? 0) + planCost(l, pStart, pEnd); }
  const computeAccount = typeof conf.computeAccount === "string" && conf.computeAccount !== NOT_TIED ? conf.computeAccount : "";
  const computeAll = apportion(conf.computeMonthly, days);
  const sharing = typeof usage?.accountOf === "function"; // without a way to tell a row's account nothing can be split: every line stays whole
  if (!sharing) { plansBy[""] = sum(Object.values(plansBy)); for (const k of Object.keys(plansBy)) if (k) delete plansBy[k]; }
  const overBy = sharing ? over.byAccount ?? {} : { "": over.total };
  const split = splitByAccount({ plans: plansBy, overages: overBy, compute: computeAccount && sharing ? { [computeAccount]: computeAll } : {}, names: conf.accounts,
    allRows: usage?.allRows ?? ledgerLines, mineRows: ledgerLines, accountOf: usage?.accountOf, shares: usage?.shares });
  const whole = { plans: plansBy[""] ?? 0, overages: overBy[""] ?? 0, compute: computeAccount && sharing ? 0 : computeAll };
  // The agent spend (plans + overages + account-tied compute charged to this project) by kind of work: within an account, in
  // proportion to the tokens this project's rows of each kind used on it in the period; an account with none of this project's rows
  // in the period (a bucket without work) takes the period's mix (usage.mixes); a line tied to no account takes the mix of all its rows.
  const kinds = Object.fromEntries(WORK_KINDS.map((k) => [k.key, 0])), mix = {};
  const tally = (pick) => { const t = {}; for (const l of ledgerLines) if (pick(l)) { const k = workKind(l); t[k] = (t[k] ?? 0) + tokTotal(l.tokens); } return t; };
  const divide = (amount, t, fallback) => {
    const total = sum(Object.values(t), (v) => v);
    const f = total > 0 ? Object.fromEntries(Object.entries(t).map(([k, v]) => [k, v / total])) : fallback ?? { other: 1 };
    for (const [k, v] of Object.entries(f)) kinds[k] = (kinds[k] ?? 0) + amount * v;
    return total > 0 ? f : null;
  };
  for (const r of split.rows) { const f = divide(r.charged, usage?.accountOf ? tally((l) => usage.accountOf(l) === r.account) : {}, usage?.mixes?.[r.account]); if (f) mix[r.account] = f; }
  const wf = divide(whole.plans + whole.overages, tally(() => true), usage?.mixes?.[""]);
  if (wf) mix[""] = wf;
  const lic = whole.plans + split.charged.plans, cmp = whole.compute + split.charged.compute;
  const tok = whole.overages + split.charged.overages;
  let hum = 0, humBasis = null, human = null;
  if (conf.loadedRate > 0 && conf.humanHoursMonthly > 0) { hum = conf.loadedRate * apportion(conf.humanHoursMonthly, days); humBasis = "monthly"; }
  else if (conf.loadedRate > 0) {
    // Oversight is time spent on agent work, so it starts when the work does (the first PR, or roi.oversightFrom).
    const from = Math.max(pStart, activityFrom ?? pStart);
    human = humanCost(conf, events, days, Math.max(0, (pEnd - from) / DAY), usage?.oversightShare ?? 1); hum = human.cost; humBasis = "events";
  }
  else notes.push("hum");
  const ghc = githubCost(github?.items, github?.repos ?? [], pStart, pEnd);
  return { tok, hum, cmp, lic, whole, kinds, kindMix: mix, kindCompute: split.charged.compute, accounts: split.rows, unattributed: split.unattributed, gh: ghc.total, ghByProduct: ghc.byProduct, ghOrgWide: ghc.orgWide, humBasis, human, overages: over, notes, premiumRequests: sum(ledgerLines, (l) => l.cost?.premiumRequests), credits: sum(ledgerLines, (l) => l.cost?.credits) };
}

/**
 * CI in [pStart, pEnd): each workflow run's billable minutes (jobs rounded up, self-hosted free), and its share
 * of the Actions dollars GitHub billed in the period, by minutes weighted for the runner's price. A run belongs
 * to a task PR, a train, or neither (main, Dependabot, the wiki). runs: [{ repo, at, pr, minutes, weighted }].
 */
export function ciFigures(runs, actionsCost, isTrain, isTask, pStart, pEnd) {
  const inP = runsBetween(runs, pStart, pEnd).filter((r) => r.minutes != null);
  const totalW = sum(inP, (r) => r.weighted);
  const byKind = { task: { minutes: 0, cost: 0, runs: 0 }, train: { minutes: 0, cost: 0, runs: 0 }, other: { minutes: 0, cost: 0, runs: 0 } };
  const perPr = new Map();
  for (const r of inP) {
    const cost = totalW > 0 ? (actionsCost || 0) * r.weighted / totalW : 0;
    const key = r.pr != null ? `${r.repo}#${r.pr}` : null;
    const kind = key && isTrain(key) ? "train" : key && isTask(key) ? "task" : "other";
    const k = byKind[kind];
    k.minutes += r.minutes; k.cost += cost; k.runs += 1;
    if (kind !== "other") { const x = perPr.get(key) ?? { minutes: 0, cost: 0, runs: 0 }; x.minutes += r.minutes; x.cost += cost; x.runs += 1; perPr.set(key, x); }
  }
  return { runs: inP.length, minutes: sum(inP, (r) => r.minutes), byKind, perPr, actionsCost: actionsCost || 0 };
}

/** The runs in [pStart, pEnd) of a list sorted by `at` (buildRoi sorts it once), by binary search. */
export function runsBetween(sorted, pStart, pEnd) {
  if (!sorted?.length) return [];
  const first = (t) => { let lo = 0, hi = sorted.length; while (lo < hi) { const mid = (lo + hi) >> 1; if (sorted[mid].at < t) lo = mid + 1; else hi = mid; } return lo; };
  return sorted.slice(first(pStart), first(pEnd));
}

/** Minutes within which merges count as one automated batch. */
export const MERGE_BATCH_MINUTES = 5;
/** Returns t => true when another merge in `times` lies within MERGE_BATCH_MINUTES of t (an automated batch). */
export function batchMerges(times) {
  const sorted = times.filter(Number.isFinite).sort((a, b) => a - b);
  const w = MERGE_BATCH_MINUTES * 60000;
  return (t) => {
    let lo = 0, hi = sorted.length;
    while (lo < hi) { const mid = (lo + hi) >> 1; if (sorted[mid] < t) lo = mid + 1; else hi = mid; }
    // sorted[lo] is t itself (or the next one); look at the merges either side of it.
    let n = 0;
    for (let i = Math.max(0, lo - 1); i < Math.min(sorted.length, lo + 2); i++) if (Math.abs(sorted[i] - t) <= w) n += 1;
    return n >= 2;
  };
}

/** Median and 90th percentile of a list of numbers (null when empty). */
export function spread(xs) {
  const v = xs.filter(Number.isFinite).sort((a, b) => a - b);
  if (!v.length) return { n: 0, median: null, p90: null };
  const q = (f) => v[Math.min(v.length - 1, Math.floor(f * (v.length - 1) + 0.5))];
  return { n: v.length, median: q(0.5), p90: q(0.9) };
}

/**
 * Flow (time, not cost): for task PRs merged in the period, hours from opened to merged and, where Director
 * recorded when the task reached Complete, from Complete to merged. Waiting time is never charged as effort.
 */
export function flowTimes(settled, pStart, pEnd) {
  const merged = settled.filter((s) => s.mergedAt != null && s.mergedAt >= pStart && s.mergedAt < pEnd);
  const lead = merged.map((s) => (s.mergedAt - s.pr.createdAt) / 3600000);
  const queue = merged.filter((s) => s.pr.completeAt != null && s.pr.completeAt <= s.mergedAt).map((s) => (s.mergedAt - s.pr.completeAt) / 3600000);
  const build = merged.filter((s) => s.pr.completeAt != null && s.pr.completeAt >= s.pr.createdAt).map((s) => (s.pr.completeAt - s.pr.createdAt) / 3600000);
  return { merged: merged.length, lead: spread(lead), queue: spread(queue), toComplete: spread(build) };
}

/**
 * Everything for one period [pStart, pEnd). data: { prs (task PRs), trains, evidence (by repo), ledger }.
 * Returns figures plus the per-PR rows the charts use.
 */
export function periodFigures(data, conf, pStart, pEnd, now, shares = null, mixes = null) {
  const days = (pEnd - pStart) / DAY;
  const inP = (t) => t != null && t >= pStart && t < pEnd;
  const trainsOf = data.trainsOf ?? (() => []);
  const prs = data.prs.filter((p) => inP(p.createdAt));
  const ledger = data.ledger.filter((l) => { const t = Date.parse(l.day); return t >= pStart - DAY / 2 && t < pEnd; });
  const settled = prs.map((p) => (data.settleOf ? data.settleOf(p) : { pr: p, ...settle(p, trainsOf(p), data.evidence[p.repo] ?? [], now, conf.stabilizationDays) }));
  const acc = acceptance(settled);

  // Cost: direct components from config, then enablement moved out and amortized (§4.9 matching).
  // The owner's events in P: answered Questions, task PRs they merged directly, trains merged, alerts answered.
  const inPm = (t) => t != null && t >= pStart && t < pEnd;
  const events = {
    question: (data.questions ?? []).filter((q) => inPm(q.closedAt)).length,
    merge: 0, mergeAutomated: 0,
    train: (data.trains ?? []).filter((t) => inPm(t.mergedAt)).length,
    alert: (data.alerts ?? []).filter((a) => inPm(a.at)).length,
  };
  // A direct merge (not carried by a train) is your time only when it's made by hand: merges that come within
  // MERGE_BATCH_MINUTES of another merge are an automated loop working through a batch, and cost nothing here.
  for (const p of data.allPrs) {
    if (!inPm(p.mergedAt) || p.isTrain || trainsOf(p).some((m) => m.role !== "left" && m.t.mergedAt)) continue;
    // GitHub names the owner as the merger of every merge the process makes (it merges with the owner's token), so a merge is the
    // owner's only when roi.mergesByHand says they merge by hand; without it every direct merge is the process's.
    if (!conf.mergesByHand || data.batchMerge?.(p.mergedAt)) events.mergeAutomated += 1; else events.merge += 1;
  }
  const inWindow = (l) => { const t = Date.parse(l.day); return t >= pStart - DAY / 2 && t < pEnd; };
  const allRows = data.allLedger ? data.allLedger.filter(inWindow) : ledger;
  const direct = directCosts(conf, pStart, pEnd, acc.O, ledger, events, data.github, data.activityFrom, { allRows, accountOf: data.accountOf, shares, mixes, oversightShare: oversightShare(data, (l) => inWindow(l) && Date.parse(l.day) >= Math.max(pStart, data.activityFrom ?? pStart) - DAY / 2, ledger) });
  const directTotal = direct.tok + direct.hum + direct.cmp + direct.lic + direct.gh;
  const ledgerActive = sum(ledger, (l) => l.activeSeconds);
  const metaActive = sum(prs, (p) => metaWork(p.meta).active);
  const activeBasis = ledgerActive > 0 ? "ledger" : metaActive > 0 ? "pr-metadata" : null;
  const perActiveSecond = activeBasis ? directTotal / (ledgerActive || metaActive) : null;
  const ena = { items: [], inP: 0, uncosted: 0 };
  const isEna = (p) => (p.labels ?? []).some((l) => conf.enablementLabels.includes(String(l).toLowerCase()));
  const lifeDays = conf.enablementLifeDays;
  for (const p of data.allPrs ?? data.prs) {
    if (!isEna(p)) continue;
    const s = settle(p, trainsOf(p), [], now, 0);
    if (!s.mergedAt || s.mergedAt >= pEnd || s.mergedAt < pStart - lifeDays * DAY) continue;
    const active = metaWork(p.meta).active;
    if (!(active > 0) || perActiveSecond == null) { ena.uncosted += 1; continue; }
    const cost = active * perActiveSecond;
    if (inP(s.mergedAt)) ena.inP += cost;
    ena.items.push({ name: `#${p.number} ${p.title}`, repo: p.repo, cost, at: s.mergedAt, lifeDays, share: amortize(cost, s.mergedAt, lifeDays, pStart, pEnd), source: "pr" });
  }
  for (const e of conf.enablement ?? []) {
    const at = Date.parse(e.date);
    const life = Number(e.lifeDays) || lifeDays;
    if (!Number.isFinite(at) || at >= pEnd) continue;
    ena.items.push({ name: e.name ?? "Enablement", cost: Number(e.cost) || 0, at, lifeDays: life, share: amortize(Number(e.cost) || 0, at, life, pStart, pEnd), source: "register" });
  }
  // The enablement PRs' own cost in P is capitalized: taken out of the direct lines in proportion.
  const keep = directTotal > 0 ? Math.max(0, 1 - ena.inP / directTotal) : 1;
  const costs = { tok: direct.tok * keep, hum: direct.hum * keep, cmp: direct.cmp * keep, lic: direct.lic * keep, gh: direct.gh * keep, ena: sum(ena.items, (i) => i.share) };
  const kinds = Object.fromEntries(Object.entries(direct.kinds).map(([k, v]) => [k, v * keep])); // the agent spend (lic + tok + account-tied compute) by kind of work
  const total = tcad(costs);
  const U = acc.A != null ? unitCost(total, acc.A) : null;
  // Cash: what was paid out (plans, overages, GitHub, compute), without your time or enablement's spread.
  const cash = (costs.lic || 0) + (costs.tok || 0) + (costs.gh || 0) + (costs.cmp || 0);
  const Ucash = acc.A != null ? unitCost(cash, acc.A) : null;
  const aiPaid = (costs.lic || 0) + (costs.tok || 0); // what the agents' plans and overages cost: the API comparison's other side

  // CI per PR and train, from the measured runs and the period's billed Actions dollars.
  const prKey = (p) => `${p.repo}#${p.number}`;
  const taskKeys = new Set((data.allPrs ?? data.prs).map(prKey)), trainKeys = new Set((data.trains ?? []).map(prKey));
  const ci = ciFigures(data.ci?.runs, direct.ghByProduct?.Actions ?? 0, (k) => trainKeys.has(k), (k) => taskKeys.has(k), pStart, pEnd);
  const perTask = settled.map((s) => ci.perPr.get(prKey(s.pr))).filter(Boolean);
  ci.perTask = { minutes: spread(perTask.map((x) => x.minutes)), cost: perTask.length ? sum(perTask, (x) => x.cost) / perTask.length : null, n: perTask.length };
  ci.covered = data.ci?.from != null && data.ci.from <= pStart + DAY;

  // API-equivalent shadow figure from ledger tokens (never part of TCAD).
  let apiEq = null;
  const unpricedModels = new Set();
  if (conf.apiEquivalent && Object.keys(conf.apiEquivalent).length) {
    for (const l of ledger) for (const m of tokensByModel(l)) {
      const price = priceFor(conf.apiEquivalent, m.model);
      if (price && m.total > 0) apiEq = (apiEq ?? 0) + tokenPrice(m.tokens, price);
      else if (m.total > 0) unpricedModels.add(m.model);
    }
  }

  return { pStart, pEnd, days, prs, settled, ...acc, events, flow: flowTimes(settled, pStart, pEnd), direct, directTotal, costs, kinds, computeWhole: direct.whole.compute * keep, total, U, cash, Ucash, aiPaid, ci, ena, keep, activeBasis, perActiveSecond,
    ledger, ledgerActive, tokens: sum(ledger, (l) => tokTotal(l.tokens)), apiEq, unpricedModels: [...unpricedModels] };
}

/**
 * How one funnel stage reads under the heading "Where PRs fall out": the count that fell out, with the
 * pass rate beside it, so a 100% pass is not read as 100% falling out. No PRs reached it: "no data".
 */
export function stageFallout(s) {
  if (!s || !(s.reached > 0)) return { lost: null, text: "no data" };
  const lost = s.reached - s.passed;
  return { lost, text: `${lost} of ${s.reached} fell out · ${Math.round((s.passed / s.reached) * 100)}% pass` };
}

/**
 * Stage pass rates for the rolled acceptance funnel (§4.6). Train stages use the PR's first train
 * (ignoring trains that left it out for an administrative reason, such as its head changing):
 * with roi.trainChecks set and matching check runs on that train, its checks; otherwise derived from
 * the train itself: build = included in the train rather than left out for a failure; matrix = of
 * those included, the train merged rather than closed (still-open trains don't count yet).
 */
export function funnel(settled, trainsOf, checks) {
  const stage = (label, reached, passed, note) => ({ label, reached, passed, rate: reached > 0 ? passed / reached : null, note });
  const firstTrain = (p) => [...trainsOf(p)].filter((m) => m.role !== "left" || m.failure).sort((a, b) => (a.t.createdAt ?? 0) - (b.t.createdAt ?? 0))[0] ?? null;
  const checkOk = (t, pattern) => {
    if (!pattern) return null;
    const re = new RegExp(pattern, "i");
    const cs = (t?.checks ?? []).filter((c) => re.test(c.name));
    return cs.length ? cs.every((c) => c.ok) : null;
  };
  let r1 = 0, p1 = 0, r2 = 0, p2 = 0, r3 = 0, p3 = 0, r4 = 0, p4 = 0;
  const method = { build: new Set(), matrix: new Set() };
  const pass1 = [];
  for (const s of settled) {
    const pr = s.pr;
    const verdicts = pr.verdicts ?? [];
    const reviewed = verdicts.length > 0 || s.mergedAt != null || s.outcome === "rejected";
    if (!reviewed) continue;
    r1 += 1;
    const firstReady = verdicts.find((x) => x.verdict === "Ready");
    const firstPass = !verdicts.some((v) => v.verdict === "Not Ready" && (!firstReady || v.at <= firstReady.at))
      && !(pr.changesRequested ?? []).length && (Boolean(firstReady) || s.mergedAt != null);
    if (firstPass) { p1 += 1; pass1.push(s); }
  }
  const pass2 = [];
  for (const s of pass1) {
    const m = firstTrain(s.pr);
    if (!m) continue;
    let ok = checkOk(m.t, checks?.build);
    if (ok == null) { ok = m.role !== "left"; method.build.add("derived"); } else method.build.add("checks");
    r2 += 1; if (ok) { p2 += 1; pass2.push({ s, m }); }
  }
  for (const { m } of pass2) {
    let ok = checkOk(m.t, checks?.matrix);
    if (ok == null) {
      if (!m.t.mergedAt && m.t.state !== "CLOSED") continue;
      ok = Boolean(m.t.mergedAt); method.matrix.add("derived");
    } else method.matrix.add("checks");
    r3 += 1; if (ok) p3 += 1;
  }
  // Merges still inside their window pass for now (provisionally, as in acceptance()): nothing has been
  // found against them yet, and the window can still take them back.
  let prov4 = 0;
  for (const s of settled) {
    if (s.outcome === "pending" && s.mergedAt != null) { r4 += 1; p4 += 1; prov4 += 1; continue; }
    if (!["accepted", "corrected", "regressed"].includes(s.outcome)) continue;
    r4 += 1; if (s.outcome !== "regressed") p4 += 1;
  }
  const how = (set, checksText, derivedText) => (set.has("checks") && set.has("derived") ? `${checksText} where they exist, else ${derivedText}` : set.has("checks") ? checksText : derivedText);
  const stages = [
    stage("Reviewer Ready, first pass", r1, p1, "of attempts that reached review"),
    stage("Train build", r2, p2, `of first-pass PRs that rode a train: ${how(method.build, "the first train's build checks", "included in the first train rather than left out for a failure")}`),
    stage("Train matrix", r3, p3, `of those: ${how(method.matrix, "the first train's matrix checks", "that train merged rather than closed")}`),
    { ...stage("Stabilization", r4, p4, "of merges: not reverted, and no Bug or fix attributing cause to it within the window"), provisional: prov4 },
  ];
  return { stages, rolled: rolled(stages.map((s) => s.rate)) };
}

/** §4.7 by harness and model: attempts, R, cost per attempt (TCAD shared by `basis`), U, and pairwise tests. */
export function byAgent(fig, ledgerBySession, basis = "active") {
  // One group per developer model and risk level (the PR's assessments.risk.level; "unrated" without one), so the
  // same models can be compared on work of the same risk.
  const groups = {};
  for (const s of fig.settled) {
    const sessions = ledgerBySession(s.pr);
    const key = agentKey(s.pr.meta, sessions) ?? "unattributed";
    const risk = riskLevel(s.pr.meta);
    const w = metaWork(s.pr.meta);
    let weight = basis === "tokens" ? w.tokens : w.active;
    if (!(weight > 0)) weight = basis === "tokens" ? sum(sessions, (l) => tokTotal(l.tokens)) : sum(sessions, (l) => l.activeSeconds);
    const g = (groups[`${key}|${risk}`] ??= { key, risk, settled: [], weight: 0, ci: 0 });
    g.settled.push(s); g.weight += weight || 0;
    g.ci += fig.ci?.perPr.get(`${s.pr.repo}#${s.pr.number}`)?.cost ?? 0;
  }
  const all = Object.values(groups);
  const totalW = sum(all, (g) => g.weight);
  // Each group pays its own PRs' CI; the rest of TCAD (trains' and main's CI included) is shared by `basis`.
  const charged = sum(all, (g) => g.ci);
  const shared = Math.max(0, fig.total - charged);
  const rowsOf = (gs) => {
    const merged = {};
    for (const g of gs) { const m = (merged[g.key] ??= { key: g.key, settled: [], weight: 0, ci: 0 }); m.settled.push(...g.settled); m.weight += g.weight; m.ci += g.ci; }
    return Object.values(merged).map((g) => {
      const a = acceptance(g.settled);
      const cost = totalW > 0 ? shared * (g.weight / totalW) + g.ci : null;
      return { key: g.key, attempts: a.O, decided: a.decided, R: a.R, A: a.A, weight: g.weight, cost, perAttempt: cost == null ? null : costPerAttempt(cost, a.O), U: cost == null || a.A == null ? null : unitCost(cost, a.A) };
    }).sort((a, b) => b.attempts - a.attempts);
  };
  const pairsOf = (rows) => {
    const comparable = rows.filter((r) => r.perAttempt > 0 && r.R > 0 && r.key !== "unattributed" && r.key !== "no-developer").sort((a, b) => a.perAttempt - b.perAttempt);
    const pairs = [];
    for (let i = 1; i < comparable.length; i++) {
      const lo = comparable[i - 1], hi = comparable[i];
      pairs.push({ from: lo.key, to: hi.key, fromRow: lo, toRow: hi, ...escalation(lo.perAttempt, lo.R, hi.perAttempt, hi.R) });
    }
    return pairs;
  };
  const rows = rowsOf(all);
  const levels = [...new Set(all.map((g) => g.risk))].sort(riskOrder);
  const byRisk = Object.fromEntries(levels.map((l) => { const r = rowsOf(all.filter((g) => g.risk === l)); return [l, { rows: r, pairs: pairsOf(r), prs: sum(r, (x) => x.attempts) }]; }));
  return { rows, pairs: pairsOf(rows), basis, weighted: totalW > 0, roles: byRole(fig.settled), levels, byRisk };
}

/** A PR's risk level from its metadata (R0–R3 as written), or "unrated". */
export const riskLevel = (meta) => { const l = String(meta?.assessments?.risk?.level ?? "").trim().toUpperCase(); return l && l !== "UNKNOWN" ? l : "unrated"; };
const riskOrder = (a, b) => (a === "unrated") - (b === "unrated") || a.localeCompare(b);

/** Who did what: each role (developer, architect, security…) with the harness · models that filled it, over the PRs
 * in the period that name them: PRs involved, active time, lines. No acceptance figure: a PR's outcome judges its
 * developer, so the other roles are shown by use, not graded. */
export function byRole(settled) {
  const roles = new Map();
  for (const s of settled) {
    const prKey = `${s.pr.repo}#${s.pr.number}`;
    for (const a of Array.isArray(s.pr.meta?.agents) ? s.pr.meta.agents : []) {
      const role = String(a.role ?? "unknown").trim() || "unknown", key = `${harnessName(a.harness)} · ${a.model ?? "unknown"}`;
      const r = roles.get(role) ?? { role, models: new Map(), prs: new Set(), active: 0 };
      const m = r.models.get(key) ?? { key, prs: new Set(), active: 0, added: 0 };
      m.prs.add(prKey); m.active += Number(a.activeSeconds) || 0; m.added += Number(a.lines?.added) || 0;
      r.models.set(key, m); r.prs.add(prKey); r.active += Number(a.activeSeconds) || 0; roles.set(role, r);
    }
  }
  return [...roles.values()].map((r) => ({ role: r.role, prs: r.prs.size, active: r.active,
    models: [...r.models.values()].map((m) => ({ key: m.key, prs: m.prs.size, active: m.active, added: m.added })).sort((a, b) => b.prs - a.prs || b.active - a.active) }))
    .sort((a, b) => (a.role === "developer" ? -1 : b.role === "developer" ? 1 : b.prs - a.prs));
}

/** Buckets for time charts: daily up to 31 days, weekly beyond. */
export function buckets(pStart, pEnd) {
  const days = (pEnd - pStart) / DAY;
  const size = days <= 31 ? 1 : 7;
  const out = [];
  for (let t = pStart; t < pEnd; t += size * DAY) out.push({ start: t, end: Math.min(pEnd, t + size * DAY), size });
  return out;
}

/** True when two "owner/name" strings name the same repository (GitHub ignores case). */
export const sameRepo = (a, b) => Boolean(a) && Boolean(b) && String(a).trim().toLowerCase() === String(b).trim().toLowerCase();

/** The session-ledger rows of one repository (a row's `repo` is "owner/name"; a row that names none belongs to no project). */
export const ledgerOfRepo = (lines, repo) => (lines ?? []).filter((l) => sameRepo(l.repo, repo));

/**
 * One repository's slice of buildRoi's input: its PRs, trains, evidence, closed Questions, ledger rows, CI runs
 * and the GitHub billing lines that name it. What names no repository stays whole (see unsplitCosts).
 */
export function scopeToRepo(input, repo) {
  const mine = (x) => sameRepo(x.repo, repo);
  const ledger = input.ledger ?? [];
  const kept = ledgerOfRepo(ledger, repo);
  return { ...input, repo, allLedger: ledger,
    prs: (input.prs ?? []).filter(mine), trains: (input.trains ?? []).filter(mine), questions: (input.questions ?? []).filter(mine),
    evidence: Object.fromEntries(Object.entries(input.evidence ?? {}).filter(([r]) => sameRepo(r, repo))),
    ledger: kept,
    ledgerScope: { counted: kept.length, noRepo: ledger.filter((l) => !l.repo).length, elsewhere: ledger.filter((l) => l.repo && !sameRepo(l.repo, repo)).length },
    ci: input.ci ? { ...input.ci, runs: (input.ci.runs ?? []).filter(mine) } : input.ci,
    github: input.github ? { ...input.github, repos: [String(repo).split("/")[1] ?? String(repo)] } : input.github };
}

/**
 * The cost lines of a period that name no repository, so one project's report carries them whole: plans,
 * overages and compute (account-wide settings), your time where it isn't counted from the project's own events
 * (monthly hours, weekly oversight, alerts answered), the organization-wide GitHub lines (licenses) and the
 * enablement register. [{ key, label, amount }], only those above zero.
 */
export function unsplitCosts(fig) {
  const d = fig.direct ?? {}, out = [];
  const add = (key, label, amount) => { if (amount > 0) out.push({ key, label, amount }); };
  const w = d.whole ?? { plans: d.lic, overages: d.tok, compute: d.cmp }; // what no account owns: carried whole
  add("lic", "Plans not assigned to an account", w.plans); add("tok", "Overages not assigned to an account", w.overages); add("cmp", "Compute not tied to an account", w.compute);
  if (d.humBasis === "monthly") add("hum", "Your time (monthly hours)", d.hum);
  else if (d.human) {
    add("oversight", "Your weekly oversight hours", d.human.rate * d.human.weeklyHours);
    add("alerts", "Your time answering alerts", d.human.rate * (d.human.rows.find((r) => r.kind === "alert")?.hours ?? 0));
  }
  add("ghOrg", "GitHub lines billed to the whole organization", d.ghOrgWide);
  add("enaRegister", "Enablement you entered", sum((fig.ena?.items ?? []).filter((i) => i.source === "register"), (i) => i.share));
  return out;
}

/**
 * The model the ROI view draws. input: { now, periodDays, conf (resolved roi config),
 * prs (task PRs, all fetched), trains (with body: parseTrainBody()), evidence: {repo: [evidenceOf()]}, ledger, inference, earliest,
 * repo }. With `repo` ("owner/name") the model is that one repository's: everything that names a repository is
 * filtered to it (scopeToRepo), and `scope` says what could not be (unsplitCosts, local inference samples).
 */
export function buildRoi(input) {
  if (input.repo) input = scopeToRepo(input, input.repo);
  const { now, periodDays, conf } = input;
  const pEnd = now, pStart = now - periodDays * DAY;
  const trainIndex = new Map();
  const member = (t, pr, m) => { const k = `${t.repo}#${pr}`; if (!trainIndex.has(k)) trainIndex.set(k, []); trainIndex.get(k).push({ t, ...m }); };
  for (const t of input.trains ?? []) {
    // train-metadata (§4) lists what rode the train; until it exists, the train body's tables do.
    const metaPrs = (t.meta?.prs ?? []).map((x) => Number(x.pr)).filter(Boolean);
    const included = metaPrs.length ? metaPrs : t.body?.included ?? [];
    const left = new Set();
    for (const x of t.body?.leftOut ?? []) { if (included.includes(x.pr) || left.has(x.pr)) continue; left.add(x.pr); member(t, x.pr, { role: "left", reason: x.reason, failure: x.failure }); }
    for (const pr of included) member(t, pr, { role: "included" });
  }
  const trainsOf = (p) => trainIndex.get(`${p.repo}#${p.number}`) ?? [];
  const sessionIndex = new Map();
  for (const l of input.ledger ?? []) if (l.repo && l.branch) {
    const k = `${l.repo}@${l.branch}`;
    if (!sessionIndex.has(k)) sessionIndex.set(k, []);
    sessionIndex.get(k).push(l);
  }
  const ledgerBySession = (p) => sessionIndex.get(`${p.repo}@${p.headRefName}`) ?? [];
  const data = { prs: input.prs ?? [], allPrs: input.prs ?? [], trains: input.trains ?? [], evidence: input.evidence ?? {}, ledger: input.ledger ?? [], trainsOf,
    questions: input.questions ?? [], alerts: input.alerts ?? [], github: input.github ?? null,
    ci: input.ci ? { ...input.ci, runs: [...(input.ci.runs ?? [])].sort((a, b) => a.at - b.at) } : null };
  const starts = [...(input.prs ?? []), ...(input.trains ?? [])].map((p) => p.createdAt).filter(Number.isFinite);
  const oversightFrom = Date.parse(conf.oversightFrom ?? "");
  data.activityFrom = Number.isFinite(oversightFrom) ? oversightFrom : starts.length ? Math.min(...starts) : null;
  data.trackedRepos = input.trackedRepos ?? null; data.allLedger = input.allLedger ?? null; data.accountOf = input.accountOf ?? null;
  data.batchMerge = batchMerges([...(input.prs ?? []), ...(input.trains ?? [])].map((p) => p.mergedAt));
  // Each PR is settled once and reused by the period, the previous period and every trend bucket.
  const evFor = Object.fromEntries(Object.entries(input.evidence ?? {}).map(([repo, list]) => [repo, indexEvidence(list)]));
  const settledCache = new Map();
  data.settleOf = (p) => {
    const k = `${p.repo}#${p.number}`;
    if (!settledCache.has(k)) settledCache.set(k, { pr: p, ...settle(p, trainsOf(p), evFor[p.repo]?.(p) ?? [], now, conf.stabilizationDays) });
    return settledCache.get(k);
  };

  const cur = periodFigures(data, conf, pStart, pEnd, now);
  const shares = Object.fromEntries((cur.direct.accounts ?? []).map((r) => [r.account, r.share])); // the period's shares, for each trend bucket
  // The trend: the same figures per bucket (day or week), for the charts.
  const mixes = cur.direct.kindMix; // the period's mix of kinds per account, for a bucket with no work of its own
  const trend = buckets(pStart, pEnd).map((b) => {
    const f = periodFigures(data, conf, b.start, b.end, now, shares, mixes);
    return { start: b.start, size: b.size, U: f.U, R: f.R, A: f.A, O: f.O, costs: f.costs, kinds: f.kinds, computeWhole: f.computeWhole, total: f.total, cash: f.cash, aiPaid: f.aiPaid, apiEq: f.apiEq, ci: { task: f.ci.byKind.task.minutes, train: f.ci.byKind.train.minutes, other: f.ci.byKind.other.minutes, covered: f.ci.covered }, lead: f.flow.lead.median };
  });
  const prev = periodFigures(data, conf, pStart - periodDays * DAY, pStart, now);
  const U0 = conf.baselineUnitCost > 0 && conf.baselineNote ? Number(conf.baselineUnitCost) : null;
  const N = U0 != null && cur.A != null && cur.U != null ? netContribution(cur.A, U0, cur.U) : null;
  const Nprev = U0 != null && prev.A != null && prev.U != null ? netContribution(prev.A, U0, prev.U) : null;
  const dN = U0 != null ? deltaN(prev.A, prev.U, cur.A, cur.U, U0) : null;

  // Task types.
  const types = Object.fromEntries(TASK_TYPES.map((k) => [k, []]));
  for (const s of cur.settled) types[taskType(s.pr, conf.enablementLabels)].push(s);
  const byType = TASK_TYPES.map((k) => ({ type: k, ...acceptance(types[k]) })).filter((x) => x.O > 0);

  // Tokens by harness · model over time; active hours and tokens by agent.
  const bks = buckets(pStart, pEnd);
  const tokSeries = {};
  const agentHours = {};
  for (const l of cur.ledger) {
    const t = Date.parse(l.day);
    const bi = Math.min(bks.length - 1, Math.max(0, Math.floor((t - pStart) / (bks[0].size * DAY))));
    for (const m of tokensByModel(l)) {
      const key = `${l.harness ?? "unknown"} · ${m.model}`;
      (tokSeries[key] ??= { key, total: 0, values: bks.map(() => 0) });
      tokSeries[key].total += m.total; tokSeries[key].values[bi] += m.total;
    }
    const a = agentOf(l);
    (agentHours[a] ??= { agent: a, hours: 0, tokens: 0 });
    agentHours[a].hours += (Number(l.activeSeconds) || 0) / 3600;
    agentHours[a].tokens += tokTotal(l.tokens);
  }

  // Local models (CONTRACT §7) and the local vs paid token share.
  const pDays = daysBetween(pStart, pEnd);
  const inference = (input.inference ?? []).filter((l) => String(l.at ?? "").slice(0, 10) >= pDays[0]);
  const local = localSavings(inference, conf, pDays);
  const paidByDay = Object.fromEntries(pDays.map((d) => [d, 0]));
  for (const l of cur.ledger) if (paidByDay[l.day] != null) paidByDay[l.day] += tokTotal(l.tokens);
  const share = local.series.map((d) => ({ day: d.day, local: d.prompt + d.output, paid: paidByDay[d.day] ?? 0 }));
  const localModels = local.models.map((m) => m.model);
  const localDaily = local.series.map((d) => ({ day: d.day, models: d.models }));

  // Warnings (§4.9).
  const warnings = [];
  const span = input.earliest ? (now - input.earliest) / DAY : 0;
  if (!input.earliest) warnings.push({ kind: "month", text: "No session ledger or inference samples on any machine yet (~/.process/state), so token volume, active time and cost sharing by agent are empty. Unit cost needs at least one month of data once they start." });
  else if (span < 30) warnings.push({ kind: "month", text: `Unit cost needs at least one month of data; Director has ${Math.max(0, Math.floor(span))} day${Math.floor(span) === 1 ? "" : "s"} so far. Treat U as provisional.` });
  else if (span < periodDays) warnings.push({ kind: "span", text: `The data starts ${Math.floor(span)} days ago, so this ${periodDays}-day period is only partly covered.` });
  if (periodDays < 90) warnings.push({ kind: "maturation", text: `Comparing ${periodDays} days with the ${periodDays} before them is not a maturation claim: that needs at least two quarters (pick 90 or 180 days).` });
  const recentEna = cur.ena.items.filter((i) => now - i.at < 56 * DAY);
  if (recentEna.length) warnings.push({ kind: "jcurve", text: `Enablement landed in the last 8 weeks (${recentEna.length} item${recentEna.length === 1 ? "" : "s"}). Expect U to rise for 4–8 weeks before acceptance improves (the J-curve); one period alone will look like a loss.` });
  if (cur.counts.pending > 0) warnings.push({ kind: "pending", text: `${cur.counts.pending} merged PR${cur.counts.pending === 1 ? " is" : "s are"} under ${conf.stabilizationDays} days old: counted as accepted provisionally until a revert or bug says otherwise.` });

  // One project's report: what it was filtered to, and what it carries whole because it names no repository.
  const scope = input.repo ? { repo: input.repo, unsplit: unsplitCosts(cur), accounts: cur.direct.accounts, unattributed: cur.direct.unattributed, ledger: input.ledgerScope, inferenceShared: inference.length > 0 } : null;

  return { trend, repo: input.repo ?? null, scope,
    now, periodDays, pStart, pEnd, conf, cur, prev, U0, N, Nprev, dN,
    funnel: funnel(cur.settled, trainsOf, conf.trainChecks),
    agents: byAgent(cur, ledgerBySession, conf.costAttribution),
    githubOwners: input.github?.owners ?? [],
    trainNumbers: new Set((input.trains ?? []).map((t) => `${t.repo}#${t.number}`)),
    byType, buckets: bks, tokSeries: Object.values(tokSeries).sort((a, b) => b.total - a.total),
    agentHours: Object.values(agentHours).sort((a, b) => b.hours - a.hours || a.agent.localeCompare(b.agent)),
    local, share, localModels, localDaily, warnings,
    sources: { prs: (input.prs ?? []).length, trains: (input.trains ?? []).length, ledger: (input.ledger ?? []).length, inference: (input.inference ?? []).length },
  };
}
