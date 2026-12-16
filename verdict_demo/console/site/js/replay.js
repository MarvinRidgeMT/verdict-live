// The incident stage. Everything shown is derived from one selected incident and one
// position in its recorded log. Seeking backward removes downstream evidence; changing
// incidents cancels the timer; a successful ending is never replayed for an unresolved run.

import { CASES, IDS, caseById, indexOf, pad2, copyFor, isLive, state, emit, prefs } from "./store.js";
import { ORDER, LABEL, SENTENCE, esc, clock, duration, money, plainNames, alertSentence, diagnosisSentence, safetySentence, approvalSentence, verifySentence, changeFromDiff, mib, OUTCOME_HEAD, OUTCOME_HEAD2, OUTCOME_LABEL, humanCause, cap, makeGloss } from "./text.js";

const $ = (id) => document.getElementById(id);

/* ---------- timeline ---------- */
function stageOf(l) {
  if (/^sie\.guard/.test(l.who) || /^gate/.test(l.who)) return "gate";
  if (l.stage === "outcome" || l.stage === "harness") return null;
  return ORDER.includes(l.stage) ? l.stage : null;
}
export function buildEvents(c) {
  const log = c.log.filter((l) => !/^report\./.test(l.who) && !(l.stage === "harness" && /restores/i.test(l.summary)));
  const ev = [];
  const inject = log.find((l) => l.stage === "harness");
  const rest = log.filter((l) => l.stage !== "harness");
  if (inject) ev.push({ t: inject.t, l: inject, stage: null, harness: true });
  if (c.alerts.length && c.stages.alert !== "elsewhere") ev.push({ t: rest.length ? rest[0].t : 0, stage: "alert", alert: true });
  rest.forEach((l) => ev.push({ t: l.t, l, stage: stageOf(l) }));
  ev.push({ t: ev.length ? ev[ev.length - 1].t : 0, end: true });
  const t0 = ev.length ? ev[0].t : 0;
  ev.forEach((e) => { e.rel = e.t - t0; });
  return ev;
}
/* The live cases carry their own note ("Live run with make demo on …, Dec 4, SIE models on. Run files: …"); show it without the file path. */
export const liveNote = (c) => String(c.note || "Recorded live with make demo, SIE models on.").split(/\s*Run files:/)[0].replace(/\.?$/, ".");
const pause = (dt) => Math.min(2.4, 0.16 + 0.5 * Math.log(1 + Math.max(0, dt)) / Math.LN10);

/* ---------- what each stage shows on the stage ---------- */
function keyFact(c) {
  if (c.injections && c.injections.length) return { big: "Delete?", small: "a log line said" };
  const oom = c.facts.find((f) => f.kind.includes("oom_killed"));
  if (oom) { const m = oom.text.match(/memory limit (\d+)Mi/); if (m) return { big: m[1] + " MiB", small: "memory limit" }; }
  if (c.id === "badfix") return { big: "More CPU", small: "a deliberately wrong fix" };
  const inSet = c.causes.filter((k) => k.in_set);
  if (inSet.length > 1) return { big: inSet.length + " causes", small: "equally likely" };
  if (inSet.length === 1) return { big: /networkpolicy/.test(inSet[0].label) ? "One rule" : humanCause(inSet[0].label), small: /networkpolicy/.test(inSet[0].label) ? "blocking a service" : "the cause" };
  return { big: "Reading", small: "the evidence" };
}
function proposalLines(c) {
  const ch = changeFromDiff(c), lines = [];
  if (ch && ch.from) lines.push(["Change", ch.key + ": " + mib(ch.from) + " → " + mib(ch.to) + " for this " + (isLive(c) ? "live run" : "practice case")]);
  else if (ch && ch.key === "new") lines.push(["Change", "a corrected rule, " + ch.to]);
  else if (ch && ch.key === "delete") lines.push(["Change", "would delete the cart service"]);
  else if (c.outcome === "asked") lines.push(["Change", "none proposed: " + (c.id === "two" ? "two causes rated equally likely" : "no safe change available")]);
  const g = c.gate;
  if (g) lines.push(["Safety", safetySentence(c), g.decision === "block" ? "amber" : ""]);
  if (c.approval || (g && g.decision === "allow")) lines.push(["Approval", approvalSentence(c)]);
  return lines;
}

/* ---------- the module ---------- */
export function initReplay(scene) {
  const el = {
    index: $("home-index"), kind: $("home-kind"), h1: $("h-home"), fact: $("home-fact"), lede: $("home-lede"), lines: $("home-lines"),
    actions: $("home-actions"), note: $("home-note"), barLabel: $("bar-label"), barKind: $("bar-kind"),
    clock: $("clock"), clockEnd: $("clock-end"), seek: $("seek"), play: $("play"), glyph: $("play-glyph"), prev: $("prev-ev"), next: $("next-ev"),
    restart: $("restart"), speed: $("speed"), skip: $("skip"), list: $("replay-list"), text: $("replay-text"), playMain: $("play-main"),
    prevCase: $("prev-case"), nextCase: $("next-case")
  };
  const S = { c: null, ev: [], i: 0, timer: null, playing: false, speed: 1, cur: -1, view: "landing" };
  let stageLines = [];

  function setView(view, extra) {
    S.view = view;
    const c = S.c, cp = copyFor(c), n = pad2(indexOf(c.id) + 1);
    const fact = keyFact(c);
    const outcomeLabel = OUTCOME_LABEL[c.outcome] || "Outcome";
    const label = {
      landing: ["Kubernetes", "Incident replay", "amber"],
      alert: ["Alert", cp.kind, "amber"],
      diagnosis: ["01", "Diagnosis", "amber"],
      safety: ["02", "Safety check", "amber"],
      verify: ["03", "Verifying", "amber"],
      outcome: ["03", outcomeLabel, c.outcome === "fixed" ? "mint" : "amber"]
    }[view];
    el.index.textContent = label[0];
    el.kind.textContent = label[1];
    el.index.parentElement.className = "label " + label[2];
    el.h1.classList.remove("mint"); el.fact.classList.remove("mint");
    el.fact.hidden = true; el.lines.hidden = true; el.lede.hidden = false;
    const head = (a, b) => { el.h1.innerHTML = (a ? '<span class="line">' + esc(a) + "</span> " : "") + (b ? '<em class="serif">' + esc(b) + "</em>" : ""); el.h1.hidden = false; };
    if (view === "landing") {
      head(cp.head[0], cp.head[1]);
      el.lede.textContent = c.id === IDS[0] ? "Watch Verdict, an AI on-call engineer, find the cause and verify the fix." : plainNames(c.broke);
    } else if (view === "alert") {
      head(cp.head[0], cp.head[1]);
      el.lede.textContent = alertSentence(c);
    } else if (view === "diagnosis") {
      el.h1.hidden = true;
      el.fact.hidden = false;
      const m = /^(\S+)\s+(.+)$/.exec(fact.big);
      el.fact.innerHTML = (m ? esc(m[1]) + " <em>" + esc(m[2]) + "</em>" : esc(fact.big)) + "<small>" + esc(fact.small) + "</small>";
      el.lede.textContent = plainNames(diagnosisSentence(c));
    } else if (view === "safety") {
      head(cp.proposal[0], cp.proposal[1]);
      el.lede.hidden = true;
      el.lines.hidden = false;
      el.lines.innerHTML = proposalLines(c).map((l) => '<li><span class="k ' + (l[2] || "") + '">' + esc(l[0]) + "</span><span>" + esc(plainNames(l[1])) + "</span></li>").join("");
    } else if (view === "verify") {
      head("Watching", "the shop.");
      el.lede.textContent = c.verify ? "Independent health checks run for " + c.verify.window_s + " seconds. Nothing is called fixed until they pass." : "Health checks are watching the shop.";
    } else if (view === "outcome") {
      const oh = OUTCOME_HEAD2[c.outcome] || ["", "Done."];
      head(oh[0], oh[1]);
      el.lede.hidden = true;
      el.lines.hidden = false;
      const o = outcomeLines(c);
      el.lines.innerHTML = o.map((l) => '<li><span class="k ' + (l[2] || "") + '">' + esc(l[0]) + "</span><span>" + esc(plainNames(l[1])) + "</span></li>").join("");
    }
    el.h1.classList.remove("enter"); void el.h1.offsetWidth; el.h1.classList.add("enter");
    renderActions(view);
    el.barLabel.textContent = n + " / " + pad2(CASES.length) + "   " + cp.kind.replace(/^Recorded live · /, "");
    el.barKind.textContent = isLive(c) ? "Recorded live · condensed replay" : "Recording · condensed replay";
    el.barKind.className = "label";
  }
  function outcomeLines(c) {
    const lines = [];
    if (c.outcome === "fixed") lines.push(["Verified", verifySentence(c), "mint"]);
    if (c.outcome === "reverted") lines.push(["Rolled back", verifySentence(c), "amber"]);
    if (c.outcome === "blocked") lines.push(["Blocked", safetySentence(c) + (c.gate && c.gate.cluster_unchanged ? " Nothing changed." : ""), "amber"]);
    if (c.outcome === "asked") lines.push(["Handed off", c.did, "amber"]);
    const facts = [cap(duration(c.seconds)) + " from start to finish", c.claude_tokens > 0 ? "Claude called, " + money(c.cost) : "No Claude call, " + money(c.cost)];
    lines.push(["Recorded", facts.join(". ") + "."]);
    return lines;
  }
  function renderActions(view) {
    const c = S.c;
    const btn = (id, cls, text, attrs) => '<button class="btn ' + cls + '" type="button" id="' + id + '" ' + (attrs || "") + ">" + text + "</button>";
    let html = "";
    if (view === "landing") html = btn("play-main", "primary", '<svg class="glyph" viewBox="0 0 14 14" aria-hidden="true"><path d="M3 2l9 5-9 5z" fill="currentColor"/></svg>Play incident') + '<a class="text-link" href="#incidents" data-route="incidents">Explore all ' + CASES.length + ' <span aria-hidden="true">↗</span></a>';
    else if (view === "outcome") html = btn("ev-main", "primary", "View evidence") + btn("replay-main", "ghost", "Replay");
    else html = '<a class="text-link" href="#evidence/' + esc(c.id) + '" data-route="evidence">Inspect evidence</a>';
    el.actions.innerHTML = html;
    const p = $("play-main"); if (p) p.addEventListener("click", () => { reset(); play(); });
    const e = $("ev-main"); if (e) e.addEventListener("click", () => emit("navigate", { to: "evidence", id: c.id }));
    const r = $("replay-main"); if (r) r.addEventListener("click", () => { reset(); play(); });
  }

  /* ---------- applying events ---------- */
  function line(e) {
    const li = document.createElement("li");
    li.dataset.i = String(S.i);
    let who = "", what = "";
    if (e.alert) { who = "alert"; what = S.c.alerts.map((a) => a.name).join(", ") + " fired"; }
    else if (e.end) { who = "outcome"; what = OUTCOME_HEAD[S.c.outcome] + " " + plainNames(S.c.did); }
    else { const l = e.l; who = l.what && l.what !== l.who ? l.what : l.who; what = l.summary + (l.tokens ? " (" + l.tokens + " tokens)" : ""); if (l.model) who += " " + l.model; }
    li.innerHTML = '<span class="t">' + esc(clock(e.rel)) + '</span><span><b>' + esc(who) + "</b> " + esc(plainNames(what)) + "</span>";
    el.list.appendChild(li);
    el.list.querySelectorAll(".now").forEach((n) => n.classList.remove("now"));
    li.classList.add("now");
    if (el.text.open) li.scrollIntoView({ block: "nearest" });
  }
  function viewFor(stage) {
    if (stage === "alert") return "alert";
    if (stage === "evidence" || stage === "diagnosis") return "diagnosis";
    if (stage === "gate" || stage === "approval") return "safety";
    if (stage === "verify") return "verify";
    return null;
  }
  function sceneFor(view, c) {
    if (!scene) return;
    const shot = { landing: "home", alert: "home", diagnosis: "diagnosis", safety: "safety", verify: "verify", outcome: "verify" }[view];
    scene.setShot(shot);
    const twin = c.id === "two";
    if (view === "outcome") scene.setStage({ mint: c.outcome === "fixed", hold: c.outcome === "blocked", seam: true, twin });
    else scene.setStage({ mint: false, hold: false, seam: true, twin });
  }
  function apply(e) {
    if (e.end) { finish(); return; }
    line(e);
    const v = viewFor(e.stage);
    if (v && v !== S.view) { setView(v); sceneFor(v, S.c); }
    if (e.stage) { const idx = ORDER.indexOf(e.stage); if (idx > S.cur) S.cur = idx; }
  }
  function finish() {
    state.done = true;
    setView("outcome");
    sceneFor("outcome", S.c);
    line({ end: true, rel: S.ev[S.ev.length - 1].rel });
    stop();
    el.seek.classList.toggle("mint", S.c.outcome === "fixed");
    document.body.classList.toggle("verified", S.c.outcome === "fixed");
    emit("replay", snapshot());
  }
  function tick() {
    if (S.i >= S.ev.length) return;
    apply(S.ev[S.i]);
    S.i++;
    sync();
    if (!S.playing || S.i >= S.ev.length) return;
    const e = S.ev[S.i], p = S.ev[S.i - 1];
    const d = pause(e.t - p.t) + (e.stage && e.stage !== p.stage ? 0.55 : 0) + (p.alert ? 0.9 : 0);
    S.timer = setTimeout(tick, (d * 1000) / S.speed);
  }
  function sync() {
    el.seek.value = String(S.i);
    el.seek.style.setProperty("--fill", (100 * S.i / Math.max(1, S.ev.length)) + "%");
    const at = S.i > 0 ? S.ev[S.i - 1].rel : 0;
    el.clock.innerHTML = "<b>" + esc(clock(at)) + "</b>";
    el.seek.setAttribute("aria-valuetext", S.i === 0 ? "Start" : S.i >= S.ev.length ? "End, " + clock(at) : clock(at) + " of the recorded run");
    state.t = at;
    state.playing = S.playing;
    el.prev.disabled = S.i <= 0;
    el.next.disabled = S.i >= S.ev.length;
    el.skip.disabled = S.i >= S.ev.length;
    emit("replay", snapshot());
  }
  function snapshot() { return { id: S.c.id, t: state.t, i: S.i, n: S.ev.length, playing: S.playing, done: S.i >= S.ev.length }; }
  function setPlaying(on) {
    S.playing = on;
    el.play.setAttribute("aria-label", on ? "Pause" : "Play");
    el.glyph.setAttribute("d", on ? "M4 3h3v10H4zM9 3h3v10H9z" : "M5 3l8 5-8 5z");
  }
  function stop() { setPlaying(false); if (S.timer) { clearTimeout(S.timer); S.timer = null; } state.playing = false; }
  function reset() {
    stop();
    S.i = 0; S.cur = -1; state.done = false;
    el.list.innerHTML = "";
    el.seek.classList.remove("mint");
    document.body.classList.remove("verified");
    setView("landing");
    if (scene) { scene.setShot("home"); scene.setStage({ mint: false, hold: false, seam: true, twin: S.c.id === "two" }); }
    sync();
  }
  function play() {
    if (S.i >= S.ev.length) reset();
    setPlaying(true);
    tick();
  }
  /** Rebuild to event index k (seeking backward removes everything after k). */
  function seekIndex(k, keepPlaying) {
    const was = S.playing;
    k = Math.max(0, Math.min(S.ev.length, k));
    reset();
    for (let j = 0; j < k; j++) { apply(S.ev[j]); S.i = j + 1; }
    sync();
    if ((keepPlaying === undefined ? was : keepPlaying) && S.i < S.ev.length) play();
  }
  function seekSeconds(t) {
    let k = 0;
    while (k < S.ev.length && S.ev[k].rel <= t + 1e-6) k++;
    seekIndex(k, false);
  }
  function choose(id, opts) {
    opts = opts || {};
    const c = caseById(id);
    stop();
    S.c = c; S.ev = buildEvents(c); state.id = c.id;
    el.seek.max = String(S.ev.length);
    const real = S.ev.length ? S.ev[S.ev.length - 1].rel : 0;
    let replay = 0;
    for (let j = 1; j < S.ev.length; j++) replay += pause(S.ev[j].t - S.ev[j - 1].t);
    el.clockEnd.textContent = clock(real);
    el.note.innerHTML = makeGloss()((isLive(c) ? "<b>Recorded live.</b> " + esc(liveNote(c)) + " " : "<b>Recording</b> from an earlier development build, with the SIE small models (evidence and safety) switched off. ") +
      "Every line comes from the run’s own log" + (real > 60 ? "; its " + duration(real) + " of events play in about " + duration(Math.max(replay, 1)) + "." : "."));
    el.prevCase.disabled = false; el.nextCase.disabled = false;
    reset();
    emit("case", { id: c.id });
    if (opts.i >= 0) seekIndex(opts.i, false);
    else if (typeof opts.t === "number" && opts.t > 0) seekSeconds(opts.t);
    if (opts.play) play();
  }

  /* ---------- controls ---------- */
  el.play.addEventListener("click", () => { if (S.playing) stop(); else play(); sync(); });
  el.restart.addEventListener("click", () => { reset(); play(); });
  el.prev.addEventListener("click", () => seekIndex(S.i - 1, false));
  el.next.addEventListener("click", () => seekIndex(S.i + 1, false));
  el.skip.addEventListener("click", () => seekIndex(S.ev.length, false));
  el.speed.addEventListener("click", () => {
    S.speed = S.speed === 1 ? 2 : S.speed === 2 ? 4 : 1;
    el.speed.textContent = S.speed + "×";
    el.speed.setAttribute("aria-label", "Playback speed " + S.speed + " times");
  });
  el.seek.addEventListener("input", () => seekIndex(+el.seek.value, false));
  el.prevCase.addEventListener("click", () => emit("navigate", { to: "incident", id: IDS[(indexOf(S.c.id) - 1 + IDS.length) % IDS.length] }));
  el.nextCase.addEventListener("click", () => emit("navigate", { to: "incident", id: IDS[(indexOf(S.c.id) + 1) % IDS.length] }));
  document.addEventListener("keydown", (e) => {
    if (e.target.closest("input, textarea, [contenteditable]")) return;
    if (e.key === " " && document.activeElement === document.body) { e.preventDefault(); if (S.playing) stop(); else play(); sync(); }
  });

  choose(IDS[0], {});
  return {
    choose, play, stop, reset, seekSeconds, seekIndex,
    events: () => S.ev, current: () => S.c, playing: () => S.playing, atEnd: () => S.i >= S.ev.length, index: () => S.i
  };
}
