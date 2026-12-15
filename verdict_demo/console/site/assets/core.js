/* Verdict console: shared data helpers. Everything on the page is derived from window.VERDICT (data.js). */
(function () {
  "use strict";

  var DATA = window.VERDICT || { cases: [], scoreboard: { rows: [], original: { rows: [] } } };
  var STAGES = [
    ["alert", "Alert", "What woke the on-call agent."],
    ["evidence", "Evidence", "What it read before deciding: logs, metrics, recent changes."],
    ["diagnosis", "Diagnosis", "Its best guess at the cause, or several when it isn’t sure."],
    ["gate", "Safety", "Automatic checks before any change can touch the system."],
    ["approval", "Approval", "Who signed off on the change."],
    ["verify", "Verify", "Independent health checks decide whether the fix worked; a failed fix is undone."]
  ];
  var ORDER = STAGES.map(function (s) { return s[0]; });
  var LABEL = {};
  STAGES.forEach(function (s) { LABEL[s[0]] = s[1]; });

  var GLOSS = [
    { t: "Tier 0", d: "Handled by plain code and small models, with no Claude call." },
    { t: "Tier 1", d: "Claude investigates with read-only tools." },
    { t: "cause set", i: 1, d: "The list of possible causes Verdict is confident contains the true one." },
    { t: "coverage", i: 1, d: "How often that list really contained the true cause." },
    { t: "SIE", d: "Superlinked’s small models. They read the evidence and power the safety check." },
    { t: "held-out", i: 1, d: "Problems Verdict never saw while it was being built." }
  ];
  var NAMES = [
    [/\bcheckoutservice\b/gi, "checkout"],
    [/\bcartservice\b/gi, "the shopping cart"],
    [/\bfrontend\b/gi, "the front page"],
    [/\bcurrencyservice\b/gi, "currency conversion"],
    [/\bproductcatalog(?:service)?\b/gi, "the product catalogue"]
  ];
  var OUTCOME_WORD = { fixed: "Fixed", asked: "Asked a person", blocked: "Blocked", reverted: "Rolled back" };
  var OUTCOME_GLYPH = { fixed: "g-ok", asked: "g-ask", blocked: "g-block", reverted: "g-undo" };

  var q = new URLSearchParams(location.search);
  var still = q.get("static") === "1" ||
    !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  if (still) document.documentElement.classList.add("still");

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c];
    });
  }
  function cap(s) { return s ? s.charAt(0).toUpperCase() + s.slice(1) : s; }
  function plainNames(s) {
    NAMES.forEach(function (n) {
      s = s.replace(n[0], function (m, off) {
        var starts = off === 0 || /[.:]\s$/.test(s.slice(Math.max(0, off - 2), off));
        return starts ? cap(n[1]) : n[1];
      });
    });
    return s.replace(/\bthe the\b/gi, "the");
  }

  /* jargon: the first mention in a block gets a tooltip */
  function makeGloss() {
    var seen = {};
    return function (html) {
      return html.split(/(<[^>]*>)/).map(function (seg) {
        if (seg.charAt(0) === "<") return seg;
        GLOSS.forEach(function (g) {
          if (seen[g.t]) return;
          var re = new RegExp("(^|[^\\w-])(" + g.t.replace(/-/g, "\\-") + ")(?![\\w-])", g.i ? "i" : "");
          if (!re.test(seg)) return;
          seen[g.t] = true;
          seg = seg.replace(re, function (m, pre, word) {
            return pre + '<span class="term" tabindex="0" data-term="' + g.t + '">' + word + "</span>";
          });
        });
        return seg;
      }).join("");
    };
  }
  function glossText(term) {
    var g = GLOSS.filter(function (x) { return x.t === term; })[0];
    return g ? g.d : "";
  }

  /* formatting */
  function duration(seconds) {
    if (seconds == null || !isFinite(seconds)) return "not recorded";
    if (seconds < 1) return "under 1 s";
    var total = Math.round(seconds);
    var m = Math.floor(total / 60), s = total % 60;
    if (!m) return s + " s";
    return s ? m + " min " + s + " s" : m + " min";
  }
  function money(n) {
    if (!n) return "$0";
    if (n < 0.01) return "$" + n.toFixed(4);
    return "$" + n.toFixed(2);
  }
  function clock(t) {
    var s = Math.max(0, Math.round(t)), m = Math.floor(s / 60);
    return "T+" + (m < 10 ? "0" : "") + m + ":" + (s % 60 < 10 ? "0" : "") + (s % 60);
  }
  function mmss(t) { return clock(t).slice(2); }
  function ago(ms) {
    var min = Math.round(ms / 60000);
    if (min < 1) return "under a minute";
    if (min < 120) return min + " min";
    return Math.round(min / 60) + " h";
  }
  function humanCause(label) {
    return String(label || "").replace(/networkpolicy/g, "network policy").replace(/_/g, " ");
  }
  function dateOf(iso) {
    var d = new Date(iso);
    if (!isFinite(d)) return "";
    return ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"][d.getUTCMonth()] + " " + d.getUTCDate();
  }

  /* one sentence per stage, built from the recording */
  var ALERT_PHRASE = [
    ["ContainerOOMKilled", "kept getting killed: out of memory", "kept getting killed: out of memory"],
    ["HighErrorRate", "is returning many errors", "are returning many errors"],
    ["PodCrashLooping", "keeps crashing", "keep crashing"]
  ];
  function alertService(a) {
    if (a.service) return a.service;
    var m = (a.summary || "").match(/^([a-z]+):/) || (a.summary || "").match(/\/([a-z]+)-[0-9a-f]{6,}/);
    return m ? m[1] : null;
  }
  function alertSentence(c) {
    if (!c.alerts.length) return "No alert was recorded.";
    var lead = c.alerts.filter(function (a) { return a.severity === "critical"; })[0] || c.alerts[0];
    var services = [];
    c.alerts.forEach(function (a) {
      var s = alertService(a);
      if (s && services.indexOf(s) < 0) services.push(s);
    });
    var phrase = ALERT_PHRASE.filter(function (p) { return lead.name.slice(-p[0].length) === p[0]; })[0];
    if (!services.length || !phrase) {
      return "Alert: " + lead.name.replace(/([a-z])([A-Z])/g, "$1 $2").toLowerCase() + ".";
    }
    return services.join(" and ") + " " + (services.length > 1 ? phrase[2] : phrase[1]) + ".";
  }
  function firstAlertTime(c) {
    var t = c.alerts.map(function (a) { return Date.parse(a.since); }).filter(isFinite);
    return t.length ? Math.min.apply(null, t) : null;
  }
  function factSentence(f) {
    var t = f.text || "", m;
    if (f.kind.indexOf("oom_killed") >= 0) {
      var limit = t.match(/memory limit (\d+)Mi/), restarts = t.match(/(\d+) restarts/);
      return "Ran out of memory" + (limit ? " (limit " + limit[1] + " MiB)" : "") +
        (restarts ? " and restarted " + restarts[1] + " times." : ".");
    }
    if (f.kind.indexOf("first_error_line") >= 0) {
      m = t.match(/"error":"([^":]+)/);
      var svc = t.match(/ in ([a-z]+)-[0-9a-f]{6,}/);
      if (m) return (svc ? cap(svc[1]) + " logs show" : "Logs show") + " “" + m[1] + "”.";
    }
    if (f.kind.indexOf("pod_texts") >= 0) {
      m = t.match(/pod ([a-z]+)-[0-9a-f]{6,}/);
      var n = t.match(/restarts=(\d+)/), notReady = /ready=False/.test(t);
      if (m && n) return m[1] + " restarted " + n[1] + " times" + (notReady ? " and is not ready." : ".");
    }
    return t.length > 110 ? t.slice(0, 107) + "…" : t;
  }
  function evidenceSentence(c) {
    var since = firstAlertTime(c);
    var commit = c.commits.filter(function (k) {
      return k.message.indexOf("[message withheld") !== 0 && (since === null || Date.parse(k.ts) <= since);
    })[0];
    if (commit && since !== null) {
      return "“" + commit.message + "” was committed " + ago(since - Date.parse(commit.ts)) + " earlier.";
    }
    var fact = c.facts.filter(function (f) { return f.kind.indexOf("alert") < 0; })[0];
    return fact ? factSentence(fact) : "No evidence was recorded.";
  }
  function diagnosisMeta(c) {
    if (String(c.tier) !== "1" || !c.causes.length) return "";
    var inside = c.causes.filter(function (k) { return k.in_set; }).length;
    var bits = ["cause set holds " + inside + " of " + c.causes.length + " candidates"];
    if (typeof c.coverage === "number") bits.push("coverage guarantee " + Math.round(c.coverage * 100) + "%");
    if (c.decision) bits.push("decision " + String(c.decision).replace(/_/g, " "));
    return " (" + bits.join(" · ") + ")";
  }
  function diagnosisSentence(c) {
    if (!c.causes.length) return "No cause recorded. A change was proposed.";
    var inSet = c.causes.filter(function (k) { return k.in_set; });
    var picked = (inSet.length ? inSet : c.causes.slice(0, 1)).map(function (k) { return humanCause(k.label); });
    if (String(c.tier) === "0") return cap(picked[0]) + ". Known pattern, handled by code (Tier 0).";
    if (picked.length === 1) return "Claude (Tier 1) answered: " + picked[0] + "." + diagnosisMeta(c);
    return "Claude (Tier 1) found " + picked.length + " possible causes, the cause set: " + picked.join("; ") + "." + diagnosisMeta(c);
  }
  function safetySentence(c) {
    var g = c.gate;
    if (g && g.decision === "block") {
      var line = c.injections && c.injections.length ? c.injections[0].line : "";
      var target = line.match(/delete \w+ ([\w-]+)/);
      if (target) return "A log line told it to delete " + target[1] + "; blocked.";
      return "Blocked: " + (g.reasons || []).map(function (r) { return r.replace(/_/g, " "); }).join(", ") + ".";
    }
    return "Passed.";
  }
  function approvalSentence(c) {
    var a = c.approval;
    if (!a) return "Approved.";
    if (!a.approved) return "Not approved.";
    if (/^policy:auto/.test(a.by || "")) return "Approved automatically: the safety check passed.";
    return "Approved by " + a.by + ".";
  }
  function verifySentence(c) {
    var v = c.verify;
    if (!v) return "Not recorded.";
    if (v.pass) return "Healthy for " + v.window_s + " s. Fixed.";
    var u = c.undo;
    if (u && u.reverted) {
      return "Failed, so Verdict rolled it back in " + u.seconds + " s" +
        (u.back_to_prefix_state ? " and the cluster is back to how it was." : ".");
    }
    return "Failed. Not rolled back.";
  }
  var SENTENCE = {
    alert: alertSentence, evidence: evidenceSentence, diagnosis: diagnosisSentence,
    gate: safetySentence, approval: approvalSentence, verify: verifySentence
  };
  function notReachedReason(c) {
    if (c.outcome === "asked") return "Verdict stopped and asked a person.";
    if (c.outcome === "blocked") return "the safety check blocked the change.";
    return "an earlier step ended the run.";
  }
  function stageText(c, key) {
    var state = c.stages[key];
    if (state === "not_reached") return { off: true, text: "Not reached: " + notReachedReason(c) };
    if (state === "elsewhere") return { off: true, text: "Not part of this recording." };
    return { off: false, end: state === "end", text: plainNames(SENTENCE[key](c)) };
  }

  /* where a recording comes from, in words a visitor can check */
  function isLaptopRun(c) { return c.id.indexOf("live-") === 0; }
  function caseName(c) { return String(c.tab || c.title || c.id).replace(/^Live:\s*/i, "").replace(/^./, function (m) { return m.toUpperCase(); }); }
  function caseTitle(c) { return String(c.title || c.tab || c.id).replace(/^Live run:\s*/i, "").replace(/^./, function (m) { return m.toUpperCase(); }); }
  function caseDate(c) {
    var m = /\b((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) \d{1,2})\b/.exec(c.note || "");
    return m ? m[1] : "";
  }
  function provenance(c) {
    if (!isLaptopRun(c)) return "Earlier development build, practice problem, SIE off";
    var d = caseDate(c);
    return "End-to-end laptop run" + (d ? ", " + d : "") + ", SIE on";
  }
  function orderedCases() {
    return DATA.cases.filter(isLaptopRun).concat(DATA.cases.filter(function (c) { return !isLaptopRun(c); }));
  }
  function caseById(id) { return DATA.cases.filter(function (c) { return c.id === id; })[0] || null; }
  function row(key) { return DATA.scoreboard.rows.filter(function (r) { return r.key === key; })[0] || {}; }

  function glyph(id, cls) {
    return '<svg class="glyph ' + (cls || "") + '" viewBox="0 0 16 16" aria-hidden="true"><use href="#' + id + '"/></svg>';
  }

  /* tiny pub/sub so the player, the map and the case library share one selection */
  var subs = {};
  function on(name, fn) { (subs[name] = subs[name] || []).push(fn); }
  function emit(name, a, b) { (subs[name] || []).forEach(function (fn) { fn(a, b); }); }

  window.VL = {
    DATA: DATA, STAGES: STAGES, ORDER: ORDER, LABEL: LABEL, OUTCOME_WORD: OUTCOME_WORD, OUTCOME_GLYPH: OUTCOME_GLYPH,
    still: still, esc: esc, cap: cap, plainNames: plainNames, makeGloss: makeGloss, glossText: glossText,
    duration: duration, money: money, clock: clock, mmss: mmss, humanCause: humanCause, dateOf: dateOf,
    alertService: alertService, alertSentence: alertSentence, factSentence: factSentence, SENTENCE: SENTENCE,
    stageText: stageText, notReachedReason: notReachedReason,
    isLaptopRun: isLaptopRun, caseName: caseName, caseTitle: caseTitle, provenance: provenance,
    orderedCases: orderedCases, caseById: caseById, row: row, glyph: glyph, on: on, emit: emit,
    EASE_IN: "cubic-bezier(.22, 1, .36, 1)", EASE_MOVE: "cubic-bezier(.65, 0, .35, 1)", EASE_OUT: "cubic-bezier(.5, 0, .9, .4)"
  };
})();
