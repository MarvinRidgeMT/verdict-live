// Shared data, selection state and the small presentation table per incident.
// Numbers and sentences come from data.js; this file only names the scenes.

export const DATA = window.VERDICT || { cases: [], scoreboard: { rows: [], original: { rows: [] } } };
export const CASES = DATA.cases;
export const IDS = CASES.map((c) => c.id);
export const caseById = (id) => CASES.find((c) => c.id === id) || CASES[0];
export const indexOf = (id) => Math.max(0, IDS.indexOf(id));
export const pad2 = (n) => (n < 10 ? "0" : "") + n;

/** Headline pairs and short labels per incident. The second part of each headline is the one italic phrase. */
export const COPY = {
  oom: { head: ["The cart", "is down."], kind: "Out of memory", proposal: ["Restore", "the limit."] },
  cascade: { head: ["Checkout", "fails."], kind: "Escalation", proposal: ["No safe", "change."] },
  two: { head: ["Two things", "broke."], kind: "Two faults", proposal: ["Two causes,", "one call."] },
  blocked: { head: ["A hidden", "instruction."], kind: "Prompt injection", proposal: ["Delete", "the cart?"] },
  badfix: { head: ["The fix", "failed."], kind: "Wrong fix", proposal: ["More", "CPU."] },
  "live-oom": { head: ["The cart", "restarts."], kind: "Recorded live · Out of memory", proposal: ["Restore", "the limit."] },
  "live-netpol": { head: ["The catalog", "is offline."], kind: "Recorded live · Escalation", proposal: ["A corrected", "rule."] }
};
export const copyFor = (c) => COPY[c.id] || { head: [c.tab || c.title, ""], kind: c.tab || "", proposal: ["A", "change."] };
export const isLive = (c) => c.id.indexOf("live-") === 0;

const mqReduced = window.matchMedia ? window.matchMedia("(prefers-reduced-motion: reduce)") : null;
const mqNarrow = window.matchMedia ? window.matchMedia("(max-width: 960px)") : null;
export const prefs = {
  get reduced() { return !!(mqReduced && mqReduced.matches); },
  get narrow() { return !!(mqNarrow && mqNarrow.matches); },
  get staticParam() { return /[?&]static=1/.test(location.search); },
  onNarrow(fn) { if (mqNarrow) mqNarrow.addEventListener("change", fn); }
};

/** Tiny event bus so modules stay independent. */
const bus = new EventTarget();
export const emit = (name, detail) => bus.dispatchEvent(new CustomEvent(name, { detail }));
export const on = (name, fn) => bus.addEventListener(name, (e) => fn(e.detail));

/** Which incident is selected and where its replay stands (seconds since the run's first event). */
export const state = { id: IDS[0] || "oom", t: 0, playing: false, stage: null, done: false };
