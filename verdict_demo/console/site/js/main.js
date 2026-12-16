// Boot: scene (or static fallback), replay, sections, router, navigation and tooltips.

import { IDS, caseById, state, on, emit, prefs } from "./store.js";
import { glossText, makeGloss } from "./text.js";
import { initScene } from "./scene.js";
import { initReplay } from "./replay.js";
import { initEvidence } from "./evidence.js";
import { initIncidents } from "./incidents.js";
import { initHow } from "./how.js";
import { initResults } from "./results.js";
import { initSetup } from "./setup.js";
import { initAsk } from "./ask.js";

const $ = (id) => document.getElementById(id);
const SECTIONS = ["home", "evidence", "incidents", "how", "results", "setup", "ask"];
const STAGE_CLASS = { home: "", evidence: "off", incidents: "", how: "", results: "off", setup: "off", ask: "" };  /* the object appears only where it has a role */
/* On phones the object only appears where a section reserves room for it. */
const NARROW_ANCHOR = { home: "home-art", how: "how-art" };  /* on phones Ask shows its rendered still instead of the live sphere */

async function boot() {
  const stage = $("stage");
  /* The scene loads after the first route, so a deep link never waits for three.js.
     Until it arrives, calls are remembered and replayed; the stills stand in. */
  let scene = null;
  const want = { shot: "home", stage: {}, layer: -1, anchor: null };
  const sceneProxy = {
    setShot(name) { want.shot = name; if (scene) scene.setShot(name); },
    setStage(s) { want.stage = Object.assign({}, want.stage, s); if (scene) scene.setStage(s); },
    setLayer(i) { want.layer = i; if (scene) scene.setLayer(i); },
    setAnchor(el) { want.anchor = el; if (scene) scene.setAnchor(el); }
  };

  /* The home section's shot follows the replay; other sections have their own. Only the visible section drives the scene. */
  let active = "home", homeShot = "home";
  const proxy = {
    setShot(name) { homeShot = name; if (active === "home") sceneProxy.setShot(name); },
    setStage(s) { sceneProxy.setStage(s); },
    setLayer(i) { sceneProxy.setLayer(i); }
  };

  const replay = initReplay(proxy);
  const evidence = initEvidence(replay);
  const incidents = initIncidents(sceneProxy);
  initHow(sceneProxy);
  initResults();
  initSetup();
  initAsk();

  /* ---------- router ---------- */
  function parse(hash) {
    const h = (hash || "").replace(/^#\/?/, "");
    const [path, query] = h.split("?");
    const parts = path.split("/");
    const q = {};
    (query || "").split("&").forEach((kv) => { const [k, v] = kv.split("="); if (k) q[k] = decodeURIComponent(v || ""); });
    if (parts[0] === "incident" && parts[1]) return { to: "incident", id: parts[1], t: q.t !== undefined ? parseFloat(q.t) : undefined, i: q.i !== undefined ? parseInt(q.i, 10) : undefined };
    if (parts[0] === "evidence") return { to: "evidence", id: parts[1] || state.id };
    if (SECTIONS.includes(parts[0])) return { to: parts[0] };
    return { to: "home" };
  }
  function hashFor(r) {
    if (r.to === "incident") return "#incident/" + r.id + (r.t > 0 ? "?t=" + (Math.round(r.t * 10) / 10) + (r.i > 0 ? "&i=" + r.i : "") : "");
    if (r.to === "evidence") return "#evidence/" + r.id;
    return "#" + r.to;
  }
  let pendingPlay = false, lastRoute = null;
  function scrollTo(id, instant) {
    const el = $(id);
    if (!el) return;
    const top = id === "home" ? 0 : el.getBoundingClientRect().top + window.scrollY - 8;
    window.scrollTo({ top, behavior: instant || prefs.reduced ? "instant" : "smooth" });
  }
  function handle(r, instant) {
    if (r.to === "incident") {
      const c = caseById(r.id);
      if (evidence.shown()) evidence.hide();
      const same = replay.current().id === c.id;
      if (!same) replay.choose(c.id, { t: r.t, i: r.i, play: pendingPlay });
      else if (pendingPlay) { replay.reset(); replay.play(); }
      else if (r.i >= 0 && r.i !== replay.index()) replay.seekIndex(r.i, false);
      else if (typeof r.t === "number" && Math.abs(r.t - state.t) > 0.05) replay.seekSeconds(r.t);
      pendingPlay = false;
      incidents.select(c.id, false);
      scrollTo("home", instant);
      setActive("home");
    } else if (r.to === "evidence") {
      evidence.show(r.id);
      scrollTo("evidence", instant);
      setActive("evidence");
    } else {
      if (r.to !== "home" && evidence.shown() && r.to !== "evidence") { /* keep evidence open while browsing */ }
      scrollTo(r.to, instant);
      setActive(r.to);
    }
    lastRoute = r;
  }
  function go(r, replace) {
    const h = hashFor(r);
    if (replace) history.replaceState(null, "", h); else history.pushState(null, "", h);
    handle(r, false);
  }
  on("navigate", (d) => {
    if (d.to === "incident" && d.play) pendingPlay = true;
    go({ to: d.to, id: d.id, t: d.t });
  });
  window.addEventListener("hashchange", () => handle(parse(location.hash), false));
  document.addEventListener("click", (e) => {
    const a = e.target.closest('a[href^="#"]');
    if (!a || e.defaultPrevented || e.metaKey || e.ctrlKey) return;
    if (a.classList.contains("skip")) { e.preventDefault(); const m = $("main"); m.tabIndex = -1; m.focus(); return; }
    const r = parse(a.getAttribute("href"));
    const fromMenu = prefs.narrow && nav.contains(a);
    e.preventDefault();
    go(r);
    closeMenu();
    if (fromMenu) { const h = $(r.to) && $(r.to).querySelector("h1, h2"); if (h) { h.tabIndex = -1; h.focus({ preventScroll: true }); } }
  });
  /* Keep the replay position in the URL (Back restores run and time). */
  let urlTimer = 0;
  function writeUrl(s) {
    const r = { to: "incident", id: s.id, t: s.t, i: s.i };
    if (location.hash === "" && !(s.t > 0)) return;
    if (location.hash === "" || /^#(home$|incident\/)/.test(location.hash)) history.replaceState(null, "", hashFor(r));
  }
  on("replay", (s) => {
    document.body.classList.toggle("transport-live", !!(s.playing || s.t > 0));
    if (evidence.shown()) { evidence.refresh(); return; }
    clearTimeout(urlTimer);
    if (!s.playing) { writeUrl(s); return; }
    urlTimer = setTimeout(() => writeUrl(s), 400);
  });
  on("case", (d) => incidents.select(d.id, false));

  /* ---------- nav and scroll-spy ---------- */
  const nav = $("nav"), menu = $("menu");
  function setActive(id) {
    active = id;
    nav.querySelectorAll("a").forEach((a) => {
      if (a.dataset.route === id) a.setAttribute("aria-current", "true"); else a.removeAttribute("aria-current");
    });
    sceneProxy.setShot(id === "home" ? homeShot : id);
    const shown = !prefs.narrow || id in NARROW_ANCHOR;
    stage.className = shown ? STAGE_CLASS[id] || "" : "off";
    sceneProxy.setAnchor(prefs.narrow && NARROW_ANCHOR[id] ? $(NARROW_ANCHOR[id]) : null);
  }
  prefs.onNarrow(() => setActive(active));
  if ("IntersectionObserver" in window) {
    const spy = new IntersectionObserver((entries) => {
      entries.forEach((en) => { if (en.isIntersecting) setActive(en.target.id); });
    }, { rootMargin: "-40% 0px -55% 0px" });
    SECTIONS.forEach((id) => { const s = $(id); if (s) spy.observe(s); });
  }
  function closeMenu() { nav.classList.remove("open"); menu.setAttribute("aria-expanded", "false"); nav.inert = prefs.narrow; }
  closeMenu();
  prefs.onNarrow(() => { nav.inert = prefs.narrow && !nav.classList.contains("open"); });
  menu.addEventListener("click", () => {
    const open = !nav.classList.contains("open");
    nav.classList.toggle("open", open);
    menu.setAttribute("aria-expanded", String(open));
    nav.inert = !open;
    if (open) nav.querySelector("a").focus();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && nav.classList.contains("open")) { closeMenu(); menu.focus(); }
  });

  /* ---------- tooltips for jargon ---------- */
  const tip = $("tip");
  let tipFor = null;
  function showTip(el) {
    tipFor = el;
    tip.textContent = glossText(el.dataset.term);
    el.setAttribute("aria-describedby", "tip");
    const r = el.getBoundingClientRect(), w = tip.offsetWidth, h = tip.offsetHeight;
    let top = r.bottom + 8;
    if (top + h > window.innerHeight - 8) top = Math.max(8, r.top - h - 8);
    tip.style.left = Math.max(12, Math.min(r.left, window.innerWidth - w - 12)) + "px";
    tip.style.top = top + "px";
    tip.classList.add("show");
  }
  function hideTip() { if (tipFor) tipFor.removeAttribute("aria-describedby"); tipFor = null; tip.classList.remove("show"); }
  const termOf = (e) => (e.target.closest ? e.target.closest(".term") : null);
  document.addEventListener("mouseover", (e) => { const t = termOf(e); if (t && t !== tipFor) showTip(t); });
  document.addEventListener("mouseout", (e) => { const t = termOf(e); if (t && !(e.relatedTarget && t.contains(e.relatedTarget))) hideTip(); });
  document.addEventListener("focusin", (e) => { const t = termOf(e); if (t) showTip(t); });
  document.addEventListener("focusout", (e) => { if (termOf(e)) hideTip(); });
  document.addEventListener("click", (e) => { const t = termOf(e); if (!t) hideTip(); else if (tipFor === t) hideTip(); else showTip(t); });
  /* The tip follows its term while the page scrolls (a focused term scrolls itself into view, smoothly). */
  let tipRaf = 0;
  window.addEventListener("scroll", () => { if (tipFor && !tipRaf) tipRaf = requestAnimationFrame(() => { tipRaf = 0; if (tipFor) showTip(tipFor); }); }, { passive: true });
  /* 7. jargon gets its tooltip on first mention in the static copy too */
  document.querySelectorAll("#how .more p, #setup .setup-copy p").forEach((p) => { p.innerHTML = makeGloss()(p.innerHTML); });

  /* ---------- first route ---------- */
  handle(parse(location.hash), true);
  document.documentElement.classList.remove("pre-evidence");
  if (!location.hash) history.replaceState(null, "", "#home");

  /* ---------- the scene, after the page is usable ---------- */
  if (!prefs.reduced && !prefs.staticParam) {
    try { scene = await initScene($("scene")); } catch (e) { scene = null; }
  }
  if (!scene) { document.body.classList.add("static"); return; }
  scene.setShot(active === "home" ? homeShot : active);
  scene.setStage(want.stage);
  if (want.layer >= 0) scene.setLayer(want.layer);
  scene.setAnchor(want.anchor);
}

boot();
