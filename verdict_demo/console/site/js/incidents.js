// Seven keyboard-selectable rows. The chosen scenario changes the object and the caption.

import { CASES, IDS, caseById, indexOf, pad2, copyFor, isLive, emit, state } from "./store.js";
import { esc, cap, plainNames, duration, money, OUTCOME_HEAD, OUTCOME_LABEL, makeGloss } from "./text.js";

const $ = (id) => document.getElementById(id);

export function initIncidents(scene) {
  const WORDS = ["no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"];
  const word = (n) => (WORDS[n] || String(n));
  const live = CASES.filter(isLive).length, practice = CASES.length - live;
  $("inc-count").textContent = cap(word(CASES.length)) + " recorded incidents";
  $("inc-note").innerHTML = makeGloss()((practice ? cap(word(practice)) + (practice === 1 ? " is a recording" : " are recordings") + " from earlier development builds on practice problems, with the SIE small models (evidence and safety) switched off. " : "") +
    (live ? cap(word(live)) + (live === 1 ? " is marked" : " are marked") + " recorded live: run end to end with <code>make demo</code>, with SIE on." : ""));
  const list = $("inc-list"), detail = $("inc-detail");
  let selected = state.id;
  list.innerHTML = CASES.map((c, i) => {
    const cp = copyFor(c);
    return '<li role="presentation"><button type="button" role="option" id="inc-' + esc(c.id) + '" data-id="' + esc(c.id) + '" aria-selected="false" tabindex="-1">' +
      '<span class="num">' + pad2(i + 1) + '</span><span class="name">' + esc(cp.head[0]) + " <em>" + esc(cp.head[1]) + '</em></span><span class="kind">' + esc(cp.kind) + '</span>' +
      '<svg class="arrow" viewBox="0 0 16 16" aria-hidden="true" width="16" height="16"><path d="M3 8h10M9 4l4 4-4 4" fill="none" stroke="currentColor" stroke-width="1.4"/></svg></button></li>';
  }).join("");
  function renderDetail(c) {
    const cp = copyFor(c);
    const facts = [
      "<span>Outcome <b class=\"" + (c.outcome === "fixed" ? "mint" : "") + "\">" + esc(OUTCOME_LABEL[c.outcome] || c.outcome) + "</b></span>",
      "<span>Time <b>" + esc(duration(c.seconds)) + "</b></span>",
      "<span>Cost <b>" + esc(money(c.cost)) + "</b></span>",
      "<span>" + (c.claude_tokens > 0 ? "Claude <b>called</b>" : "Claude <b>not called</b>") + "</span>"
    ].join("");
    detail.innerHTML = '<p class="label">' + pad2(indexOf(c.id) + 1) + " / " + pad2(CASES.length) + '<span class="sep">·</span>' + esc(cp.kind) + "</p>" +
      '<h3 class="h2">' + esc(cp.head[0]) + " <em>" + esc(cp.head[1]) + "</em></h3>" +
      '<p class="lede">' + esc(plainNames(c.broke)) + " " + esc(plainNames(c.did)) + "</p>" +
      '<div class="facts">' + facts + "</div>" +
      (c.note ? '<p class="small">' + esc(c.note) + "</p>" : "") +
      '<div class="actions"><button class="btn primary" type="button" id="inc-play">Play incident</button><a class="btn ghost" href="#evidence/' + esc(c.id) + '" data-route="evidence">Evidence</a></div>';
    $("inc-play").addEventListener("click", () => emit("navigate", { to: "incident", id: c.id, play: true }));
  }
  function select(id, focus) {
    const c = caseById(id);
    selected = c.id;
    list.querySelectorAll("button").forEach((b) => {
      const on = b.dataset.id === c.id;
      b.setAttribute("aria-selected", String(on));
      b.tabIndex = on ? 0 : -1;
      if (on && focus) b.focus();
    });
    list.setAttribute("aria-activedescendant", "inc-" + c.id);
    renderDetail(c);
    if (scene) scene.setStage({ twin: c.id === "two" });  /* outcome colours belong to the replay */
    emit("preview", { id: c.id });
  }
  list.addEventListener("click", (e) => { const b = e.target.closest("button[data-id]"); if (b) select(b.dataset.id, false); });
  list.addEventListener("keydown", (e) => {
    const i = indexOf(selected);
    let next = null;
    if (e.key === "ArrowDown" || e.key === "ArrowRight") next = IDS[(i + 1) % IDS.length];
    if (e.key === "ArrowUp" || e.key === "ArrowLeft") next = IDS[(i - 1 + IDS.length) % IDS.length];
    if (e.key === "Home") next = IDS[0];
    if (e.key === "End") next = IDS[IDS.length - 1];
    if (e.key === "Enter") { e.preventDefault(); emit("navigate", { to: "incident", id: selected, play: true }); return; }
    if (!next) return;
    e.preventDefault();
    select(next, true);
  });
  select(state.id, false);
  return { select, selected: () => selected };
}
