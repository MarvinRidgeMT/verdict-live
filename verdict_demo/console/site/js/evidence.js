// Evidence: the changed lines beside the recorded events, the raw log, the service map,
// and the time, source and cost of the run. Each event seeks the replay.

import { caseById, indexOf, pad2, isLive, emit, state } from "./store.js";
import { esc, secs, duration, money, plainNames, alertService, OUTCOME_LABEL, ORDER } from "./text.js";
import { buildEvents, liveNote } from "./replay.js";

const $ = (id) => document.getElementById(id);

/* ---------- service map (ported) ---------- */
const NODES = {
  frontend: [270, 34, "frontend"], ad: [58, 128, "ads"], recommendation: [164, 128, "recommend"], catalog: [270, 128, "catalog"],
  checkout: [376, 128, "checkout"], cart: [482, 128, "cart"], currency: [64, 228, "currency"], shipping: [170, 228, "shipping"],
  payment: [276, 228, "payment"], email: [382, 228, "email"], redis: [482, 228, "redis-cart"]
};
const EDGES = [["frontend", "ad"], ["frontend", "recommendation"], ["frontend", "catalog"], ["frontend", "checkout"], ["frontend", "cart"],
  ["frontend", "currency"], ["frontend", "shipping"], ["recommendation", "catalog"], ["checkout", "catalog"], ["checkout", "cart"],
  ["checkout", "currency"], ["checkout", "shipping"], ["checkout", "payment"], ["checkout", "email"], ["cart", "redis"]];
const KEYS = [["redis-cart", "redis"], ["productcatalog", "catalog"], ["recommendation", "recommendation"], ["checkout", "checkout"],
  ["currency", "currency"], ["shipping", "shipping"], ["payment", "payment"], ["email", "email"], ["cartservice", "cart"], ["frontend", "frontend"], ["adservice", "ad"]];
function nodeOf(s) { s = String(s || "").toLowerCase(); for (const k of KEYS) if (s.includes(k[0])) return k[1]; return null; }
const addTo = (list, k) => { if (k && !list.includes(k)) list.push(k); };
function model(c) {
  const down = [], cause = [], target = [];
  c.alerts.forEach((a) => addTo(down, nodeOf(alertService(a) || a.summary)));
  c.causes.forEach((k) => { if (k.in_set) addTo(cause, nodeOf(k.target)); });
  (c.injections || []).forEach((j) => { const m = (j.line || "").match(/service=([\w-]+)/); if (m) { addTo(down, nodeOf(m[1])); addTo(target, nodeOf(m[1])); } });
  if (c.undo && c.undo.objects) c.undo.objects.forEach((o) => { addTo(down, nodeOf(o)); addTo(target, nodeOf(o)); });
  cause.forEach((k) => addTo(down, k));
  return { down, cause, target };
}
function drawMap(svg, c) {
  const m = model(c);
  let html = "";
  EDGES.forEach((e) => {
    const a = NODES[e[0]], b = NODES[e[1]];
    const hot = m.down.includes(e[0]) || m.down.includes(e[1]);
    html += '<path class="edge' + (hot ? " hot" : "") + '" d="M' + a[0] + " " + (a[1] + 15) + " L" + b[0] + " " + (b[1] - 15) + '"/>';
  });
  Object.keys(NODES).forEach((k) => {
    const n = NODES[k];
    const cls = ["node"];
    let tag = "", tagCls = "";
    if (c.outcome === "fixed" && m.down.includes(k)) { cls.push("ok"); tag = "fixed"; tagCls = "ok"; }
    else if (m.down.includes(k)) { cls.push("down"); tag = m.cause.includes(k) ? "cause" : "broken"; }
    if (m.cause.includes(k) && c.outcome !== "fixed") cls.push("cause");
    html += '<g class="' + cls.join(" ") + '" transform="translate(' + n[0] + " " + n[1] + ')"><rect x="-48" y="-15" width="96" height="30" rx="9"/><circle cx="-34" cy="0" r="3.5"/>' +
      '<text x="-24" y="4">' + n[2] + '</text><text class="tag ' + tagCls + '" x="0" y="31" text-anchor="middle">' + tag + "</text></g>";
  });
  svg.innerHTML = html;
}

/* ---------- six recorded events ---------- */
function keyEvents(c, ev) {
  const first = (pred) => ev.find(pred);
  const last = (pred) => ev.filter(pred).pop();
  const rows = [];
  const push = (name, e, cls, small) => { if (e) rows.push({ name, rel: e.rel, i: ev.indexOf(e) + 1, cls: cls || "on", small }); };
  push("Alert", first((e) => e.alert), "on", c.alerts.length ? c.alerts.map((a) => a.name).join(", ") : "");
  push("Evidence", first((e) => e.stage === "evidence"), "on", "logs, metrics, recent changes");
  const diag = first((e) => e.stage === "diagnosis");
  push(c.outcome === "asked" ? "Diagnosis" : "Proposal", diag, "on", String(c.tier) === "1" ? "Claude, Tier 1" : "known pattern, Tier 0");
  const gate = first((e) => e.stage === "gate");
  if (c.outcome === "blocked") push("Blocked", last((e) => e.stage === "gate"), "hold", "safety check");
  else push("Approval", first((e) => e.stage === "approval") || gate, "on", c.approval && /^policy/.test(c.approval.by || "") ? "automatic, gate passed" : "");
  const ver = first((e) => e.stage === "verify");
  if (ver && c.outcome !== "blocked") push("Applied", ver, "on", "health checks start");
  const end = ev[ev.length - 1];
  if (c.outcome === "fixed") push("Verified", end, "mint", c.verify ? c.verify.window_s + " s healthy" : "");
  else if (c.outcome === "reverted") push("Rolled back", end, "on", c.undo ? "reverted in " + c.undo.seconds + " s" : "");
  else if (c.outcome === "asked") push("Handed off", end, "on", "to a person");
  return rows;
}

function diffHtml(c) {
  const d = c.diff || "";
  if (!d.trim()) return '<p class="diff-empty">' + esc(c.outcome === "asked" ? "No change was proposed. Verdict handed the diagnosis to a person." : "No diff was recorded for this run.") + "</p>";
  const file = (d.match(/\+\+\+ b\/(.+)$/m) || [])[1] || (d.match(/--- a\/(.+)$/m) || [])[1] || "change";
  const sha = c.approval && c.approval.patch_sha256 ? c.approval.patch_sha256.slice(0, 10) : "";
  const body = d.split("\n").filter((l) => !/^(diff --git|index |--- |\+\+\+ )/.test(l));
  const max = 60, shown = body.slice(0, max);
  const rows = shown.map((l) => {
    const cls = l[0] === "+" ? "add" : l[0] === "-" ? "del" : l[0] === "@" ? "hunk" : "";
    return cls ? '<span class="' + cls + '">' + esc(l) + "</span>" : esc(l);
  }).join("\n");
  return '<div class="diff-head"><b>' + esc(file.split("/").pop()) + "</b><span>" + esc(file.split("/").slice(0, -1).join("/")) + (sha ? " · " + sha : "") + "</span></div><pre>" + rows + (body.length > max ? "\n… " + (body.length - max) + " more lines" : "") + "</pre>";
}

export function initEvidence(replay) {
  const section = $("evidence");
  let shownFor = null;
  function render(id) {
    const c = caseById(id);
    shownFor = c.id;
    const ev = buildEvents(c);
    $("ev-label").textContent = "Run " + pad2(indexOf(c.id) + 1) + " / " + (isLive(c) ? "Recorded live" : "Practice incident");
    $("h-evidence").innerHTML = c.outcome === "asked" ? 'What it <em class="serif">found.</em>' : c.outcome === "blocked" ? 'What it <em class="serif">proposed.</em>' : 'What <em class="serif">changed.</em>';
    $("diff-card").innerHTML = diffHtml(c);
    const src = isLive(c) ? liveNote(c).replace(/\.$/, "") : "earlier development build, SIE off";
    $("ev-meta").innerHTML = "<span>Time <b>" + esc(duration(c.seconds)) + "</b></span><span>Source <b>" + esc(src) + "</b></span><span>Cost <b>" + esc(money(c.cost)) + "</b></span>" +
      (c.claude_tokens ? "<span>Claude tokens <b>" + c.claude_tokens + "</b></span>" : "<span>Claude <b>not called</b></span>");
    const rows = keyEvents(c, ev);
    $("events").innerHTML = '<li class="ev-head" aria-hidden="true"><span>Recorded events</span><span>Elapsed time</span></li>' + rows.map((r) =>
      '<li data-i="' + r.i + '"><button type="button" data-i="' + r.i + '"><span class="dot ' + r.cls + '"></span><span class="name">' + esc(r.name) +
      (r.small ? "<small>" + esc(plainNames(r.small)) + "</small>" : "") + '</span><span class="time ' + (r.cls === "mint" ? "mint" : "") + '">' + esc(secs(r.rel)) + "</span></button></li>").join("");
    $("rawlog").innerHTML = c.log.map((l) => '<li class="' + (l.ok === false ? "bad" : "") + '"><span class="t">' + esc(secs(l.t - (ev[0] ? ev[0].t : 0))) + '</span><span class="w">' + esc(l.who) + (l.model ? ' <span class="m">' + esc(l.model) + "</span>" : "") +
      '</span><span class="s">' + esc(l.summary) + (l.tokens ? " · " + l.tokens + " tok" : "") + (l.cost ? " · " + money(l.cost) : "") + "</span></li>").join("");
    drawMap($("map-svg"), c);
    markNow();
  }
  function markNow() {
    const at = state.id === shownFor ? state.t : -1;
    $("events").querySelectorAll("li[data-i]").forEach((li) => {
      const btn = li.querySelector("button");
      const rel = parseFloat(btn.querySelector(".time").textContent);
      li.classList.toggle("now", at >= 0 && Math.abs(rel - at) < 0.05);
    });
  }
  $("events").addEventListener("click", (e) => {
    const b = e.target.closest("button[data-i]");
    if (!b) return;
    const c = caseById(shownFor);
    if (state.id !== c.id) replay.choose(c.id, {});
    replay.seekIndex(+b.dataset.i, false);
    emit("navigate", { to: "incident", id: c.id, t: state.t });
  });
  $("ev-back").addEventListener("click", () => emit("navigate", { to: "incident", id: shownFor || state.id, t: state.t }));
  [["log-toggle", "log-drawer"], ["map-toggle", "map-drawer"]].forEach(([b, d]) => {
    const btn = $(b), drawer = $(d);
    drawer.inert = true;
    btn.addEventListener("click", () => {
      const open = btn.getAttribute("aria-expanded") !== "true";
      btn.setAttribute("aria-expanded", String(open));
      drawer.classList.toggle("open", open);
      drawer.inert = !open;
    });
  });
  return {
    show(id) { section.hidden = false; render(id); },
    hide() { section.hidden = true; },
    refresh() { if (!section.hidden) markNow(); },
    shown: () => !section.hidden
  };
}
