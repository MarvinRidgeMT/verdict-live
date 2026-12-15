/* Verdict console: the demo shop's 11 services, drawn once and re-used by the overview and the replay. */
(function () {
  "use strict";
  var VL = window.VL, NS = "http://www.w3.org/2000/svg";

  /* The Online Boutique call graph the recordings were made on. No edge is drawn that isn't here. */
  var EDGES = [["frontend", "ad"], ["frontend", "recommendation"], ["frontend", "catalog"], ["frontend", "checkout"],
    ["frontend", "cart"], ["frontend", "currency"], ["frontend", "shipping"], ["recommendation", "catalog"],
    ["checkout", "catalog"], ["checkout", "cart"], ["checkout", "currency"], ["checkout", "shipping"],
    ["checkout", "payment"], ["checkout", "email"], ["cart", "redis"]];
  var NAME = {
    frontend: "frontend", ad: "ads", recommendation: "recommend", checkout: "checkout", cart: "cart",
    catalog: "catalog", currency: "currency", shipping: "shipping", payment: "payment", email: "email", redis: "redis-cart"
  };
  var KEYS = [["redis-cart", "redis"], ["productcatalog", "catalog"], ["recommendation", "recommendation"],
    ["checkout", "checkout"], ["currency", "currency"], ["shipping", "shipping"], ["payment", "payment"],
    ["email", "email"], ["cartservice", "cart"], ["frontend", "frontend"], ["adservice", "ad"]];
  function nodeOf(s) {
    s = String(s || "").toLowerCase();
    for (var i = 0; i < KEYS.length; i++) if (s.indexOf(KEYS[i][0]) >= 0) return KEYS[i][1];
    return null;
  }
  function nodesIn(s) {
    s = String(s || "").toLowerCase();
    var out = [];
    KEYS.forEach(function (k) { if (s.indexOf(k[0]) >= 0 && out.indexOf(k[1]) < 0) out.push(k[1]); });
    return out;
  }

  var WIDE = {
    W: 764, H: 478, nh: 42, w1: 136, w2: 136, w3: 136, c1: 24, c2: 296, c3: 604,
    trunk: 226, laneRec: 468, bus: 500, lanePass: 556, port: 9, step: 9, cham: 9, font: 14, tagFont: 11.5,
    y: { frontend: 215, ad: 62, recommendation: 160, checkout: 284, cart: 430,
      catalog: 52, currency: 128, shipping: 206, payment: 284, email: 362, redis: 430 }
  };
  var TALL = {
    W: 364, H: 484, nh: 34, w1: 84, w2: 96, w3: 98, c1: 3, c2: 128, c3: 263,
    trunk: 108, laneRec: 233, bus: 243, lanePass: 253, port: 7, step: 8, cham: 5, font: 11, tagFont: 9.5,
    y: { frontend: 191, ad: 40, recommendation: 126, checkout: 262, cart: 440,
      catalog: 34, currency: 108, shipping: 184, payment: 262, email: 340, redis: 440 }
  };
  var COL = { frontend: 1, ad: 2, recommendation: 2, checkout: 2, cart: 2, catalog: 3, currency: 3, shipping: 3, payment: 3, email: 3, redis: 3 };

  var svg, pane, spec, P = {}, cam = null, camAnim = 0, selected = null, states = {}, cardEl = null, onSelect = null;

  function box(k) {
    var col = COL[k], x = spec["c" + col], w = spec["w" + col];
    return { x: x, w: w, y: spec.y[k], h: spec.nh };
  }
  function chamfer(pts, c) {
    var d = "M" + pts[0][0] + " " + pts[0][1];
    for (var i = 1; i < pts.length - 1; i++) {
      var a = pts[i - 1], p = pts[i], b = pts[i + 1];
      var d1 = Math.abs(p[0] - a[0]) + Math.abs(p[1] - a[1]), d2 = Math.abs(b[0] - p[0]) + Math.abs(b[1] - p[1]);
      if (!d1 || !d2) continue;
      var cut = Math.min(c, d1 / 2, d2 / 2);
      var ix = p[0] + (a[0] - p[0]) / d1 * cut, iy = p[1] + (a[1] - p[1]) / d1 * cut;
      var ox = p[0] + (b[0] - p[0]) / d2 * cut, oy = p[1] + (b[1] - p[1]) / d2 * cut;
      d += " L" + ix.toFixed(1) + " " + iy.toFixed(1) + " L" + ox.toFixed(1) + " " + oy.toFixed(1);
    }
    var z = pts[pts.length - 1];
    return d + " L" + z[0] + " " + z[1];
  }
  function route(a, b) {
    var A = P[a], B = P[b], s = spec, R = [A.x + A.w, A.y], pts;
    function into(dy) { return [B.x, B.y + (dy || 0)]; }
    function via(x, dy) {
      var t = into(dy);
      return t[1] === A.y ? [R, t] : [R, [x, A.y], [x, t[1]], t];
    }
    if (a === "frontend") {
      if (b === "currency") pts = via(s.trunk, -s.port);
      else if (b === "shipping") pts = via(s.trunk, s.port);
      else if (b === "catalog") {
        var yg = P.currency.y - s.port - s.step, t = into(-s.port);
        pts = [R, [s.trunk, A.y], [s.trunk, yg], [s.lanePass, yg], [s.lanePass, t[1]], t];
      } else pts = via(s.trunk, 0);
    } else if (a === "recommendation") pts = via(s.laneRec, 0);
    else if (a === "checkout" && b === "cart") {
      var cx = A.x + A.w / 2;
      pts = [[cx, A.y + A.h / 2], [cx, B.y - B.h / 2]];
    } else if (a === "checkout") {
      pts = via(s.bus, b === "catalog" || b === "currency" ? s.port : b === "shipping" ? -s.port : 0);
    } else pts = via(s.bus + 20, 0);
    return chamfer(pts, s.cham);
  }

  function el(name, attrs, parent) {
    var n = document.createElementNS(NS, name);
    for (var k in attrs) n.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(n);
    return n;
  }

  function draw() {
    var tall = pane.clientWidth < 560;
    spec = tall ? TALL : WIDE;
    svg.textContent = "";
    svg.classList.toggle("tall", tall);
    Object.keys(COL).forEach(function (k) { P[k] = box(k); });

    var defs = el("defs", {}, svg);
    var pat = el("pattern", { id: "map-dots", width: 22, height: 22, patternUnits: "userSpaceOnUse" }, defs);
    el("circle", { cx: 1, cy: 1, r: 0.8, class: "m-dot" }, pat);
    el("rect", { x: -400, y: -300, width: spec.W + 800, height: spec.H + 600, fill: "url(#map-dots)" }, svg);

    /* three planes: where requests enter, the services, and what they depend on */
    var planes = el("g", { class: "m-planes" }, svg);
    [["entry", 1], ["services", 2], ["dependencies", 3]].forEach(function (c) {
      var x = spec["c" + c[1]] - 12, w = spec["w" + c[1]] + 24;
      el("rect", { x: x, y: 6, width: w, height: spec.H - 12, rx: 10, class: "m-plane" }, planes);
      var t = el("text", { x: x + 12, y: tall ? 17 : 24, class: "m-plane-label" }, planes);
      t.textContent = c[0];
    });

    var ge = el("g", { class: "m-edges" }, svg);
    EDGES.forEach(function (e) {
      el("path", { class: "edge", "data-a": e[0], "data-b": e[1], d: route(e[0], e[1]) }, ge);
    });
    el("g", { class: "m-signals" }, svg);

    var gn = el("g", { class: "m-nodes" }, svg);
    Object.keys(COL).forEach(function (k) {
      var b = P[k], g = el("g", {
        class: "node", "data-k": k, tabindex: 0, role: "button",
        transform: "translate(" + b.x + " " + (b.y - b.h / 2) + ")"
      }, gn);
      el("rect", { class: "n-depth", x: 0, y: 3, width: b.w, height: b.h, rx: 7 }, g);
      el("rect", { class: "n-face", x: 0, y: 0, width: b.w, height: b.h, rx: 7 }, g);
      el("rect", { class: "n-ring", x: 3, y: 3, width: b.w - 6, height: b.h - 6, rx: 4.5 }, g);
      var gs = tall ? 13 : 16;
      el("use", { class: "n-glyph", href: "#g-idle", x: tall ? 7 : 11, y: (b.h - gs) / 2, width: gs, height: gs }, g);
      var t = el("text", { class: "n-label", x: tall ? 25 : 35, y: b.h / 2 + spec.font * 0.35, "font-size": spec.font }, g);
      t.textContent = NAME[k] + " ";
      el("text", { class: "n-tag", x: 2, y: b.h + spec.tagFont + 5, "font-size": spec.tagFont }, g);
    });
    applyStates();
    applySelection();
  }

  /* ---- node and edge states ---- */
  var GLYPH = { idle: "g-idle", down: "g-fault", cause: "g-cause", ok: "g-ok", asked: "g-ask", blocked: "g-block", reverted: "g-undo" };
  var WORD = { idle: "no alert", down: "showing symptoms", cause: "named as the likely cause", ok: "healthy again",
    asked: "handed to a person", blocked: "change blocked", reverted: "fix rolled back" };
  function applyStates() {
    if (!svg) return;
    Array.prototype.forEach.call(svg.querySelectorAll(".node"), function (g) {
      var k = g.getAttribute("data-k"), s = states[k] || { state: "idle" };
      g.setAttribute("class", "node s-" + s.state + (s.down ? " is-down" : "") + (selected === k ? " is-selected" : ""));
      g.querySelector(".n-glyph").setAttribute("href", "#" + (GLYPH[s.state] || "g-idle"));
      g.querySelector(".n-tag").textContent = s.tag || (s.state !== "idle" ? WORD[s.state] || "" : "");
      g.setAttribute("aria-pressed", String(selected === k));
    });
    Array.prototype.forEach.call(svg.querySelectorAll(".edge"), function (e) {
      var a = states[e.getAttribute("data-a")], b = states[e.getAttribute("data-b")];
      /* a call is marked only when the service being called is failing, or both ends are part of the incident */
      var hot = (b && b.down) || (a && a.down && b && b.state !== "idle");
      var ok = !hot && b && b.state === "ok";
      e.classList.toggle("hot", !!hot);
      e.classList.toggle("ok", !!ok);
    });
  }
  function setStates(next) { states = next || {}; applyStates(); placeCard(); }

  function applySelection() {
    if (!svg) return;
    Array.prototype.forEach.call(svg.querySelectorAll(".node"), function (g) {
      var on = g.getAttribute("data-k") === selected;
      g.classList.toggle("is-selected", on);
      g.setAttribute("aria-pressed", String(on));
    });
    Array.prototype.forEach.call(svg.querySelectorAll(".edge"), function (e) {
      e.classList.toggle("lit", !!selected && (e.getAttribute("data-a") === selected || e.getAttribute("data-b") === selected));
    });
    placeCard();
  }
  function select(k, silent) {
    selected = k || null;
    applySelection();
    if (!silent && onSelect) onSelect(selected);
  }

  /* ---- camera: the same drawing, framed tight on the incident or wide on the whole shop ---- */
  function target(focus, inset) {
    var pw = pane.clientWidth, ph = pane.clientHeight;
    inset = inset || { t: 0, r: 0, b: 0, l: 0 };
    var aw = Math.max(40, pw - inset.l - inset.r), ah = Math.max(40, ph - inset.t - inset.b);
    var scale = Math.min(aw / focus.w, ah / focus.h, focus.max || 3);
    var vw = pw / scale, vh = ph / scale;
    var x = focus.x + focus.w / 2 - (inset.l + aw / 2) / scale;
    var y = focus.y + focus.h / 2 - (inset.t + ah / 2) / scale;
    if (focus.clamp) {
      var pad = 26;
      if (vh < spec.H + pad * 2) y = Math.max(-pad - inset.t / scale, Math.min(y, spec.H + pad + inset.b / scale - vh));
    }
    return { x: x, y: y, w: vw, h: vh, scale: scale };
  }
  function setCam(c) {
    cam = c;
    svg.setAttribute("viewBox", c.x.toFixed(2) + " " + c.y.toFixed(2) + " " + c.w.toFixed(2) + " " + c.h.toFixed(2));
    placeCard();
  }
  function frame(focus, inset, animate, ms) {
    var to = target(focus, inset);
    cancelAnimationFrame(camAnim);
    if (!animate || VL.still || !cam) { setCam(to); return; }
    var from = { x: cam.x, y: cam.y, w: cam.w, h: cam.h }, t0 = performance.now();
    ms = ms || 520;
    function ease(t) { return t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2; }
    (function step(now) {
      var t = Math.min(1, (now - t0) / ms), k = ease(t);
      setCam({
        x: from.x + (to.x - from.x) * k, y: from.y + (to.y - from.y) * k,
        w: from.w + (to.w - from.w) * k, h: from.h + (to.h - from.h) * k, scale: pane.clientWidth / (from.w + (to.w - from.w) * k)
      });
      if (t < 1) camAnim = requestAnimationFrame(step);
    })(t0);
  }
  function fullFocus() { return { x: 0, y: 0, w: spec.W, h: spec.H, max: 1.6 }; }
  function incidentFocus(keys) {
    var ks = [];
    (keys || []).forEach(function (k) {
      if (P[k] && ks.indexOf(k) < 0) ks.push(k);
      EDGES.forEach(function (e) { if (e[0] === k && ks.indexOf(e[1]) < 0 && COL[e[1]] === 3 && keys.length === 1) ks.push(e[1]); });
    });
    if (!ks.length) return fullFocus();
    var x0 = 1e9, y0 = 1e9, x1 = -1e9, y1 = -1e9;
    ks.forEach(function (k) {
      var b = P[k];
      x0 = Math.min(x0, b.x); x1 = Math.max(x1, b.x + b.w);
      y0 = Math.min(y0, b.y - b.h / 2); y1 = Math.max(y1, b.y + b.h / 2);
    });
    var mx = spec.w2 * 0.42, my = spec.nh * 2.6;
    var f = { x: x0 - mx, y: y0 - my, w: x1 - x0 + mx * 2, h: y1 - y0 + my * 2, max: 2.1, clamp: true };
    if (f.w > spec.W * 0.9) return fullFocus();
    return f;
  }

  /* ---- a short signal along one recorded connection ---- */
  function signal(a, b, cls, reverse) {
    if (VL.still || !svg) return;
    var e = svg.querySelector('.edge[data-a="' + a + '"][data-b="' + b + '"]');
    if (!e) return;
    var len = e.getTotalLength(), seg = Math.min(46, len * 0.4);
    var p = el("path", { class: "signal " + (cls || ""), d: e.getAttribute("d") }, svg.querySelector(".m-signals"));
    p.style.strokeDasharray = seg + " " + (len + seg);
    var from = reverse ? -len : seg, to = reverse ? seg : -len;
    var an = p.animate([{ strokeDashoffset: from, opacity: 1 }, { strokeDashoffset: to, opacity: 1 }],
      { duration: Math.max(380, Math.min(900, len * 2.2)), easing: VL.EASE_MOVE });
    an.onfinish = an.oncancel = function () { p.remove(); };
  }
  function edgesOf(k) { return EDGES.filter(function (e) { return e[0] === k || e[1] === k; }); }

  /* ---- the card that ties a service to its evidence ---- */
  function placeCard() {
    if (!cardEl || !cam) return;
    var k = cardEl.getAttribute("data-k"), b = P[k];
    if (!k || !b || cardEl.hidden) return;
    var s = pane.clientWidth / cam.w;
    var nx = (b.x - cam.x) * s, ny = (b.y - b.h / 2 - cam.y) * s, nw = b.w * s;
    var cw = cardEl.offsetWidth, ch = cardEl.offsetHeight, pw = pane.clientWidth;
    var left = Math.max(10, Math.min(nx + nw / 2 - cw / 2, pw - cw - 10));
    var top = ny - ch - 14, below = false;
    if (top < 50) { top = ny + b.h * s + 26; below = true; }
    cardEl.style.transform = "translate(" + Math.round(left) + "px," + Math.round(top) + "px)";
    cardEl.classList.toggle("below", below);
    cardEl.style.setProperty("--stem", Math.round(nx + nw / 2 - left) + "px");
  }
  function card(k, html) {
    if (!cardEl) return;
    if (!k) { cardEl.hidden = true; cardEl.removeAttribute("data-k"); return; }
    cardEl.setAttribute("data-k", k);
    cardEl.innerHTML = html;
    cardEl.hidden = false;
    placeCard();
  }

  function init(opts) {
    svg = opts.svg; pane = opts.pane; cardEl = opts.card; onSelect = opts.onSelect;
    draw();
    svg.addEventListener("click", function (e) {
      var g = e.target.closest ? e.target.closest(".node") : null;
      select(g ? (g.getAttribute("data-k") === selected ? null : g.getAttribute("data-k")) : null);
    });
    svg.addEventListener("keydown", function (e) {
      var g = e.target.closest ? e.target.closest(".node") : null;
      if (!g) return;
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); select(g.getAttribute("data-k") === selected ? null : g.getAttribute("data-k")); }
      if (e.key === "Escape" && selected) { e.stopPropagation(); select(null); }
    });
  }
  function isTall() { return spec === TALL; }
  function needsRedraw() { return (pane.clientWidth < 560) !== (spec === TALL); }

  VL.map = {
    init: init, draw: draw, setStates: setStates, select: select, selected: function () { return selected; },
    frame: frame, fullFocus: fullFocus, incidentFocus: incidentFocus, signal: signal, edgesOf: edgesOf,
    nodeOf: nodeOf, nodesIn: nodesIn, NAME: NAME, EDGES: EDGES, card: card, isTall: isTall, needsRedraw: needsRedraw,
    cam: function () { return cam; }
  };
})();
