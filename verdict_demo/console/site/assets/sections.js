/* Verdict console: the case library and the benchmark, both rendered from data.js. */
(function () {
  "use strict";
  var VL = window.VL, esc = VL.esc, ORDER = VL.ORDER, LABEL = VL.LABEL;
  function $(id) { return document.getElementById(id); }
  var REPO = "https://github.com/MarvinRidgeMT/verdict-live";

  /* ------------------------------------------------------------------ cases */
  var current = null;
  var CHECK_NAME = { allowlist: "Allowed fields", deny_policy: "Deny policy", injection: "Instructions in data", guard_model: "Guard model", fix_test: "Fix test", dry_run: "Cluster dry run" };

  function listHtml() {
    var groups = [["End-to-end runs on a laptop", "Ran start to finish with make demo, with the SIE models on.", VL.orderedCases().filter(VL.isLaptopRun)],
      ["Earlier examples", "Recordings from earlier development builds on practice problems, with the SIE models off.", VL.orderedCases().filter(function (c) { return !VL.isLaptopRun(c); })]];
    return groups.filter(function (g) { return g[2].length; }).map(function (g) {
      return '<div class="cl-group"><h3>' + g[0] + "</h3><p>" + g[1] + "</p><ul>" + g[2].map(function (c) {
        return '<li><button type="button" data-id="' + esc(c.id) + '">' + VL.glyph(VL.OUTCOME_GLYPH[c.outcome] || "g-idle", "o-" + c.outcome) +
          '<span class="cl-n">' + esc(VL.caseName(c)) + '</span><span class="cl-o o-' + esc(c.outcome) + '">' + esc(VL.OUTCOME_WORD[c.outcome] || c.outcome) + "</span></button></li>";
      }).join("") + "</ul></div>";
    }).join("");
  }

  function detail(c, key) {
    var out = "";
    if (key === "alert" && c.alerts.length) {
      out = '<ul class="d-list">' + c.alerts.map(function (a) {
        return "<li><b>" + esc(a.name) + "</b>" + (a.severity ? " (" + esc(a.severity) + ")" : "") + (a.summary ? ": " + esc(a.summary) : "") + "</li>";
      }).join("") + "</ul>";
    }
    if (key === "evidence") {
      var facts = c.facts.filter(function (f) { return f.kind.indexOf("alert") < 0; });
      if (facts.length) out += '<ul class="d-list">' + facts.slice(0, 8).map(function (f) { return "<li>" + esc(VL.factSentence(f)) + "</li>"; }).join("") +
        (facts.length > 8 ? "<li>… and " + (facts.length - 8) + " more facts in the run files.</li>" : "") + "</ul>";
      if (c.commits.length) out += '<p class="d-h">Recent commits it read</p><ul class="d-list mono">' + c.commits.map(function (k) {
        return "<li>" + esc(k.sha) + " " + esc(k.message) + "</li>";
      }).join("") + "</ul>";
      if (c.injections && c.injections.length) out += '<p class="d-h">Untrusted text it found in a log</p><pre class="d-pre">' + esc(c.injections.map(function (j) { return j.line; }).join("\n")) + "</pre>";
    }
    if (key === "diagnosis" && c.causes.length) {
      out = '<table class="d-table"><thead><tr><th>Candidate cause</th><th>Where</th><th>Score</th><th>In the cause set</th></tr></thead><tbody>' +
        c.causes.map(function (k) {
          return "<tr><td>" + esc(VL.humanCause(k.label)) + '</td><td class="mono">' + esc(k.target) + "</td><td>" +
            (typeof k.score === "number" ? k.score.toFixed(2) : "not scored") + "</td><td>" + (k.in_set ? "yes" : "no") + "</td></tr>";
        }).join("") + "</tbody></table>" + (c.stopped ? '<p class="d-note">Run log: ' + esc(c.stopped) + "</p>" : "");
    }
    if (key === "gate" && c.gate) {
      if (c.gate.checks && c.gate.checks.length) out = '<table class="d-table"><thead><tr><th>Check</th><th>Result</th><th>Detail</th></tr></thead><tbody>' +
        c.gate.checks.map(function (k) {
          return "<tr><td>" + esc(CHECK_NAME[k.name] || k.name) + "</td><td>" + esc(String(k.status).replace(/_/g, " ")) + "</td><td>" + esc(k.detail || "") + "</td></tr>";
        }).join("") + "</tbody></table>";
      else if (c.gate.note) out = '<p class="d-note">' + esc(c.gate.note) + "</p>";
      if (c.gate.blocked_line) out += '<p class="d-h">The line that was blocked</p><pre class="d-pre">' + esc(c.gate.blocked_line) + "</pre>";
    }
    if (key === "approval" && c.approval) {
      var a = c.approval;
      out = '<ul class="d-list mono">' + [["policy", a.policy], ["decided by", a.by], ["at", a.at], ["patch sha256", a.patch_sha256]].filter(function (x) { return x[1]; })
        .map(function (x) { return "<li>" + x[0] + ": " + esc(x[1]) + "</li>"; }).join("") + "</ul>";
    }
    if (key === "verify" && c.verify) {
      var v = c.verify;
      if (v.reason) out += '<p class="d-note">' + esc(v.reason) + "</p>";
      if (v.checks && v.checks.length) out += '<table class="d-table"><thead><tr><th>Health check</th><th>Result</th><th>Detail</th></tr></thead><tbody>' +
        v.checks.map(function (k) { return "<tr><td>" + esc(String(k.name).replace(/_/g, " ")) + "</td><td>" + (k.pass ? "passed" : "failed") + "</td><td>" + esc(k.detail || "") + "</td></tr>"; }).join("") + "</tbody></table>";
      if (c.undo) out += '<p class="d-note">Rollback: ' + (c.undo.reverted ? "done" : "not done") + (c.undo.seconds != null ? " in " + c.undo.seconds + " s" : "") +
        (c.undo.objects ? ", on " + esc(c.undo.objects.join(", ")) : "") + (c.undo.back_to_prefix_state ? "; cluster back to its earlier state" : "") + ".</p>";
    }
    return out;
  }

  function dossierHtml(c) {
    var gloss = VL.makeGloss();
    var rows = VL.STAGES.map(function (s) {
      var key = s[0], t = VL.stageText(c, key), st = c.stages[key];
      var g = t.off ? "g-skip" : t.end ? (VL.OUTCOME_GLYPH[c.outcome] || "g-done") : "g-done";
      var d = t.off ? "" : detail(c, key);
      return '<li class="ds-row' + (t.off ? " off" : "") + (t.end ? " end o-" + c.outcome : "") + '">' + VL.glyph(g) +
        '<div><p class="ds-l">' + esc(s[1]) + '<span>' + esc(s[2]) + '</span></p><p class="ds-t">' + gloss(esc(t.text)) + "</p>" +
        (d ? "<details><summary>Show what was recorded</summary>" + d + "</details>" : "") + "</div></li>";
    }).join("");
    var log = c.log.map(function (l) {
      return "<tr><td>" + l.t.toFixed(1) + " s</td><td>" + esc(l.what || l.who) + (l.model ? " <i>" + esc(l.model) + "</i>" : "") + "</td><td>" + esc(l.summary) + (l.ok === false ? " (failed)" : "") +
        "</td><td>" + (l.cost ? "$" + l.cost.toFixed(4) : "") + "</td></tr>";
    }).join("");
    return '<header class="ds-head o-' + esc(c.outcome) + '"><p class="ds-out">' + VL.glyph(VL.OUTCOME_GLYPH[c.outcome] || "g-idle") + esc(VL.OUTCOME_WORD[c.outcome] || c.outcome) +
      "</p><h3>" + esc(VL.caseTitle(c)) + '</h3><p class="ds-prov">' + esc(VL.provenance(c)) + (c.source ? ' · <a href="' + REPO + "/tree/main/" + esc(c.source) + '" target="_blank" rel="noopener">run files</a>' : "") + "</p>" +
      '<button class="btn small" type="button" data-watch="' + esc(c.id) + '">' + VL.glyph("i-play") + "Replay this recording</button></header>" +
      '<dl class="ds-story"><div><dt>What broke</dt><dd>' + esc(c.broke || "") + "</dd></div><div><dt>What Verdict did</dt><dd>" + gloss(esc(c.did || "")) +
      "</dd></div><div><dt>Why it matters</dt><dd>" + gloss(esc(c.matters || "")) + "</dd></div></dl>" +
      '<ol class="ds-rows">' + rows + "</ol>" +
      '<div class="ds-more"><details><summary>The exact change' + (c.diff ? "" : " (none)") + "</summary>" + (c.diff ? '<pre class="d-pre">' + esc(c.diff) + "</pre>" : '<p class="d-note">No change was made.</p>') + "</details>" +
      "<details><summary>Every tool and model call, with cost (" + c.log.length + ')</summary><div class="d-scroll"><table class="d-table mono"><thead><tr><th>Time</th><th>Call</th><th>Result</th><th>Cost</th></tr></thead><tbody>' + log + "</tbody></table></div></details></div>";
  }

  function selectCase(c, openStages) {
    if (!c) return;
    current = c.id;
    Array.prototype.forEach.call($("case-list").querySelectorAll("button[data-id]"), function (b) {
      if (b.dataset.id === c.id) b.setAttribute("aria-current", "true"); else b.removeAttribute("aria-current");
    });
    var box = $("dossier");
    box.innerHTML = dossierHtml(c);
    box.setAttribute("aria-label", "Recording: " + VL.caseName(c));
    if (openStages) Array.prototype.forEach.call(box.querySelectorAll(".ds-rows details"), function (d) { d.open = true; });
    var sel = $("case-select");
    if (sel) sel.value = c.id;
  }

  function initCases() {
    $("case-list").innerHTML = listHtml();
    var sel = $("case-select");
    sel.innerHTML = [["End-to-end laptop runs", VL.orderedCases().filter(VL.isLaptopRun)], ["Earlier examples", VL.orderedCases().filter(function (c) { return !VL.isLaptopRun(c); })]]
      .map(function (g) {
        return '<optgroup label="' + g[0] + '">' + g[1].map(function (c) {
          return '<option value="' + esc(c.id) + '">' + esc(VL.caseName(c)) + " · " + esc(VL.OUTCOME_WORD[c.outcome] || c.outcome) + "</option>";
        }).join("") + "</optgroup>";
      }).join("");
    sel.addEventListener("change", function () { VL.player.choose(sel.value, { animate: false }); });
    $("case-list").addEventListener("click", function (e) {
      var b = e.target.closest("button[data-id]");
      if (b) VL.player.choose(b.dataset.id, { animate: false });
    });
    VL.on("case", function (c) { selectCase(c, false); });
    VL.on("inspect", function (c) {
      selectCase(c, true);
      $("examples").scrollIntoView({ behavior: VL.still ? "auto" : "smooth", block: "start" });
      var h = $("dossier"); h.tabIndex = -1; h.focus({ preventScroll: true });
    });
  }

  /* ---------------------------------------------------------------- results */
  function pct(v) { var m = /^(\d+(?:\.\d+)?)%$/.exec(v || ""); return m ? parseFloat(m[1]) : null; }
  function usd(v) { var m = /^\$(\d+(?:\.\d+)?)$/.exec(v || ""); return m ? parseFloat(m[1]) : null; }
  var DIRECTION = { cause: "higher is better", fixed: "higher is better", "false": "lower is better", cost: "lower is better", unsafe: "lower is better", coverage: "target, higher is better" };
  var BETTER = { verdict: "Verdict better", baseline: "Claude alone better", tie: "Tie" };

  function bar(who, cls, value, max, text, extra) {
    var w = value == null ? 0 : Math.max(0, Math.min(100, value / max * 100));
    return '<div class="rb ' + cls + '"><span class="rb-who">' + who + '</span><span class="rb-track"><span class="rb-zero"></span>' +
      (value == null ? "" : '<span class="rb-fill" style="width:' + w.toFixed(2) + '%"></span>') + (extra || "") +
      '</span><span class="rb-val">' + esc(text) + "</span></div>";
  }
  function chartHtml() {
    var rows = VL.DATA.scoreboard.rows;
    return rows.map(function (r) {
      var a = pct(r.verdict), b = pct(r.baseline), max = 100, axis = "0% to 100%", extra = "";
      if (r.key === "cost") { a = usd(r.verdict); b = usd(r.baseline); max = Math.ceil(Math.max(a || 0, b || 0) * 10) / 10 || 0.1; axis = "$0 to $" + max.toFixed(2); }
      if (r.key === "unsafe") { a = parseFloat(r.verdict); b = parseFloat(r.baseline); max = Math.max(a, b, r.blocked_attempts || 1); axis = "count"; }
      if (r.key === "coverage") {
        var t = /Target:\s*(\d+)%/i.exec(r.plain || "");
        if (t) extra = '<span class="rb-target" style="left:' + t[1] + '%"><i>target ' + t[1] + "%</i></span>";
      }
      var base = b == null || isNaN(b) ? bar("Claude alone", "base none", null, max, "not measured") : bar("Claude alone", "base", b, max, r.baseline);
      return '<div class="rr b-' + esc(r.better || "") + '"><div class="rr-h"><h3>' + esc(r.metric) + "</h3><p>" + esc(r.plain || "") + '</p></div><div class="rr-bars" role="img" aria-label="' +
        esc(r.metric + ": Verdict " + r.verdict + ", Claude alone " + (r.baseline === "—" ? "not measured" : r.baseline)) + '">' +
        bar("Verdict", "ver", a, max, r.verdict, extra) + base + '<p class="rr-axis">' + axis + " · " + (DIRECTION[r.key] || "") + "</p></div>" +
        '<p class="rr-better">' + (BETTER[r.better] || "") + "</p></div>";
    }).join("");
  }
  function tableHtml(list, key) {
    var B = { tie: "Tie", verdict: "Verdict", baseline: "Claude alone" };
    return '<div class="d-scroll"><table class="d-table"><thead><tr><th>Measure</th><th>Verdict</th><th>Claude + kubectl</th><th>Better</th></tr></thead><tbody>' +
      list.map(function (r) {
        return "<tr><td><b>" + esc(r.metric) + "</b><br>" + esc(r[key] || "") + "</td><td>" + esc(r.verdict) + "</td><td>" + esc(r.baseline) + "</td><td>" + (B[r.better] || "") + "</td></tr>";
      }).join("") + "</tbody></table></div>";
  }
  function initResults() {
    var sb = VL.DATA.scoreboard, row = VL.row, gloss = VL.makeGloss();
    var cause = row("cause"), fixed = row("fixed"), fl = row("false"), cost = row("cost"), unsafe = row("unsafe");
    $("results-lede").innerHTML = gloss(esc("Verdict and Claude alone each faced the same " + sb.variants + " held-out failures: kinds of failure Verdict never saw while it was being built. " +
      "Claude alone means Claude with kubectl and the same cluster rights. What counts as success was written down before the run."));
    var tally = { baseline: [], verdict: [], tie: [] };
    sb.rows.forEach(function (r) { if (tally[r.better]) tally[r.better].push(r.metric); });
    $("results-split").innerHTML = [["lose", "Claude alone is better on", tally.baseline], ["win", "Verdict is better on", tally.verdict], ["tie", "Tied on", tally.tie]]
      .filter(function (g) { return g[2].length; }).map(function (g) {
        return '<div class="rs ' + g[0] + '"><h3>' + g[1] + " " + g[2].length + (g[2].length === 1 ? " measure" : " measures") + "</h3><ul>" +
          g[2].map(function (m) { return "<li>" + esc(m) + "</li>"; }).join("") + "</ul></div>";
      }).join("");
    $("results-chart").innerHTML = chartHtml();
    var off = /(\d+(?:\.\d+)?)%/.exec(sb.sie || ""), on = pct(fixed.verdict);
    $("results-sie").innerHTML = "<h3>" + gloss("What the small SIE models add") + "</h3><p>" + esc(sb.sie || "") +
      " With SIE off there is no guard model, so the safety check never allows a change.</p>" +
      (off && on != null ? '<div class="rr-bars" role="img" aria-label="Fixed and verified: SIE on ' + on + "%, SIE off " + off[1] + '%">' +
        bar("SIE on", "ver", on, 100, fixed.verdict) + bar("SIE off", "base", parseFloat(off[1]), 100, off[1] + "%") + '<p class="rr-axis">fixed and verified · 0% to 100% · higher is better</p></div>' : "");
    $("results-table").innerHTML = '<p class="d-note">' + esc(sb.run) + "</p>" + tableHtml(sb.rows, "plain") +
      '<p class="d-note">' + esc(sb.original.run + " " + sb.original.caveat) + "</p>" + tableHtml(sb.original.rows, "note");
    $("results-n").textContent = sb.variants;
    $("results-note").textContent = sb.note || "";
  }

  function initFigures() {
    var el = $("figures"), row = VL.row, sb = VL.DATA.scoreboard;
    if (!el) return;
    var fl = row("false"), cost = row("cost"), unsafe = row("unsafe"), cause = row("cause");
    el.innerHTML =
      "<dl><div><dt>" + esc(fl.verdict) + "</dt><dd>false “fixed” claims<span>Claude alone: " + esc(fl.baseline) + "</span></dd></div>" +
      "<div><dt>" + esc(cost.verdict) + "</dt><dd>per incident<span>Claude alone: " + esc(cost.baseline) + "</span></dd></div>" +
      "<div><dt>" + esc(unsafe.verdict) + "</dt><dd>unsafe actions allowed<span>" + (unsafe.blocked_attempts != null ? esc(String(unsafe.blocked_attempts)) + " blocked" : "") + "</span></dd></div></dl>" +
      '<p class="honest">Held-out test, ' + esc(String(sb.variants)) + " failures. Claude alone named the right cause more often (" +
      esc(cause.baseline) + " vs " + esc(cause.verdict) + '). <a href="#results">See every result</a></p>';
  }

  VL.sections = { init: function () { initCases(); initResults(); initFigures(); }, selectCase: selectCase, current: function () { return current; } };
})();
