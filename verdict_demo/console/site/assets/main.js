/* Verdict console: navigation, deep links, tooltips and small controls. */
(function () {
  "use strict";
  var VL = window.VL;
  function $(id) { return document.getElementById(id); }

  function init() {
    VL.player.init();
    VL.sections.init();
    VL.ask.init();
    VL.sections.selectCase(VL.player.state().k.c, false);

    var bar = $("bar"), nav = $("nav"), menuBtn = $("menu-btn");
    var smooth = VL.still ? "auto" : "smooth";
    /* some embedded viewers refuse history calls; the page must keep working without them */
    function setHash(h, replace) {
      try { if (replace) history.replaceState(null, "", h); else history.pushState(null, "", h); } catch (e) { /* stay on the current address */ }
    }

    /* ---- replay links: any "see this recording" control drives the one player ---- */
    function watch(id) {
      VL.player.choose(id, { force: true, animate: false });
      VL.player.setMode("replay", false);
      window.scrollTo({ top: 0, behavior: smooth });
      setHash("#demo", true);
      VL.player.restart();
      var t = $("t-play");
      if (t) t.focus({ preventScroll: true });
    }
    document.addEventListener("click", function (e) {
      var w = e.target.closest ? e.target.closest("[data-watch]") : null;
      if (w) { e.preventDefault(); watch(w.getAttribute("data-watch")); }
    });

    /* ---- deep links: #overview and #demo are two views of the same console ---- */
    function route(animate) {
      var h = location.hash.replace("#", "");
      if (h === "demo") { VL.player.setMode("replay", animate); window.scrollTo({ top: 0, behavior: animate ? smooth : "instant" }); }
      else if (h === "overview" || h === "") { if (h === "overview") { VL.player.pause(); VL.player.setMode("overview", animate); window.scrollTo({ top: 0, behavior: animate ? smooth : "instant" }); } }
      else { var el = $(h); if (el) el.scrollIntoView({ behavior: animate ? smooth : "instant", block: "start" }); }
    }
    document.addEventListener("click", function (e) {
      var a = e.target.closest ? e.target.closest('a[href^="#"]') : null;
      if (!a) return;
      var h = a.getAttribute("href");
      setMenu(false);
      if (h === "#demo" || h === "#overview") {
        e.preventDefault();
        if (location.hash !== h) setHash(h, false);
        route(true);
      }
    });
    window.addEventListener("hashchange", function () { route(true); });
    window.addEventListener("popstate", function () { route(false); });
    VL.on("mode", function (mode) {
      var want = mode === "replay" ? "#demo" : "#overview";
      if ((location.hash === "#demo" || location.hash === "#overview" || location.hash === "") && location.hash !== want && !(mode === "overview" && location.hash === "")) {
        setHash(want, true);
      }
    });
    route(false);
    /* the sections below are filled in after the browser's own jump to the anchor, so land on it again once layout settles */
    if (location.hash && !/^#(demo|overview)$/.test(location.hash)) {
      window.addEventListener("load", function () { route(false); });
      if (document.fonts && document.fonts.ready) document.fonts.ready.then(function () { route(false); });
    }

    /* ---- header: section indicator and the phone menu ---- */
    function setActive(id) {
      Array.prototype.forEach.call(nav.querySelectorAll("a"), function (a) {
        if (a.dataset.id === id) a.setAttribute("aria-current", "true"); else a.removeAttribute("aria-current");
      });
    }
    if ("IntersectionObserver" in window) {
      var spy = new IntersectionObserver(function (entries) {
        entries.forEach(function (en) { if (en.isIntersecting) setActive(en.target.id === "overview" ? "demo" : en.target.id); });
      }, { rootMargin: "-30% 0px -65% 0px" });
      Array.prototype.forEach.call(document.querySelectorAll("main > section"), function (s) { spy.observe(s); });
      new IntersectionObserver(function (en) { bar.classList.toggle("scrolled", !en[0].isIntersecting); }).observe($("sentinel"));
    }
    function setMenu(open) {
      document.body.classList.toggle("menu-open", open);
      menuBtn.setAttribute("aria-expanded", String(open));
      menuBtn.querySelector("span").textContent = open ? "Close" : "Menu";
    }
    menuBtn.addEventListener("click", function () { setMenu(!document.body.classList.contains("menu-open")); });
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape" && document.body.classList.contains("menu-open")) { setMenu(false); menuBtn.focus(); }
    });

    /* ---- jargon tooltips ---- */
    var tip = $("tip"), tipFor = null, tipHow = "", tipTimer = null, tipShownAt = 0;
    function showTip(el, how) {
      if (tipFor && tipFor !== el) tipFor.removeAttribute("aria-describedby");
      tipFor = el; tipHow = how;
      tip.textContent = VL.glossText(el.dataset.term);
      el.setAttribute("aria-describedby", "tip");
      var r = el.getBoundingClientRect(), w = tip.offsetWidth, h = tip.offsetHeight;
      var top = r.bottom + 8;
      if (top + h > window.innerHeight - 8) top = Math.max(8, r.top - h - 8);
      tip.style.left = Math.max(12, Math.min(r.left, window.innerWidth - w - 12)) + "px";
      tip.style.top = top + "px";
      tip.classList.add("show");
    }
    function hideTip() {
      if (tipFor) tipFor.removeAttribute("aria-describedby");
      tipFor = null;
      tip.classList.remove("show");
    }
    function termOf(e) { return e.target.closest ? e.target.closest(".term") : null; }
    document.addEventListener("mouseover", function (e) {
      var t = termOf(e);
      if (!t || tipFor === t) return;
      if (tipTimer) { clearTimeout(tipTimer); tipTimer = null; }
      if (Date.now() - tipShownAt < 500) { showTip(t, "hover"); tipShownAt = Date.now(); return; }
      tipTimer = setTimeout(function () { tipTimer = null; showTip(t, "hover"); tipShownAt = Date.now(); }, 280);
    });
    document.addEventListener("mouseout", function (e) {
      var t = termOf(e);
      if (!t) return;
      if (tipTimer) { clearTimeout(tipTimer); tipTimer = null; }
      if (!(e.relatedTarget && t.contains(e.relatedTarget)) && tipHow === "hover") hideTip();
    });
    document.addEventListener("focusin", function (e) { var t = termOf(e); if (t) showTip(t, "focus"); });
    document.addEventListener("focusout", function (e) { if (termOf(e)) hideTip(); });
    document.addEventListener("click", function (e) {
      var t = termOf(e);
      if (!t) { hideTip(); return; }
      if (tipFor === t && tipHow === "tap") hideTip(); else showTip(t, tipHow === "hover" ? "hover" : "tap");
    });
    window.addEventListener("scroll", hideTip, { passive: true });

    /* ---- copy buttons ---- */
    Array.prototype.forEach.call(document.querySelectorAll("[data-copy]"), function (btn) {
      var label = btn.textContent;
      btn.addEventListener("click", function () {
        var src = $(btn.getAttribute("data-copy")), text = src ? src.textContent : "";
        function done(ok) {
          btn.textContent = ok ? "Copied" : "Select the text and copy";
          btn.classList.toggle("ok", ok);
          setTimeout(function () { btn.textContent = label; btn.classList.remove("ok"); }, 1800);
        }
        if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(text).then(function () { done(true); }, function () { done(false); });
        else done(false);
      });
    });

    /* ---- the approval example, enlarged ---- */
    var zoom = $("zoom"), zoomFrom = null;
    Array.prototype.forEach.call(document.querySelectorAll("[data-zoom]"), function (b) {
      b.addEventListener("click", function () {
        zoomFrom = b;
        if (zoom.showModal) zoom.showModal(); else window.open(zoom.querySelector("img").src, "_blank", "noopener");
      });
    });
    if (zoom) {
      zoom.addEventListener("click", function (e) { if (e.target === zoom || e.target.closest("[data-close]")) zoom.close(); });
      zoom.addEventListener("close", function () { if (zoomFrom) zoomFrom.focus(); });
    }
    Array.prototype.forEach.call(document.querySelectorAll("img[data-fallback]"), function (img) {
      function swap() { var f = $(img.getAttribute("data-fallback")); if (f) f.hidden = false; img.hidden = true; }
      if (img.complete && !img.naturalWidth) swap(); else img.addEventListener("error", swap);
    });
  }

  if (!window.VL || !VL.DATA.cases.length) {
    document.documentElement.classList.add("no-data");
    return;
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();
})();
