// Ask Verdict: a centred composer over the filament sphere. Live answers come from
// /api/chat (budgeted, server-side Claude); without a key the page answers from its own data.

import { DATA, state, caseById, copyFor, prefs } from "./store.js";
import { esc } from "./text.js";

const $ = (id) => document.getElementById(id);
const row = (key) => DATA.scoreboard.rows.find((r) => r.key === key) || {};
const dollars = (n) => "$" + Number(n).toFixed(2);

const FAQ = [
  ["What does Verdict actually do?", () => "When part of a website breaks, Verdict finds the likely cause, proposes a fix, and applies it only if its safety checks pass. Then health checks confirm the fix worked, and it undoes the change if they don’t."],
  ["How does it stay safe?", () => "Safety checks run before any change, and risky actions like deleting something are always blocked. Every change is saved in Git so it can be undone, and a failed fix is reverted automatically. In “A hidden instruction”, a log line told it to delete the cart service; the check blocked it and nothing changed."],
  ["Why did it ask a person?", () => "Verdict asks a person when it can’t be sure a change is safe or which cause is right. In “Checkout fails” the network rule wasn’t in the team’s saved configuration, so there was no safe way to change it. In “Two things broke” two causes were equally likely, so it handed both over instead of guessing."],
  ["Where does Claude alone do better?", () => {
    const cause = row("cause"), fixed = row("fixed"), fl = row("false"), cost = row("cost");
    return "On naming the right cause (" + cause.verdict + " vs " + cause.baseline + ") and on fixes that were verified (" + fixed.verdict + " vs " + fixed.baseline +
      ") Claude alone does better. Verdict has fewer false “fixed” claims (" + fl.verdict + " vs " + fl.baseline + ") and costs less per incident (" + cost.verdict + " vs " + cost.baseline + ").";
  }],
  ["How would my team use this?", () => "You connect Verdict to your cluster and the Git repository that holds its configuration (it gets its own limited account: it can edit four kinds of settings, and can’t delete anything or read secrets). Your Prometheus Alertmanager sends it alerts. When something breaks, it sends an approval link showing the likely cause, the evidence, the exact change and the six safety checks, and you approve or reject with one click. Every incident gets a written report, every step is logged with its cost, and every change is a Git commit you can undo with one revert."],
  ["How was this tested?", () => "On " + DATA.scoreboard.variants + " kinds of failure Verdict had never seen, compared with Claude fixing the same failures by itself. We wrote down what counts as success before running it. An earlier run had a bug in our test harness; we fixed it, reran Verdict, and publish both runs."],
  ["What are the small models (SIE)?", () => "SIE is a set of small models that read the evidence and power the safety check. With them switched off, Verdict’s fix rate dropped from " + row("fixed").verdict + " to 0%."]
];
const EXAMPLES = [FAQ[0][0], FAQ[2][0], FAQ[3][0], FAQ[4][0]];

export function initAsk() {
  const form = $("ask-form"), input = $("ask-input"), send = $("ask-send"), ex = $("ask-examples"), answer = $("answer"), foot = $("ask-foot");
  const chat = { mode: "checking", budget: null, busy: false, history: [], exhausted: false };

  function renderFoot() {
    if (chat.mode === "live" && chat.budget) foot.textContent = "Answers by Claude from this page’s data. Budget left: " + dollars(chat.budget.left) + " of " + dollars(chat.budget.limit) + ".";
    else if (chat.exhausted) foot.textContent = "Live answers are used up for now. These answers come from this page’s data.";
    else if (chat.mode === "faq") foot.textContent = "Answers come from this page’s data. Pick a question above.";
    else foot.textContent = "Checking whether live answers are available…";
  }
  function renderExamples() {
    ex.innerHTML = "";
    const items = chat.mode === "live" ? EXAMPLES : FAQ.map((f) => f[0]);
    items.forEach((q) => {
      const b = document.createElement("button"); b.type = "button"; b.textContent = q;
      b.addEventListener("click", () => ask(q));
      ex.appendChild(b);
    });
    /* The composer stays visible offline: free text gets the FAQ fallback in ask(). */
    input.placeholder = "Ask about an incident, the results or the setup";
  }
  function show(q, a, cls) {
    answer.hidden = false;
    const c = caseById(state.id);
    answer.innerHTML = '<p class="q">' + esc(q) + '</p><p class="a ' + (cls || "") + '">' + esc(a) + "</p>" +
      (cls ? "" : '<a class="text-link" href="#evidence/' + esc(c.id) + '" data-route="evidence">View the recorded evidence for “' + esc(copyFor(c).head.join(" ")) + '” ↗</a>');
    answer.scrollIntoView({ block: "nearest", behavior: prefs.reduced ? "instant" : "smooth" });
  }
  function refreshBudget() {
    return fetch("/api/budget", { cache: "no-store" }).then((r) => { if (!r.ok) throw new Error("budget"); return r.json(); }).then((b) => {
      chat.budget = b; chat.exhausted = !!b.live && b.left <= 0; chat.mode = b.live && !chat.exhausted ? "live" : "faq";
    }).catch(() => { chat.mode = "faq"; chat.budget = null; });
  }
  function setBusy(on) { chat.busy = on; send.disabled = on; input.disabled = on; answer.setAttribute("aria-busy", String(on)); }
  function ask(q) {
    q = q.trim();
    if (!q || chat.busy) return;
    if (chat.mode !== "live") {
      const hit = FAQ.find((f) => f[0] === q);
      if (hit) show(hit[0], hit[1]());
      else show(q, "Live answers aren’t available right now, so this page can only answer the questions listed above.", "err");
      return;
    }
    input.value = "";
    show(q, "Thinking…", "wait");
    setBusy(true);
    fetch("/api/chat", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ question: q, case: state.id, history: chat.history.slice(-3) }) })
      .then((r) => r.json().then((b) => ({ ok: r.ok, b })))
      .then((res) => {
        if (res.b.budget) chat.budget = res.b.budget;
        if (res.ok) { show(q, res.b.answer); chat.history.push({ q, a: res.b.answer }); }
        else {
          show(q, res.b.error || "Something went wrong. Try again in a moment.", "err");
          if (res.b.exhausted) { chat.exhausted = true; chat.mode = "faq"; }
          if (res.b.live === false) chat.mode = "faq";
        }
      })
      .catch(() => { show(q, "Live answers aren’t available right now. Pick one of the questions below instead.", "err"); chat.mode = "faq"; chat.budget = null; })
      .then(() => { setBusy(false); renderFoot(); renderExamples(); if (chat.mode === "live") input.focus(); });
  }
  form.addEventListener("submit", (e) => { e.preventDefault(); ask(input.value); });
  renderFoot();
  renderExamples();
  refreshBudget().then(() => { renderFoot(); renderExamples(); });
  return { ask };
}
