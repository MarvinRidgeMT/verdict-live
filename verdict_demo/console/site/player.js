/* Verdict Console: the parts of the "Watch it work" player that don't touch the page.
   Shared by the replay of recorded runs and the live view (/live), and loaded by node for
   tests (verdict_demo/console/tests/player.test.js). No DOM here. */
(function (root, make) {
  var api = make();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.VerdictPlayer = api;
})(this, function () {
  "use strict";

  var ORDER = ["alert", "evidence", "diagnosis", "gate", "approval", "verify"];

  /* the demo shop's services: x, y and a short label */
  var NODES = {
    frontend: [270, 34, "frontend"],
    ad: [58, 128, "ads"], recommendation: [164, 128, "recommend"], catalog: [270, 128, "catalog"],
    checkout: [376, 128, "checkout"], cart: [482, 128, "cart"],
    currency: [64, 228, "currency"], shipping: [170, 228, "shipping"], payment: [276, 228, "payment"],
    email: [382, 228, "email"], redis: [482, 228, "redis-cart"]
  };
  /* narrow screens: the same shop, three services to a row, so labels stay readable */
  var NARROW = {
    frontend: [170, 30], ad: [58, 98], recommendation: [170, 98], catalog: [282, 98],
    checkout: [58, 166], currency: [170, 166], cart: [282, 166],
    shipping: [58, 234], payment: [170, 234], redis: [282, 234], email: [170, 296]
  };
  var EDGES = [["frontend", "ad"], ["frontend", "recommendation"], ["frontend", "catalog"], ["frontend", "checkout"],
    ["frontend", "cart"], ["frontend", "currency"], ["frontend", "shipping"], ["recommendation", "catalog"],
    ["checkout", "catalog"], ["checkout", "cart"], ["checkout", "currency"], ["checkout", "shipping"],
    ["checkout", "payment"], ["checkout", "email"], ["cart", "redis"]];
  var KEYS = [["redis-cart", "redis"], ["productcatalog", "catalog"], ["recommendation", "recommendation"],
    ["checkout", "checkout"], ["currency", "currency"], ["shipping", "shipping"], ["payment", "payment"],
    ["email", "email"], ["cartservice", "cart"], ["frontend", "frontend"], ["adservice", "ad"]];

  function nodeOf(s) {
    s = String(s || "").toLowerCase();
    for (var i = 0; i < KEYS.length; i++) if (s.indexOf(KEYS[i][0]) >= 0) return KEYS[i][1];
    return null;
  }
  function addTo(list, k) { if (k && list.indexOf(k) < 0) list.push(k); }

  function alertService(a) {
    if (a.service) return a.service;
    var m = (a.summary || "").match(/^([a-z]+):/) || (a.summary || "").match(/\/([a-z]+)-[0-9a-f]{6,}/);
    return m ? m[1] : null;
  }
  function symptomTag(c) {
    var n = (c.alerts[0] || {}).name || "";
    if (/OOM/.test(n)) return "out of memory";
    if (/Crash/.test(n)) return "crashing";
    if (/Error/.test(n)) return "errors";
    return "alert";
  }
  /* which services break, which are named as the cause, and what happens to them at the end */
  function model(c) {
    var down = [], cause = [], target = [];
    c.alerts.forEach(function (a) { addTo(down, nodeOf(alertService(a) || a.summary)); });
    c.causes.forEach(function (k) { if (k.in_set) { addTo(cause, nodeOf(k.target)); } });
    (c.injections || []).forEach(function (j) { var m = (j.line || "").match(/service=([\w-]+)/); if (m) { addTo(down, nodeOf(m[1])); addTo(target, nodeOf(m[1])); } });
    if (c.undo && c.undo.objects) c.undo.objects.forEach(function (o) { addTo(down, nodeOf(o)); addTo(target, nodeOf(o)); });
    (c.targets || []).forEach(function (o) { addTo(target, nodeOf(o)); });
    cause.forEach(function (k) { addTo(down, k); });
    return { down: down, cause: cause, target: target };
  }

  /* lines the player never shows (finding 52): report writing, and the harness clearing up */
  function hidden(l) {
    return /^report\./.test(l.who) || (l.stage === "harness" && /restores/i.test(l.summary));
  }
  function stageOf(l) {
    if (/^sie\.guard/.test(l.who) || /^gate/.test(l.who)) return "gate";
    if (l.stage === "outcome" || l.stage === "harness") return null;
    return ORDER.indexOf(l.stage) >= 0 ? l.stage : null;
  }
  /* Run-log rows -> player events. `st` carries what was already emitted, so the live view can
     feed rows in as they arrive; the alert event goes in front of the first non-harness row
     once the case knows its alerts. */
  function eventsFrom(c, rows, st) {
    var ev = [];
    rows.forEach(function (l) {
      if (hidden(l)) return;
      st.lastT = l.t;
      if (l.stage === "harness") {
        if (!st.harness) { st.harness = true; ev.push({ t: l.t, l: l, stage: null }); }
        return;
      }
      if (!st.alerted && c.alerts.length && c.stages.alert !== "elsewhere") {
        st.alerted = true;
        ev.push({ t: l.t, stage: "alert", alert: true });
      }
      ev.push({ t: l.t, l: l, stage: stageOf(l) });
    });
    return ev;
  }
  /* the whole recorded run, with the end event */
  function events(c) {
    var log = c.log.filter(function (l) { return !hidden(l); });
    var inject = log.filter(function (l) { return l.stage === "harness"; })[0];
    var rest = log.filter(function (l) { return l.stage !== "harness"; });
    var ev = eventsFrom(c, (inject ? [inject] : []).concat(rest), {});
    ev.push({ t: ev.length ? ev[ev.length - 1].t : 0, end: true });
    return ev;
  }
  /* one /api/live run -> the events not yet shown; st = { next, ... } per card */
  function feed(st, run) {
    if (st.next === undefined) st.next = 0;
    var ev = [];
    if (run.from <= st.next && run.next > st.next) {
      ev = eventsFrom(run.case, run.lines.slice(st.next - run.from), st);
      st.next = run.next;
    }
    if (run.status !== "running" && !st.ended && st.next >= run.total) {
      st.ended = true;
      ev.push({ t: st.lastT || 0, end: true });
    }
    return ev;
  }
  /* the query string that asks the server for each run's lines from where this page got to */
  function offsets(cards) {
    return Object.keys(cards).map(function (id) { return id + ":" + (cards[id].next || 0); }).join(",");
  }

  function pause(dt) { return Math.min(2.4, 0.16 + 0.5 * Math.log(1 + Math.max(0, dt)) / Math.LN10); }
  function clock(t) {
    var s = Math.max(0, Math.round(t)), m = Math.floor(s / 60);
    return "T+" + (m < 10 ? "0" : "") + m + ":" + (s % 60 < 10 ? "0" : "") + (s % 60);
  }
  /* small-model calls cost fractions of a cent: show enough digits to see them */
  function costText(n) {
    n = Number(n) || 0;
    if (!n) return "$0";
    if (n >= 0.01) return "$" + n.toFixed(2);
    if (n < 0.000001) return "<$0.000001";
    return "$" + n.toFixed(6).replace(/0+$/, "");
  }
  /* the tail of one log line: tokens, and for SIE calls the time and cost */
  function callText(l) {
    var bits = [];
    if (l.tokens) bits.push(l.tokens + " tok");
    if (/^sie\./.test(l.who || "")) {
      if (typeof l.ms === "number") bits.push(l.ms >= 1000 ? (l.ms / 1000).toFixed(1) + " s" : l.ms + " ms");
      bits.push(costText(l.cost));
    }
    return bits.length ? " · " + bits.join(" · ") : "";
  }

  return {
    ORDER: ORDER, NODES: NODES, NARROW: NARROW, EDGES: EDGES,
    nodeOf: nodeOf, alertService: alertService, symptomTag: symptomTag, model: model,
    hidden: hidden, stageOf: stageOf, eventsFrom: eventsFrom, events: events, feed: feed, offsets: offsets,
    pause: pause, clock: clock, costText: costText, callText: callText
  };
});
