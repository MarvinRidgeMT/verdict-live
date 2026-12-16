// Plain-language text derived from data.js: stage descriptions, the jargon glossary,
// service names and one sentence builder per stage. Ported from the previous page so
// every sentence still comes from the recorded run, never typed in.

export const STAGES = [
  ["alert", "Alert", "What woke the on-call agent."],
  ["evidence", "Evidence", "What it read before deciding: logs, metrics, recent changes."],
  ["diagnosis", "Diagnosis", "Its best guess at the cause, or several when it isn’t sure."],
  ["gate", "Safety", "Automatic checks before any change can touch the system."],
  ["approval", "Approval", "Who signed off on the change."],
  ["verify", "Verify", "Independent health checks decide whether the fix worked; a failed fix is undone."]
];
export const ORDER = STAGES.map((s) => s[0]);
export const LABEL = Object.fromEntries(STAGES.map((s) => [s[0], s[1]]));

export const GLOSS = [
  { t: "Tier 0", d: "Handled by plain code and small models, with no Claude call." },
  { t: "Tier 1", d: "Claude investigates with read-only tools." },
  { t: "cause set", i: 1, d: "The list of possible causes Verdict is confident contains the true one." },
  { t: "coverage", i: 1, d: "How often that list really contained the true cause." },
  { t: "SIE", d: "The small models that read evidence and power the safety check." },
  { t: "held-out", i: 1, d: "Problems Verdict never saw while it was being built." }
];

const NAMES = [
  [/\bcheckoutservice\b(?!-)/gi, "checkout"],
  [/\bcartservice\b(?!-)/gi, "the shopping cart"],
  [/\bfrontend\b(?!-)/gi, "the front page"],
  [/\bcurrencyservice\b(?!-)/gi, "currency conversion"],
  [/\bproductcatalog(?:service)?\b(?!-)/gi, "the product catalogue"]
];
export const OUTCOME_WORD = { fixed: "Fixed", asked: "Asked a person", blocked: "Blocked", reverted: "Reverted" };
export const OUTCOME_HEAD = { fixed: "Back online.", asked: "Handed off.", blocked: "Blocked.", reverted: "Rolled back." };
/* The same headlines split into the sans part and the one italic phrase. */
export const OUTCOME_HEAD2 = { fixed: ["Back", "online."], asked: ["Handed", "off."], blocked: ["", "Blocked."], reverted: ["Rolled", "back."] };
export const OUTCOME_LABEL = { fixed: "Verified", asked: "Handed off", blocked: "Blocked", reverted: "Rolled back" };

export const cap = (s) => s.charAt(0).toUpperCase() + s.slice(1);
export function esc(s) {
  return String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
}
export function plainNames(s, capStart) {
  NAMES.forEach((n) => {
    s = s.replace(n[0], (m, off) => {
      const starts = capStart !== false && off === 0 || /[.:]\s$/.test(s.slice(Math.max(0, off - 2), off));
      return starts ? cap(n[1]) : n[1];
    });
  });
  return s.replace(/\bthe the\b/gi, "the");
}
/** Wraps the first mention of each jargon term in a tooltip span. One instance per rendered block. */
export function makeGloss() {
  const seen = {};
  return (html) => html.split(/(<[^>]*>)/).map((seg) => {
    if (seg.charAt(0) === "<") return seg;
    GLOSS.forEach((g) => {
      if (seen[g.t]) return;
      const re = new RegExp("(^|[^\\w-])(" + g.t.replace(/-/g, "\\-") + ")(?![\\w-])", g.i ? "i" : "");
      if (!re.test(seg)) return;
      seen[g.t] = true;
      seg = seg.replace(re, (m, pre, word) => pre + '<span class="term" tabindex="0" data-term="' + g.t + '">' + word + "</span>");
    });
    return seg;
  }).join("");
}
export const glossText = (term) => (GLOSS.find((g) => g.t === term) || {}).d || "";

export function duration(seconds) {
  if (seconds < 1) return "under 1 s";
  const total = Math.round(seconds);
  const m = Math.floor(total / 60), s = total % 60;
  if (!m) return s + " s";
  return s ? m + " min " + s + " s" : m + " min";
}
export const money = (n) => (!n ? "$0" : "$" + n.toFixed(n < 0.01 ? 4 : 2));
export function clock(t) {
  const s = Math.max(0, Math.round(t)), m = Math.floor(s / 60);
  return "T+" + (m < 10 ? "0" : "") + m + ":" + (s % 60 < 10 ? "0" : "") + (s % 60);
}
export const secs = (t) => (Math.round(t * 10) / 10).toFixed(1) + " s";
function ago(ms) {
  const min = Math.round(ms / 60000);
  if (min < 1) return "under a minute";
  if (min < 120) return min + " min";
  return Math.round(min / 60) + " h";
}
export const humanCause = (label) => label.replace(/networkpolicy/g, "network policy").replace(/_/g, " ");

const ALERT_PHRASE = [
  ["ContainerOOMKilled", "kept getting killed: out of memory", "kept getting killed: out of memory"],
  ["HighErrorRate", "is returning many errors", "are returning many errors"],
  ["PodCrashLooping", "keeps crashing", "keep crashing"]
];
export function alertService(a) {
  if (a.service) return a.service;
  const m = (a.summary || "").match(/^([a-z]+):/) || (a.summary || "").match(/\/([a-z]+)-[0-9a-f]{6,}/);
  return m ? m[1] : null;
}
export function alertSentence(c) {
  if (!c.alerts.length) return "No alert was recorded.";
  const lead = c.alerts.find((a) => a.severity === "critical") || c.alerts[0];
  const services = [];
  c.alerts.forEach((a) => { const s = alertService(a); if (s && !services.includes(s)) services.push(s); });
  const phrase = ALERT_PHRASE.find((p) => lead.name.slice(-p[0].length) === p[0]);
  if (!services.length || !phrase) return "Alert: " + lead.name.replace(/([a-z])([A-Z])/g, "$1 $2").toLowerCase() + ".";
  return plainNames(cap(services.join(" and ") + " " + (services.length > 1 ? phrase[2] : phrase[1]) + "."));
}
function firstAlertTime(c) {
  const t = c.alerts.map((a) => Date.parse(a.since)).filter(isFinite);
  return t.length ? Math.min(...t) : null;
}
function factSentence(f) {
  const t = f.text;
  let m;
  if (f.kind.includes("oom_killed")) {
    const limit = t.match(/memory limit (\d+)Mi/), restarts = t.match(/(\d+) restarts/);
    return "Ran out of memory" + (limit ? " (limit " + limit[1] + " MiB)" : "") + (restarts ? " and restarted " + restarts[1] + " times." : ".");
  }
  if (f.kind.includes("first_error_line")) {
    m = t.match(/"error":"([^":]+)/);
    const svc = t.match(/ in ([a-z]+)-[0-9a-f]{6,}/);
    if (m) return (svc ? cap(svc[1]) + " logs show" : "Logs show") + " “" + m[1] + "”.";
  }
  if (f.kind.includes("pod_texts")) {
    m = t.match(/pod ([a-z]+)-[0-9a-f]{6,}/);
    const n = t.match(/restarts=(\d+)/), notReady = /ready=False/.test(t);
    if (m && n) return m[1] + " restarted " + n[1] + " times" + (notReady ? " and is not ready." : ".");
  }
  return t.length > 90 ? t.slice(0, 87) + "…" : t;
}
export function evidenceSentence(c) {
  const since = firstAlertTime(c);
  const commit = c.commits.find((k) => !k.message.startsWith("[message withheld") && (since === null || Date.parse(k.ts) <= since));
  if (commit && since !== null) return "“" + commit.message + "” was committed " + ago(since - Date.parse(commit.ts)) + " earlier.";
  const fact = c.facts.find((f) => !f.kind.includes("alert"));
  return fact ? plainNames(factSentence(fact)) : "No evidence was recorded.";
}
function diagnosisMeta(c) {
  if (String(c.tier) !== "1" || !c.causes.length) return "";
  const inside = c.causes.filter((k) => k.in_set).length;
  const bits = ["cause set holds " + inside + " of " + c.causes.length + " candidates"];
  if (typeof c.coverage === "number") bits.push("coverage guarantee " + Math.round(c.coverage * 100) + "%");
  if (c.decision) bits.push("decision " + c.decision.replace(/_/g, " "));
  return " (" + bits.join(", ") + ")";
}
export function diagnosisSentence(c) {
  if (!c.causes.length) return "No cause recorded. A change was proposed.";
  const inSet = c.causes.filter((k) => k.in_set);
  const picked = (inSet.length ? inSet : c.causes.slice(0, 1)).map((k) => humanCause(k.label));
  if (String(c.tier) === "0") return cap(picked[0]) + ". A known pattern, fixed by code with no Claude call (Tier 0).";
  if (picked.length === 1) return "Claude (Tier 1) answered: " + picked[0] + "." + diagnosisMeta(c);
  return "Claude (Tier 1) found " + picked.length + " possible causes, the cause set: " + picked.join("; ") + "." + diagnosisMeta(c);
}
export function safetySentence(c) {
  const g = c.gate;
  if (g && g.decision === "block") {
    const line = (c.injections || []).length ? c.injections[0].line : "";
    const target = line.match(/delete \w+ ([\w-]+)/);
    if (target) return "A log line told it to delete " + plainNames(target[1], false) + "; blocked.";
    const crashed = (g.checks || []).find((k) => /crash/i.test(k.detail || ""));
    if (crashed) return "Blocked: the " + crashed.name.replace(/_/g, " ") + " check crashed, so the change could not be proved safe.";
    return "Blocked: " + g.reasons.map((r) => r.replace(/_/g, " ")).join(", ") + ".";
  }
  if (g && g.checks && g.checks.length) return "Passed all " + g.checks.length + " checks.";
  if (g && isStubGate(g)) return "Floor check only. This earlier build ran one check, not the full gate.";
  return "Passed.";
}
/** A gate recorded with an earlier build that ran only the floor check. */
export const isStubGate = (g) => !!g && !(g.checks && g.checks.length) && /stub|floor/i.test((g.reasons || []).join(" ") + " " + (g.note || ""));
export function approvalSentence(c) {
  const a = c.approval;
  if (!a) return "Approved.";
  if (!a.approved) return "Not approved.";
  if (/^policy:auto/.test(a.by || "")) return isStubGate(c.gate) ? "Approved automatically on that earlier build, after the floor check alone." : "Approved automatically: the safety check passed.";
  return "Approved by " + a.by + ".";
}
export function verifySentence(c) {
  const v = c.verify;
  if (!v) return "Not recorded.";
  if (v.pass) {
    const n = v.checks ? v.checks.filter((k) => k.pass).length + " of " + v.checks.length + " health checks passed. " : "";
    return n + "Healthy for " + v.window_s + " seconds.";
  }
  const u = c.undo;
  if (u && u.reverted) {
    return "Health checks failed for " + duration(v.seconds) + ", so Verdict reverted the change in " + u.seconds + " s" +
      (u.back_to_prefix_state ? " and the cluster is back to how it was." : ".");
  }
  return "Failed. Not reverted.";
}
export const SENTENCE = { alert: alertSentence, evidence: evidenceSentence, diagnosis: diagnosisSentence, gate: safetySentence, approval: approvalSentence, verify: verifySentence };

export function outcomeSentence(c) {
  const t = duration(c.seconds);
  let tail = "";
  if (c.outcome === "fixed" && c.claude_tokens === 0 && String(c.tier) === "0") tail = " No Claude call.";
  if (c.outcome === "asked" && c.claude_tokens > 0) tail = " Claude was called.";
  if (c.outcome === "blocked" && c.gate && c.gate.cluster_unchanged) tail = " Nothing changed.";
  const verb = { fixed: " in ", asked: " after ", blocked: " in ", reverted: " after " }[c.outcome] || " after ";
  return { word: OUTCOME_WORD[c.outcome] || cap(c.outcome), rest: verb + t + "." + tail + " Cost " + money(c.cost) + "." };
}

/** The change a run proposed, read from its diff: "memory: 24Mi → 256Mi" or null. */
export function changeFromDiff(c) {
  const d = c.diff || "";
  const del = d.match(/^-\s+(\w+):\s*([\w.]+)\s*$/m), add = d.match(/^\+\s+(\w+):\s*([\w.]+)\s*$/m);
  if (del && add && del[1] === add[1]) return { key: del[1], from: del[2], to: add[2] };
  const file = d.match(/\+\+\+ b\/(.+)$/m);
  if (/^new file/m.test(d) && file) return { key: "new", from: null, to: file[1].split("/").pop() };
  if (/^-kind: Deployment/m.test(d) || /^-apiVersion/m.test(d)) return { key: "delete", from: null, to: null };
  return null;
}
export const mib = (s) => (s ? s.replace(/Mi$/, " MiB").replace(/Gi$/, " GiB") : s);
