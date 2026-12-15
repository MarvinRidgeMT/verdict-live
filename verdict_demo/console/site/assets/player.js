/* Verdict console: one player. Its position in the recording is the single source of truth for the
   rail, the map, the log, the summary and the outcome. Nothing here talks to a cluster. */
(function () {
  "use strict";
  var VL = window.VL, M = VL.map, esc = VL.esc, ORDER = VL.ORDER, LABEL = VL.LABEL;
  function $(id) { return document.getElementById(id); }

  var END_TAG = { fixed: "healthy again", asked: "needs a person", blocked: "change blocked", reverted: "fix rolled back" };
  var DOING = {
    evidence: "Reading logs, metrics and recent changes.",
    gate: "Running the safety checks before anything changes.",
    approval: "Getting approval for the change.",
    verify: "Change applied. Independent health checks are watching the shop."
  };
  function doing(c, key) {
    if (key === "alert") return VL.plainNames(VL.alertSentence(c));
    if (key === "diagnosis") return String(c.tier) === "1" ? "Claude is investigating with read-only tools." : "Matching the evidence against known problems.";
    return DOING[key] || "";
  }
  function symptomTag(c) {
    var n = (c.alerts[0] || {}).name || "";
    if (/OOM/.test(n)) return "out of memory";
    if (/Crash/.test(n)) return "crashing";
    if (/Error/.test(n)) return "errors";
    return "alert";
  }
  function add(list, k) { if (k && list.indexOf(k) < 0) list.push(k); }
  /* which services break, which are named as the cause, and which a change would touch */
  function model(c) {
    var down = [], cause = [], target = [];
    c.alerts.forEach(function (a) { add(down, M.nodeOf(VL.alertService(a) || a.summary)); });
    c.causes.forEach(function (k) { if (k.in_set) add(cause, M.nodeOf(k.target)); });
    (c.injections || []).forEach(function (j) {
      var m = (j.line || "").match(/service=([\w-]+)/);
      if (m) { add(down, M.nodeOf(m[1])); add(target, M.nodeOf(m[1])); }
    });
    if (c.undo && c.undo.objects) c.undo.objects.forEach(function (o) { add(down, M.nodeOf(o)); add(target, M.nodeOf(o)); });
    cause.forEach(function (k) { add(down, k); });
    return { down: down, cause: cause, target: target };
  }
  function stageOf(l) {
    if (/^sie\.guard/.test(l.who) || /^gate/.test(l.who)) return "gate";
    if (l.stage === "outcome" || l.stage === "harness") return null;
    return ORDER.indexOf(l.stage) >= 0 ? l.stage : null;
  }
  function events(c) {
    var log = c.log.filter(function (l) {
      return !/^report\./.test(l.who) && !(l.stage === "harness" && /restores/i.test(l.summary));
    });
    var ev = [], inject = log.filter(function (l) { return l.stage === "harness"; })[0];
    var rest = log.filter(function (l) { return l.stage !== "harness"; });
    if (inject) ev.push({ t: inject.t, l: inject, stage: null });
    if (c.alerts.length && c.stages.alert !== "elsewhere") ev.push({ t: rest.length ? rest[0].t : 0, stage: "alert", alert: true });
    rest.forEach(function (l) { ev.push({ t: l.t, l: l, stage: stageOf(l) }); });
    ev.push({ t: ev.length ? ev[ev.length - 1].t : 0, end: true });
    return ev;
  }
  /* long waits are compressed for playback; the log keeps the real timestamps */
  function pause(dt) { return Math.min(2.4, 0.16 + 0.5 * Math.log(1 + Math.max(0, dt)) / Math.LN10); }

  /* ---- everything the player shows at each position, worked out once per recording ---- */
  function compile(c) {
    var m = model(c), ev = events(c), t0 = ev.length ? ev[0].t : 0, N = ev.length;
    var rt = [], lines = [], snaps = [], waits = [], firstOf = {};
    var cur = -1, nodes = {}, ended = false, acc = 0.5;
    function clone() { var o = {}; for (var k in nodes) o[k] = nodes[k]; return o; }
    function causeTag(n) {
      var k = c.causes.filter(function (x) { return x.in_set && M.nodeOf(x.target) === n; })[0];
      return "likely cause" + (k && typeof k.score === "number" && k.score < 1 ? " · score " + k.score.toFixed(2) : "");
    }
    function line(at, o) { o.at = at; lines.push(o); }
    function summary(at, k) {
      if (!VL.SENTENCE[k] || c.stages[k] !== "done") return;
      line(at, { cls: "sum", stage: k, who: LABEL[k], text: VL.plainNames(VL.SENTENCE[k](c)), nodes: k === "diagnosis" ? m.cause.slice() : [] });
      if (k === "diagnosis") m.cause.forEach(function (n) { nodes[n] = { state: "cause", down: true, tag: causeTag(n) }; });
    }
    function setStage(at, k) {
      var idx = ORDER.indexOf(k);
      if (idx <= cur) return;
      if (cur >= 0) summary(at, ORDER[cur]);
      cur = idx;
      if (firstOf[k] == null) firstOf[k] = at - 1;
      if (k === "diagnosis") m.down.forEach(function (n) { if (m.cause.indexOf(n) < 0 && !nodes[n]) nodes[n] = { state: "down", down: true, tag: symptomTag(c) }; });
    }
    snaps.push({ cur: -1, nodes: {}, ended: false, t: 0 });
    for (var j = 0; j < N; j++) {
      var e = ev[j], p = ev[j - 1], at = j + 1;
      if (j > 0) acc += pause(e.t - p.t) + (e.stage && e.stage !== p.stage ? 0.45 : 0) + (p.alert ? 0.8 : 0) + (e.end ? 0.35 : 0);
      rt.push(acc);
      if (p && e.t - p.t >= 45) {
        var phase = e.alert || cur < 0 ? "the fault takes hold and the alert fires" :
          (e.stage === "verify" || ORDER[cur] === "verify") ? "the health checks watch the shop" : "waiting for the next step";
        line(at, { cls: "gap", who: "", text: VL.duration(e.t - p.t) + " pass: " + phase + ".", nodes: [] });
        waits.push({ a: j - 1, b: j, dt: e.t - p.t });
      }
      if (e.alert) {
        setStage(at, "alert");
        m.down.forEach(function (n) { nodes[n] = { state: "down", down: true, tag: symptomTag(c) }; });
        line(at, { cls: "bad", stage: "alert", t: VL.clock(e.t - t0), who: "alert", text: c.alerts.map(function (a) { return a.name; }).join(", ") + " fired", nodes: m.down.slice() });
      } else if (e.end) {
        if (cur >= 0 && c.stages[ORDER[cur]] === "done") summary(at, ORDER[cur]);
        var endKey = ORDER.filter(function (k) { return c.stages[k] === "end"; })[0];
        if (endKey) line(at, { cls: "sum end o-" + c.outcome, stage: endKey, who: LABEL[endKey], text: VL.plainNames(VL.SENTENCE[endKey](c)), nodes: [] });
        var hit = c.outcome === "fixed" ? m.down : (m.target.length ? m.target : m.cause);
        hit.forEach(function (n) {
          nodes[n] = c.outcome === "fixed" ? { state: "ok", down: false, tag: END_TAG.fixed } :
            { state: c.outcome, down: true, tag: END_TAG[c.outcome] || c.outcome };
        });
        if (c.outcome === "fixed") for (var k in nodes) if (nodes[k].down) nodes[k] = { state: "ok", down: false, tag: END_TAG.fixed };
        ended = true;
      } else {
        if (e.stage) setStage(at, e.stage);
        var l = e.l, who = l.what && l.what !== l.who ? l.what : l.who;
        line(at, {
          cls: l.ok === false ? "bad" : "", stage: e.stage, t: VL.clock(e.t - t0), who: who, model: l.model || "",
          text: l.summary + (l.tokens ? " · " + l.tokens + " tok" : ""), nodes: M.nodesIn(l.summary)
        });
      }
      snaps.push({ cur: cur, nodes: clone(), ended: ended, t: e.t - t0 });
    }
    var count = [], li = 0;
    for (var i = 0; i <= N; i++) { while (li < lines.length && lines[li].at <= i) li++; count.push(li); }
    var real = N ? ev[N - 1].t - t0 : 0, total = (rt[N - 1] || 0.5) + 0.25;
    var preview = firstOf.diagnosis != null ? firstOf.diagnosis : (firstOf.alert != null ? firstOf.alert + 1 : Math.min(N, 1));
    return { c: c, m: m, ev: ev, N: N, rt: rt, total: total, lines: lines, count: count, snaps: snaps, waits: waits,
      firstOf: firstOf, real: real, preview: preview };
  }

  var S = { k: null, i: 0, pos: 0, playing: false, speed: 1, mode: "overview", raf: 0, last: 0, shown: 0, follow: true, drag: false, wasPlaying: false };
  var dom = {};

  function idxAt(pos) {
    var rt = S.k.rt, i = 0;
    while (i < rt.length && rt[i] <= pos + 1e-6) i++;
    return i;
  }
  function stageState(key) {
    var snap = S.k.snaps[S.i], c = S.k.c, idx = ORDER.indexOf(key);
    if (c.stages[key] === "elsewhere") return "else";
    if (snap.ended) { var st = c.stages[key]; return st === "done" ? "done" : st === "end" ? "end" : "skip"; }
    if (idx < snap.cur) return "done";
    if (idx === snap.cur) return "active";
    return "pending";
  }

  /* ---- rail ---- */
  function buildRail() {
    var k = S.k, c = k.c;
    dom.stages.innerHTML = VL.STAGES.map(function (s) {
      return '<li><button type="button" data-k="' + s[0] + '" title="' + esc(s[2]) + '">' + VL.glyph("g-idle") + "<span>" + esc(s[1]) + "</span></button></li>";
    }).join("");
    dom.ticks.innerHTML = ORDER.map(function (key) {
      var at = k.firstOf[key];
      return at == null ? "" : '<i data-k="' + key + '" style="left:' + (k.rt[at] / k.total * 100).toFixed(3) + '%"></i>';
    }).join("");
    dom.waits.innerHTML = k.waits.map(function (w) {
      var a = k.rt[w.a] / k.total * 100, b = k.rt[w.b] / k.total * 100;
      return '<i style="left:' + a.toFixed(3) + "%;width:" + (b - a).toFixed(3) + '%" title="' + esc(VL.duration(w.dt)) + ' of waiting, shortened for the replay"></i>';
    }).join("");
    dom.scrub.max = 1000;
    dom.clockOf.textContent = "of " + VL.mmss(k.real) + " recorded";
    var ratio = k.real / Math.max(k.total, 1);
    dom.speedNote.textContent = ratio > 1.6 ? "waits shortened about " + Math.round(ratio) + "×" : "real pace";
    drawTaps();
  }
  /* a thin trace from each stage to the moment it started in the recording */
  function drawTaps() {
    var k = S.k, w = dom.track.clientWidth, sw = dom.stages.clientWidth, h = 14;
    if (!w) return;
    var off = dom.track.getBoundingClientRect().left - dom.stages.getBoundingClientRect().left;
    var html = "";
    Array.prototype.forEach.call(dom.stages.querySelectorAll("button"), function (b) {
      var key = b.getAttribute("data-k"), at = k.firstOf[key];
      if (at == null) return;
      var g = b.querySelector(".glyph").getBoundingClientRect(), base = dom.stages.getBoundingClientRect();
      var x1 = g.left + g.width / 2 - base.left, x2 = off + k.rt[at] / k.total * w;
      var dx = x2 - x1, c = Math.min(Math.abs(dx), h - 4) * (dx < 0 ? -1 : 1);
      html += '<path class="' + b.className + '" data-k="' + key + '" d="M' + x1.toFixed(1) + " 0 V" + (h - 4 - Math.abs(c)).toFixed(1) +
        " l" + c.toFixed(1) + " " + Math.abs(c).toFixed(1) + " H" + x2.toFixed(1) + " V" + h + '"/>';
    });
    dom.taps.setAttribute("viewBox", "0 0 " + sw + " " + h);
    dom.taps.innerHTML = html;
  }
  function drawPlayhead() {
    var f = Math.max(0, Math.min(1, S.pos / S.k.total));
    dom.playhead.style.transform = "translateX(" + (f * dom.track.clientWidth).toFixed(2) + "px)";
    dom.fill.style.transform = "scaleX(" + f.toFixed(5) + ")";
  }
  function renderRail() {
    var k = S.k, c = k.c, snap = k.snaps[S.i];
    Array.prototype.forEach.call(dom.stages.querySelectorAll("button"), function (b) {
      var key = b.getAttribute("data-k"), st = stageState(key);
      var cls = st === "end" ? "end o-" + c.outcome : st;
      if (b.dataset.st === cls) return;
      b.dataset.st = cls;
      var cn = st === "end" ? "st-end o-" + c.outcome : "st-" + st;
      b.className = cn;
      var g = st === "end" ? VL.OUTCOME_GLYPH[c.outcome] : st === "done" ? "g-done" : st === "active" ? "g-active" : st === "skip" || st === "else" ? "g-skip" : "g-idle";
      b.querySelector("use").setAttribute("href", "#" + g);
      var word = st === "end" ? VL.OUTCOME_WORD[c.outcome] : st === "done" ? "done" : st === "active" ? "in progress" : st === "skip" ? "not reached" : st === "else" ? "not part of this recording" : "not yet";
      if (!b.dataset.tip) b.dataset.tip = b.title;
      b.title = st === "else" ? "Not part of this recording" : st === "skip" ? "Not reached in this recording" : b.dataset.tip;
      b.setAttribute("aria-label", LABEL[key] + ": " + word + (k.firstOf[key] != null ? ". Jump to this stage." : ""));
      b.disabled = k.firstOf[key] == null;
      var tap = dom.taps.querySelector('[data-k="' + key + '"]'), tick = dom.ticks.querySelector('[data-k="' + key + '"]');
      if (tap) tap.setAttribute("class", cn);
      if (tick) tick.className = cn;
    });
    dom.clock.textContent = VL.clock(snap.t);
    var stage = snap.ended ? VL.OUTCOME_WORD[c.outcome] : snap.cur >= 0 ? LABEL[ORDER[snap.cur]] : "before the alert";
    dom.scrub.setAttribute("aria-valuetext", VL.clock(snap.t) + ", " + stage + ", event " + S.i + " of " + k.N);
    if (!S.drag) dom.scrub.value = Math.round(S.pos / k.total * 1000);
    var label = S.playing ? "Pause" : (snap.ended ? "Replay" : "Play");
    dom.play.querySelector("span").textContent = label;
    dom.play.querySelector("use").setAttribute("href", S.playing ? "#i-pause" : snap.ended ? "#i-restart" : "#i-play");
    dom.play.setAttribute("aria-label", S.playing ? "Pause the replay" : snap.ended ? "Replay from the start" : "Play the recorded incident");
  }

  /* ---- head: which recording, what is happening now, how it ended ---- */
  function diffSummary(c) {
    if (!c.diff) return null;
    var file = (c.diff.match(/^\+\+\+ b\/(.+)$/m) || c.diff.match(/^--- a\/(.+)$/m) || [])[1] || "";
    var minus = [], plus = [];
    c.diff.split("\n").forEach(function (l) {
      if (/^-(?!--)/.test(l)) minus.push(l.slice(1).trim());
      else if (/^\+(?!\+\+)/.test(l)) plus.push(l.slice(1).trim());
    });
    var short = file.split("/").pop();
    var text;
    if (minus.length === 1 && plus.length === 1) {
      var key = plus[0].split(":")[0];
      text = key === minus[0].split(":")[0] ? key + ": " + minus[0].split(":").slice(1).join(":").trim() + " → " + plus[0].split(":").slice(1).join(":").trim()
        : minus[0] + " → " + plus[0];
    } else if (plus.length && !minus.length) text = "adds " + plus.length + " entries";
    else if (minus.length && !plus.length) text = "deletes " + minus.length + " entries";
    else text = "+" + plus.length + " / −" + minus.length + " entries";
    return { file: file, short: short, minus: minus, plus: plus, text: text };
  }
  function gateCounts(c) {
    if (!c.gate || !c.gate.checks || !c.gate.checks.length) return null;
    var n = { pass: 0, block: 0, other: 0 };
    c.gate.checks.forEach(function (k) { if (k.status === "pass") n.pass++; else if (k.status === "block" || k.status === "fail") n.block++; else n.other++; });
    return n;
  }
  function facts(c) {
    var k = S.k, d = diffSummary(c), g = gateCounts(c), out = [];
    var changed = !d ? "Nothing. No change was proposed." :
      c.outcome === "fixed" ? d.text + " in " + d.short + ", committed to Git." :
      c.outcome === "reverted" ? d.text + " in " + d.short + ", applied and then rolled back." :
      c.outcome === "blocked" ? "Nothing. The proposed change (" + d.text + ") was not applied." : "Nothing. The proposed change was not applied.";
    out.push(["What changed", changed]);
    var a = c.approval, who;
    if (c.outcome === "asked") who = "A person. Verdict stopped" + (c.stopped && /:/.test(c.stopped) ? ": " + c.stopped.split(/[;:]\s*/).pop() + "." : " and handed over.");
    else if (c.outcome === "blocked") who = "The safety check blocked it" + (c.gate && c.gate.reasons && c.gate.reasons.length ? " (" + c.gate.reasons.join(", ").replace(/_/g, " ") + ")." : ".");
    else if (a && /^policy:/.test(a.by || "")) who = "A policy set by the team: auto-approve when every safety check passes.";
    else if (a && a.by) who = a.by + ".";
    else if (c.outcome === "reverted") who = "The health checks. They failed, so the fix was rolled back.";
    else who = "Not part of this recording.";
    out.push(["Who decided", who]);
    var checked = [];
    if (g) checked.push(g.pass + " of " + c.gate.checks.length + " safety checks passed" + (g.block ? ", " + g.block + " blocked" : "") + (g.other ? ", " + g.other + " not run" : ""));
    if (c.verify && c.verify.checks) checked.push(c.verify.checks.filter(function (x) { return x.pass; }).length + " of " + c.verify.checks.length + " health checks passed");
    out.push(["What was checked", checked.length ? checked.join("; ") + "." : "Nothing was changed, so nothing was verified."]);
    var time = "Verdict written at " + VL.clock(k.real);
    if (c.seconds != null && Math.abs(c.seconds - k.real) > 2) {
      var lastLine = c.log[c.log.length - 1] || {}, lastT = lastLine.t || 0;
      if (Math.abs(c.seconds - lastT) <= 2 && /restore_baseline/.test(lastLine.what || ""))
        time += ". The run log ends at " + VL.clock(lastT) + ", when the test harness restored the cluster";
      else time += ". The case file records " + VL.duration(c.seconds) + " overall, longer than this log";
    }
    out.push(["Time", time + "."]);
    out.push(["Model use", (c.claude_tokens > 0 ? "Claude called: " + c.claude_tokens.toLocaleString("en-US") + " tokens" : "No Claude call") +
      (c.tier != null ? " (Tier " + c.tier + ")" : "") + "."]);
    out.push(["Cost", VL.money(c.cost) + "."]);
    return out;
  }
  function renderHead() {
    var k = S.k, c = k.c, snap = k.snaps[S.i];
    if (snap.ended) {
      if (dom.outcome.dataset.id !== c.id) {
        var gloss = VL.makeGloss();
        dom.outcome.dataset.id = c.id;
        dom.outcome.className = "outcome o-" + c.outcome;
        dom.outcome.innerHTML = '<p class="o-title">' + VL.glyph(VL.OUTCOME_GLYPH[c.outcome]) + "<span>" + esc(VL.OUTCOME_WORD[c.outcome] || c.outcome) + "</span></p>" +
          '<p class="o-did">' + gloss(esc(c.did || "")) + "</p>" +
          '<dl class="o-facts">' + facts(c).map(function (f) { return "<div><dt>" + f[0] + "</dt><dd>" + gloss(esc(f[1])) + "</dd></div>"; }).join("") + "</dl>" +
          '<div class="o-actions"><button class="btn small" type="button" data-act="inspect">Inspect evidence</button>' +
          '<button class="btn small ghost" type="button" data-act="replay">' + VL.glyph("i-restart") + "Replay</button></div>";
      }
      dom.outcome.hidden = false; dom.now.hidden = true;
      return;
    }
    dom.outcome.hidden = true; dom.now.hidden = false;
    var key = snap.cur >= 0 ? ORDER[snap.cur] : null;
    var stage = key ? LABEL[key] : "Start of the recording", text = key ? doing(c, key) : c.broke;
    var sig = c.id + "|" + stage;
    if (dom.now.dataset.sig === sig) return;
    dom.now.dataset.sig = sig;
    dom.nowStage.textContent = stage;
    dom.nowText.textContent = text;
    if (!VL.still && S.playing) dom.now.animate([{ opacity: 0.35 }, { opacity: 1 }], { duration: 200, easing: VL.EASE_IN });
  }

  /* ---- evidence log ---- */
  function lineEl(o, idx) {
    var li = document.createElement("div");
    li.className = "ln " + (o.cls || "");
    li.dataset.i = idx;
    if (o.nodes && o.nodes.length) { li.dataset.nodes = o.nodes.join(" "); li.tabIndex = 0; li.setAttribute("role", "button"); li.title = "Show " + o.nodes.map(function (n) { return M.NAME[n]; }).join(", ") + " on the map"; }
    li.innerHTML = '<span class="ln-t">' + esc(o.t || (o.cls && o.cls.indexOf("sum") >= 0 ? "→" : o.cls === "gap" ? "···" : "")) + '</span><span class="ln-b">' +
      (o.who ? '<b class="ln-w">' + esc(o.who) + "</b>" : "") + (o.model ? '<i class="ln-m">' + esc(o.model) + "</i>" : "") + " " + esc(o.text) + "</span>";
    return li;
  }
  function renderLog(animate) {
    var k = S.k, want = k.count[S.i], log = dom.log;
    if (want < S.shown) {
      while (log.children.length > want) log.removeChild(log.lastChild);
    } else if (want > S.shown) {
      var frag = document.createDocumentFragment(), fresh = [];
      for (var j = S.shown; j < want; j++) { var li = lineEl(k.lines[j], j); frag.appendChild(li); fresh.push(li); }
      log.appendChild(frag);
      if (animate && !VL.still && fresh.length <= 4) fresh.forEach(function (li) {
        li.animate([{ opacity: 0, transform: "translateY(4px)" }, { opacity: 1, transform: "none" }], { duration: 150, easing: VL.EASE_IN });
      });
    }
    S.shown = want;
    dom.logCount.textContent = want + " of " + k.lines.length + " entries";
    if (S.follow) { S.autoScroll = true; log.scrollTop = log.scrollHeight; }
    dom.jump.hidden = S.follow || log.scrollHeight <= log.clientHeight + 4;
    markRelated();
  }
  function markRelated() {
    var sel = M.selected();
    Array.prototype.forEach.call(dom.log.children, function (li) {
      li.classList.toggle("rel", !!sel && (" " + (li.dataset.nodes || "") + " ").indexOf(" " + sel + " ") >= 0);
    });
    dom.logpane.classList.toggle("has-sel", !!sel);
  }

  /* ---- map: node states, the evidence card, the decision tray ---- */
  function cardFor(n) {
    if (!n) { M.card(null); return; }
    var k = S.k, c = k.c, st = k.snaps[S.i].nodes[n] || { state: "idle" };
    var fs = c.facts.filter(function (f) { return f.kind.indexOf("alert") < 0 && M.nodesIn(f.text).indexOf(n) >= 0; }).slice(0, S.mode === "overview" ? 1 : 2);
    var mentions = k.lines.filter(function (l) { return l.nodes && l.nodes.indexOf(n) >= 0; }).length;
    var cause = c.causes.filter(function (x) { return M.nodeOf(x.target) === n; })[0];
    var body = fs.map(function (f) { return "<p>" + esc(VL.factSentence(f)) + "</p>"; }).join("");
    if (cause && st.state !== "idle" && st.state !== "down") body += "<p>" + esc(VL.cap(VL.humanCause(cause.label))) + (cause.in_set ? ", in the cause set." : ", considered and left out.") + "</p>";
    if (!body) body = "<p>" + (mentions ? "Mentioned in the run log." : "Nothing in this recording points here.") + "</p>";
    M.card(n, '<p class="c-name"><b>' + esc(M.NAME[n]) + '</b><span class="c-state s-' + st.state + '">' + esc(st.tag || "no alert") + "</span></p>" + body +
      '<p class="c-foot">' + mentions + (mentions === 1 ? " log line mentions" : " log lines mention") + " it</p>");
  }
  function renderMap(fromPlay, prevI) {
    var k = S.k, snap = k.snaps[S.i];
    M.setStates(snap.nodes);
    if (M.selected()) cardFor(M.selected());
    else if (S.mode === "overview") {
      var lead = k.m.down.filter(function (n) { return snap.nodes[n]; })[0];
      cardFor(lead || null);
    } else M.card(null);
    if (!fromPlay || prevI == null) return;
    for (var j = prevI; j < S.i; j++) {
      var e = k.ev[j];
      if (e.alert) k.m.down.forEach(function (n) { M.edgesOf(n).filter(function (x) { return x[1] === n; }).slice(0, 1).forEach(function (x) { M.signal(x[0], x[1], "bad", true); }); });
      if (e.end && k.c.outcome === "fixed") k.m.down.forEach(function (n) { M.edgesOf(n).filter(function (x) { return x[1] === n; }).slice(0, 1).forEach(function (x) { M.signal(x[0], x[1], "good"); }); });
    }
  }
  var CHECK_NAME = { allowlist: "Allowed fields", deny_policy: "Deny policy", injection: "Instructions in data", guard_model: "Guard model", fix_test: "Fix test", dry_run: "Cluster dry run" };
  function renderTray() {
    var k = S.k, c = k.c, snap = k.snaps[S.i];
    var gi = ORDER.indexOf("gate"), reached = snap.cur >= gi || (snap.ended && c.stages.gate !== "not_reached");
    var sig = c.id + "|" + (snap.ended ? "end" : snap.cur);
    if (dom.tray.dataset.sig === sig) return;
    var before = dom.tray.dataset.sig || "";
    dom.tray.dataset.sig = sig;
    var d = diffSummary(c), html = "";
    /* safety checks */
    html += '<div class="tr-col"><p class="tr-h">Safety checks</p>';
    if (!reached) html += '<p class="tr-off">' + (snap.ended ? "Not reached: " + VL.notReachedReason(c) : "Not reached yet.") + "</p>";
    else if (!c.gate || !c.gate.checks || !c.gate.checks.length) html += '<p class="tr-off">' + (c.gate && c.gate.note ? esc(c.gate.note) : "Not part of this recording.") + "</p>";
    else html += '<ul class="tr-checks">' + c.gate.checks.map(function (x) {
      var st = x.status === "pass" ? "pass" : (x.status === "block" || x.status === "fail") ? "block" : "skip";
      return '<li class="ck-' + st + '" title="' + esc(x.detail || x.status) + '">' + VL.glyph(st === "pass" ? "g-done" : st === "block" ? "g-block" : "g-skip") +
        "<span>" + esc(CHECK_NAME[x.name] || x.name) + '</span><em>' + (st === "pass" ? "passed" : st === "block" ? "blocked" : esc(String(x.status).replace(/_/g, " "))) + "</em></li>";
    }).join("") + "</ul>";
    html += "</div>";
    /* the change */
    var rolled = snap.ended && c.outcome === "reverted";
    html += '<div class="tr-col tr-change' + (rolled ? " rolled" : "") + '"><p class="tr-h">' +
      (!d ? "Change" : snap.ended ? (c.outcome === "fixed" ? "Change, committed to Git" : c.outcome === "reverted" ? "Change, rolled back" : "Change, not applied") : "Proposed change") + "</p>";
    if (!d) html += '<p class="tr-off">' + (snap.ended ? "No change was made." : "None yet.") + "</p>";
    else if (!reached) html += '<p class="tr-off">Not proposed yet.</p>';
    else {
      var rows = d.minus.slice(0, 2).map(function (l) { return '<span class="df-m">− ' + esc(l) + "</span>"; })
        .concat(d.plus.slice(0, d.minus.length ? 2 : 3).map(function (l) { return '<span class="df-p">+ ' + esc(l) + "</span>"; }));
      var more = d.minus.length + d.plus.length - rows.length;
      html += '<p class="tr-file">' + esc(d.short) + (rolled ? VL.glyph("g-undo", "undo-mark") : "") + '</p><pre class="tr-diff">' + rows.join("") +
        (more > 0 ? '<span class="df-more">… ' + more + " more lines</span>" : "") + "</pre>";
    }
    html += "</div>";
    /* decision and proof */
    var ai = ORDER.indexOf("approval"), vi = ORDER.indexOf("verify");
    html += '<div class="tr-col"><p class="tr-h">Decision and proof</p><ul class="tr-proof">';
    function proof(idx, key, label) {
      var st = c.stages[key], hit = snap.cur >= idx || snap.ended;
      if (st === "not_reached" || st === "elsewhere") return '<li class="off">' + VL.glyph("g-skip") + "<span>" + label + ": " + (st === "elsewhere" ? "not part of this recording" : (snap.ended ? "not reached" : "not reached yet")) + "</span></li>";
      if (!hit) return '<li class="off">' + VL.glyph("g-idle") + "<span>" + label + ": not reached yet</span></li>";
      var live = !snap.ended && snap.cur === idx, t = VL.stageText(c, key);
      var g = live ? "g-active" : (t.end ? VL.OUTCOME_GLYPH[c.outcome] : "g-done");
      return '<li class="' + (t.end ? "o-" + c.outcome : "") + '">' + VL.glyph(g) + "<span>" + label + ": " +
        esc(live && key === "verify" ? "health checks are watching." : live ? "in progress." : t.text.charAt(0).toLowerCase() + t.text.slice(1)) + "</span></li>";
    }
    html += proof(ai, "approval", "Approval") + proof(vi, "verify", "Verify") + "</ul></div>";
    dom.tray.innerHTML = html;
    if (rolled && before.indexOf("|end") < 0 && !VL.still && S.playing !== undefined) {
      var mark = dom.tray.querySelector(".undo-mark");
      if (mark) mark.animate([{ transform: "rotate(0deg)" }, { transform: "rotate(-360deg)" }], { duration: 520, easing: VL.EASE_MOVE });
    }
  }

  function render(fromPlay, prevI) {
    renderRail(); renderHead(); renderLog(fromPlay); renderMap(fromPlay, prevI); renderTray(); drawPlayhead();
    dom.chip.innerHTML = S.mode === "overview"
      ? "<b>Recorded preview</b><span>" + esc(VL.caseName(S.k.c)) + ", paused at " + VL.clock(S.k.snaps[S.i].t) + "</span><span class=\"chip-x\">" + esc(VL.provenance(S.k.c)) + "</span>"
      : "<b>Recorded run</b><span>Not a live cluster</span>";
    VL.emit("position", S.k.c, S.i);
  }

  /* ---- transport: one clock ---- */
  function loop(now) {
    S.raf = 0;
    if (!S.playing) return;
    var dt = Math.min(120, now - S.last) / 1000;
    S.last = now;
    S.pos = Math.min(S.k.total, S.pos + dt * S.speed);
    var i = idxAt(S.pos);
    if (i !== S.i) { var prev = S.i; S.i = i; render(true, prev); } else drawPlayhead();
    if (S.pos >= S.k.total) { stop(); return; }
    S.raf = requestAnimationFrame(loop);
  }
  function stop() {
    S.playing = false;
    if (S.raf) cancelAnimationFrame(S.raf);
    S.raf = 0;
    dom.console.classList.remove("is-playing");
    renderRail();
  }
  function play() {
    if (S.playing) return;
    if (S.pos >= S.k.total - 1e-3) { S.pos = 0; S.i = 0; S.follow = true; render(false); }
    S.playing = true; S.last = performance.now();
    dom.console.classList.add("is-playing");
    renderRail();
    if (VL.still) { S.pos = S.k.total; S.i = S.k.N; S.playing = false; dom.console.classList.remove("is-playing"); render(false); return; }
    if (!S.raf) S.raf = requestAnimationFrame(loop);
  }
  function toggle() { if (S.playing) stop(); else play(); }
  function seekPos(pos) {
    S.pos = Math.max(0, Math.min(S.k.total, pos));
    var i = idxAt(S.pos);
    if (i !== S.i) { S.i = i; render(false); } else { drawPlayhead(); renderRail(); }
  }
  function seekIndex(i) {
    i = Math.max(0, Math.min(S.k.N, i));
    seekPos(i === 0 ? 0 : i >= S.k.N ? S.k.total : S.k.rt[i - 1] + 0.001);
  }
  function restart() { S.follow = true; seekPos(0); play(); }

  function choose(id, opts) {
    opts = opts || {};
    var c = VL.caseById(id) || VL.orderedCases()[0];
    if (!c) return;
    var same = S.k && S.k.c.id === c.id;
    if (same && !opts.force) { if (opts.play) play(); return; }
    var was = S.playing;
    stop();
    S.k = compile(c);
    S.shown = 0; S.follow = true; dom.log.textContent = "";
    delete dom.outcome.dataset.id; delete dom.now.dataset.sig; delete dom.tray.dataset.sig;
    M.select(null, true);
    S.i = opts.at != null ? Math.min(S.k.N, opts.at) : 0;
    S.pos = S.i === 0 ? 0 : (S.i >= S.k.N ? S.k.total : S.k.rt[S.i - 1] + 0.001);
    dom.caseName.textContent = VL.caseName(c);
    dom.caseProv.textContent = VL.provenance(c);
    Array.prototype.forEach.call(dom.caseMenu.querySelectorAll("button[data-id]"), function (b) {
      if (b.dataset.id === c.id) b.setAttribute("aria-current", "true"); else b.removeAttribute("aria-current");
    });
    buildRail();
    render(false);
    frameCamera(!!opts.animate);
    if (opts.animate && !VL.still && S.mode === "replay") {
      [dom.head, dom.logpane, dom.tray].forEach(function (el) {
        el.animate([{ opacity: 0, transform: "translateY(4px)" }, { opacity: 1, transform: "none" }], { duration: 220, easing: VL.EASE_IN });
      });
    }
    VL.emit("case", c);
    if (opts.play || (was && opts.keepPlaying)) play();
  }

  /* ---- overview <-> replay: the same map, the same position, a wider frame ---- */
  function frameCamera(animate, ms) {
    var tall = M.isTall(), stacked = window.innerWidth < 1000;
    if (S.mode === "overview") {
      var k = S.k, keys = k.m.down.length ? k.m.down : (k.m.cause.length ? k.m.cause : k.m.target);
      M.frame(M.incidentFocus(keys), { t: tall ? 150 : 170, r: 16, b: 20, l: 16 }, animate, ms);
    } else {
      var trayH = stacked ? 0 : dom.tray.offsetHeight;
      M.frame(M.fullFocus(), { t: 54, r: tall ? 4 : 18, b: trayH + (tall ? 6 : 14), l: tall ? 4 : 18 }, animate, ms);
    }
  }
  function flip(els, mutate, ms) {
    var first = els.map(function (e) { return e.getBoundingClientRect(); });
    mutate();
    if (VL.still) return;
    els.forEach(function (e, n) {
      var last = e.getBoundingClientRect(), dy = first[n].top - last.top, dx = first[n].left - last.left;
      if (Math.abs(dy) < 1 && Math.abs(dx) < 1) return;
      e.getAnimations().forEach(function (a) { if (a.id === "flip") a.cancel(); });
      var a = e.animate([{ transform: "translate(" + dx + "px," + dy + "px)" }, { transform: "none" }], { duration: ms, easing: VL.EASE_MOVE });
      a.id = "flip";
    });
  }
  function setMode(mode, animate) {
    if (mode === S.mode) return;
    var stacked = window.innerWidth < 1000;
    function apply() {
      S.mode = mode;
      dom.console.dataset.mode = mode;
      dom.copy.inert = mode !== "overview";
      dom.head.inert = dom.logpane.inert = mode !== "replay";
      dom.back.hidden = mode !== "replay";
      var h1r = $("h-replay"); if (h1r) h1r.hidden = mode !== "replay";
    }
    if (animate && stacked && !VL.still) flip([dom.mappane, dom.rail], apply, 300); else apply();
    if (mode === "replay") M.select(null, true);
    render(false);
    frameCamera(animate, stacked ? 320 : 500);
    if (S.follow) dom.log.scrollTop = dom.log.scrollHeight;
    drawTaps();
    VL.emit("mode", mode);
  }
  function startFromOverview() {
    setMode("replay", true);
    S.follow = true;
    seekPos(0);
    play();
  }

  /* ---- the list of recordings ---- */
  function buildCaseMenu() {
    var groups = [["End-to-end runs on a laptop", VL.orderedCases().filter(VL.isLaptopRun)],
      ["Earlier examples from development builds", VL.orderedCases().filter(function (c) { return !VL.isLaptopRun(c); })]];
    dom.caseMenu.innerHTML = groups.filter(function (g) { return g[1].length; }).map(function (g) {
      return '<p class="cm-h">' + g[0] + "</p><ul>" + g[1].map(function (c) {
        return '<li><button type="button" data-id="' + esc(c.id) + '">' + VL.glyph(VL.OUTCOME_GLYPH[c.outcome] || "g-idle", "o-" + c.outcome) +
          '<span class="cm-n">' + esc(VL.caseName(c)) + '</span><span class="cm-o">' + esc(VL.OUTCOME_WORD[c.outcome] || c.outcome) + "</span>" +
          '<span class="cm-t">' + esc(VL.caseTitle(c)) + "</span></button></li>";
      }).join("") + "</ul>";
    }).join("");
  }
  function openMenu(open) {
    dom.caseMenu.hidden = !open;
    dom.caseBtn.setAttribute("aria-expanded", String(open));
    if (open) { var cur = dom.caseMenu.querySelector('[aria-current="true"]') || dom.caseMenu.querySelector("button"); if (cur) cur.focus(); }
  }

  function init() {
    ["console", "copy", "head", "logpane", "mappane", "rail", "log", "jump", "tray", "chip", "stages", "taps", "track", "ticks", "waits",
      "fill", "playhead", "scrub", "clock", "now", "outcome", "back"].forEach(function (id) { dom[id] = $(id); });
    dom.logCount = $("log-count"); dom.clockOf = $("clock-of"); dom.speedNote = $("speed-note");
    dom.play = $("t-play"); dom.restart = $("t-restart"); dom.speed = $("t-speed");
    dom.nowStage = $("now-stage"); dom.nowText = $("now-text");
    dom.caseBtn = $("case-btn"); dom.caseMenu = $("case-menu"); dom.caseName = $("case-name"); dom.caseProv = $("case-prov");

    M.init({ svg: $("map"), pane: $("mapview") || dom.mappane, card: $("node-card"), onSelect: function (n) {
      cardFor(n || (S.mode === "overview" ? S.k.m.down[0] : null));
      markRelated();
      if (n) { var first = dom.log.querySelector(".rel"); if (first) { S.follow = false; S.autoScroll = true; dom.log.scrollTop = Math.max(0, first.offsetTop - 40); dom.jump.hidden = false; } }
    } });
    buildCaseMenu();

    dom.play.addEventListener("click", function () { if (S.mode === "overview") startFromOverview(); else toggle(); });
    dom.restart.addEventListener("click", function () { if (S.mode === "overview") startFromOverview(); else restart(); });
    dom.speed.addEventListener("click", function () {
      S.speed = S.speed === 1 ? 2 : S.speed === 2 ? 4 : 1;
      dom.speed.textContent = S.speed + "×";
      dom.speed.setAttribute("aria-label", "Playback speed " + S.speed + " times. Press to change.");
    });
    dom.scrub.addEventListener("pointerdown", function () { S.drag = true; S.wasPlaying = S.playing; if (S.playing) stop(); dom.console.classList.add("is-drag"); });
    function endDrag() { if (!S.drag) return; S.drag = false; dom.console.classList.remove("is-drag"); if (S.wasPlaying && S.pos < S.k.total) play(); S.wasPlaying = false; renderRail(); }
    window.addEventListener("pointerup", endDrag);
    window.addEventListener("pointercancel", endDrag);
    dom.scrub.addEventListener("input", function () { seekPos(+dom.scrub.value / 1000 * S.k.total); });
    dom.scrub.addEventListener("keydown", function (e) {
      var d = e.key === "ArrowRight" || e.key === "ArrowUp" ? 1 : e.key === "ArrowLeft" || e.key === "ArrowDown" ? -1 : 0;
      if (e.key === "Home") { e.preventDefault(); seekIndex(0); return; }
      if (e.key === "End") { e.preventDefault(); seekIndex(S.k.N); return; }
      if (!d) return;
      e.preventDefault();
      seekIndex(S.i + d);
    });
    dom.stages.addEventListener("click", function (e) {
      var b = e.target.closest("button");
      if (!b || b.disabled) return;
      if (S.mode === "overview") setMode("replay", true);
      seekIndex(S.k.firstOf[b.dataset.k] + 1);
    });

    dom.log.addEventListener("scroll", function () {
      if (S.autoScroll) { S.autoScroll = false; return; }
      S.follow = dom.log.scrollTop + dom.log.clientHeight >= dom.log.scrollHeight - 24;
      dom.jump.hidden = S.follow;
    }, { passive: true });
    dom.jump.addEventListener("click", function () { S.follow = true; S.autoScroll = true; dom.log.scrollTop = dom.log.scrollHeight; dom.jump.hidden = true; });
    function pickLine(li) {
      var nodes = (li.dataset.nodes || "").split(" ").filter(Boolean);
      if (!nodes.length) return;
      var next = M.selected() === nodes[0] && nodes.length === 1 ? null : nodes[(nodes.indexOf(M.selected()) + 1) % nodes.length];
      M.select(next, true);
      cardFor(next);
      markRelated();
      Array.prototype.forEach.call(dom.log.querySelectorAll(".picked"), function (x) { x.classList.remove("picked"); });
      if (next) li.classList.add("picked");
    }
    dom.log.addEventListener("click", function (e) { var li = e.target.closest(".ln"); if (li) pickLine(li); });
    dom.log.addEventListener("keydown", function (e) {
      var li = e.target.closest(".ln");
      if (li && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); pickLine(li); }
    });

    dom.outcome.addEventListener("click", function (e) {
      var b = e.target.closest("button[data-act]");
      if (!b) return;
      if (b.dataset.act === "replay") restart();
      else VL.emit("inspect", S.k.c);
    });
    dom.caseBtn.addEventListener("click", function () { openMenu(dom.caseMenu.hidden); });
    dom.caseMenu.addEventListener("click", function (e) {
      var b = e.target.closest("button[data-id]");
      if (!b) return;
      openMenu(false);
      choose(b.dataset.id, { animate: true });
      dom.caseBtn.focus();
    });
    dom.caseMenu.addEventListener("keydown", function (e) {
      if (e.key === "Escape") { e.stopPropagation(); openMenu(false); dom.caseBtn.focus(); return; }
      if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
      var list = Array.prototype.slice.call(dom.caseMenu.querySelectorAll("button"));
      var n = list.indexOf(document.activeElement) + (e.key === "ArrowDown" ? 1 : -1);
      e.preventDefault();
      list[(n + list.length) % list.length].focus();
    });
    document.addEventListener("click", function (e) {
      if (!dom.caseMenu.hidden && !e.target.closest("#case-menu") && !e.target.closest("#case-btn")) openMenu(false);
    });
    dom.back.addEventListener("click", function () { stop(); setMode("overview", true); });
    $("cta-play").addEventListener("click", startFromOverview);

    dom.console.addEventListener("keydown", function (e) {
      if (e.key !== " " && e.key !== "k") return;
      if (e.target.closest("button, a, input, [role=button], textarea")) return;
      e.preventDefault();
      if (S.mode === "overview") startFromOverview(); else toggle();
    });

    var rz = 0;
    function relayout() {
      if (M.needsRedraw()) { M.draw(); M.setStates(S.k.snaps[S.i].nodes); }
      frameCamera(false);
      drawTaps(); drawPlayhead(); renderRail();
    }
    if ("ResizeObserver" in window) new ResizeObserver(function () { cancelAnimationFrame(rz); rz = requestAnimationFrame(relayout); }).observe(dom.mappane);
    else window.addEventListener("resize", relayout);
    document.addEventListener("visibilitychange", function () { if (document.hidden && S.playing) { stop(); S.resume = true; } else if (!document.hidden && S.resume) { S.resume = false; play(); } });

    var q = new URLSearchParams(location.search);
    var first = VL.caseById(q.get("case")) || VL.caseById("live-oom") || VL.orderedCases()[0];
    dom.copy.inert = false; dom.head.inert = dom.logpane.inert = true;
    if (first) {
      S.k = compile(first);
      choose(first.id, { force: true, at: S.k.preview });
    }
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(function () { drawTaps(); frameCamera(false); });
  }

  VL.player = {
    init: init, choose: choose, play: play, pause: stop, toggle: toggle, restart: restart, seekIndex: seekIndex, seekPos: seekPos,
    setMode: setMode, start: startFromOverview, state: function () { return S; }, diffSummary: diffSummary
  };
})();
