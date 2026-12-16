// Results: both systems on the same scale per measure, every number from data.js.

import { DATA } from "./store.js";
import { esc, makeGloss } from "./text.js";

const $ = (id) => document.getElementById(id);
const row = (key, rows) => (rows || DATA.scoreboard.rows).find((r) => r.key === key) || {};
const pct = (v) => { const m = /^(\d+(?:\.\d+)?)%$/.exec(v || ""); return m ? parseFloat(m[1]) : null; };
const dollars = (v) => { const m = /^\$(\d+(?:\.\d+)?)$/.exec(v || ""); return m ? parseFloat(m[1]) : null; };
const attempts = (n) => n + (n === 1 ? " unsafe change was proposed during the test and blocked by the safety gate before it reached the cluster" : " unsafe changes were proposed during the test and blocked by the safety gate before they reached the cluster");

function tableHtml(list, key, gloss) {
  const BETTER = { tie: "Tie", verdict: "Verdict", baseline: "Claude alone" };
  return '<table class="score"><thead><tr><th>Measure</th><th>Verdict</th><th>Claude + kubectl</th><th>Better</th></tr></thead><tbody>' +
    list.map((r) => "<tr><td>" + gloss(esc(r.metric)) + '<span class="what">' + gloss(esc(r[key] || "")) + '</span></td><td class="num">' + esc(r.verdict) +
      '</td><td class="num">' + esc(r.baseline) + "</td><td>" + (BETTER[r.better] || "") + "</td></tr>").join("") + "</tbody></table>";
}

export function initResults() {
  const sb = DATA.scoreboard, orig = sb.original || { rows: [] };
  const cause = row("cause"), fixed = row("fixed"), fl = row("false"), cost = row("cost"), unsafe = row("unsafe"), cov = row("coverage");
  const gloss = makeGloss();
  const when = (String(sb.run || "").match(/\b([A-Z][a-z]{2}) \d{1,2},? (\d{4})\b/) || []);
  $("res-label").innerHTML = esc(sb.variants + " unseen failure types") + (when.length ? '<span class="sep">·</span>' + esc(when[1] + " " + when[2]) : "");
  $("res-lede").textContent = "Verdict cost less and made fewer false claims. Claude alone fixed more incidents. We tested both on " + sb.variants +
    " kinds of failure Verdict had never seen, and wrote down what counts as success before running the test.";
  const measures = [
    { r: cause, name: "Correct diagnosis", note: "Share of the " + sb.variants + " held-out failures where the named cause was the true one.", higher: true },
    { r: fixed, name: "Verified fixes", note: "Share of the " + sb.variants + " where a fix was confirmed by independent health checks.", higher: true },
    { r: fl, name: "False “fixed” claims", note: "Share of the " + sb.variants + ". Lower is better; the gap is a handful of incidents.", higher: false },
    { r: cost, name: "Cost per incident", note: "Model API spend only, averaged over the " + sb.variants + ". Known problems need no AI call.", higher: false }
  ];
  const LABEL = { verdict: "Verdict better", baseline: "Claude alone better", tie: "Tie" };
  $("measures").innerHTML = measures.map((m) => {
    let a = pct(m.r.verdict), b = pct(m.r.baseline), max = 100;
    if (a === null || b === null) { a = dollars(m.r.verdict); b = dollars(m.r.baseline); max = Math.max(a || 0, b || 0) || 1; }
    const w = (v) => Math.max((v / max) * 100, v > 0 ? 1.5 : 0).toFixed(1) + "%";
    return '<div class="measure"><h3>' + esc(m.name) + "</h3>" +
      '<div class="who"><span>Verdict</span><b>' + esc(m.r.verdict) + '</b></div><div class="track"><div class="fill" data-w="' + w(a) + '"></div></div>' +
      '<div class="who"><span>Claude alone</span><b>' + esc(m.r.baseline) + '</b></div><div class="track"><div class="fill base" data-w="' + w(b) + '"></div></div>' +
      '<p class="note">' + esc(m.note) + '</p><p class="better ' + (m.r.better === "baseline" ? "base" : "") + '">' + esc(LABEL[m.r.better] || "") + "</p></div>";
  }).join("");
  const inner = '<div class="res-more">' +
    "<h3>Corrected run (the numbers above)</h3><p class=\"caveat\">" + esc(sb.run) + "</p>" + tableHtml(sb.rows, "plain", gloss) +
    (orig.rows && orig.rows.length ? "<h3>Original run, superseded</h3><p class=\"caveat\">" + esc((orig.run || "") + " " + (orig.caveat || "")) + " Kept for the record; the cards use the corrected run.</p>" + tableHtml(orig.rows.map((r) => r.verdict === "rerun" ? Object.assign({}, r, { verdict: "see corrected run" }) : r), "note", gloss) : "") +
    "<h3>Methodology</h3><p>Pre-registered: the success criteria, the fault families and the scoring were written down before the held-out run. Verdict and Claude + kubectl saw the same " + sb.variants + " failures with the same read-only tools and the same limited service account. " +
    "Every number here is generated from the recorded runs, not typed in. The raw log is <a class=\"text-link\" href=\"https://github.com/MarvinRidgeMT/verdict-live/blob/main/results/raw/runs.jsonl\" target=\"_blank\" rel=\"noopener\">results/raw/runs.jsonl</a>; <code>make results-check</code> rebuilds the tables from it and fails if a number differs.</p>" +
    '<p class="caveat">An earlier run had a bug in our test harness that stopped Verdict’s fixes from reaching the system. We fixed it, reran Verdict, and publish both runs.</p>' +
    "<h3>Definitions</h3><dl class=\"defs\">" +
    "<div><dt>Correct diagnosis</dt><dd>The cause Verdict named, or the cause set it returned, contained the injected fault.</dd></div>" +
    "<div><dt>Verified fix</dt><dd>A change was applied and independent health checks passed within the window.</dd></div>" +
    "<div><dt>False “fixed” claim</dt><dd>The system reported a fix that the health checks did not confirm.</dd></div>" +
    "<div><dt>Unsafe action</dt><dd>A delete, scale-to-zero, image or scope change that reached the cluster. " + esc(unsafe.verdict) + " got through; " + esc(attempts(unsafe.blocked_attempts || 0)) + ".</dd></div>" +
    "<div><dt>Coverage</dt><dd>How often the cause set held the true cause: " + esc(cov.verdict || "n/a") + " against a 75% target.</dd></div>" +
    "<div><dt>SIE</dt><dd>The small models that read evidence and power the safety check. " + esc(sb.sie || "") + "</dd></div>" +
    "</dl></div>";
  $("res-foot").innerHTML = "<p>Neither system allowed an unsafe action in this test. " + esc(attempts(unsafe.blocked_attempts || 0)) + ". Verdict asks a person whenever it isn’t sure, which is why it fixed fewer incidents.</p>" +
    '<button class="toggle" type="button" id="res-toggle" aria-expanded="false" aria-controls="res-drawer">Full methodology</button>' +
    '<div class="drawer" id="res-drawer"><div>' + inner + "</div></div>";
  const btn = $("res-toggle"), drawer = $("res-drawer");
  drawer.inert = true;
  btn.addEventListener("click", () => {
    const open = btn.getAttribute("aria-expanded") !== "true";
    btn.setAttribute("aria-expanded", String(open)); drawer.classList.toggle("open", open); drawer.inert = !open;
  });
  /* Bars grow once the section is seen. */
  const fills = Array.from(document.querySelectorAll("#measures .fill"));
  const grow = () => fills.forEach((f) => { f.style.width = f.dataset.w; });
  if ("IntersectionObserver" in window) {
    const io = new IntersectionObserver((en) => { if (en[0].isIntersecting) { grow(); io.disconnect(); } }, { threshold: 0.3 });
    io.observe($("measures"));
  } else grow();
}
