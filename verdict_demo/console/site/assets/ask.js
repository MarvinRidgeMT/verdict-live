/* Verdict console: Ask. A side panel on wide screens, a sheet on phones. Works offline from the page's own data. */
(function () {
  "use strict";
  var VL = window.VL, row = VL.row;
  function $(id) { return document.getElementById(id); }

  var panel, logEl, suggestEl, form, input, send, foot, opener = null;
  var chat = { open: false, mode: "checking", budget: null, busy: false, history: [], exhausted: false, last: "" };

  var FAQ = [
    ["What does Verdict actually do?",
      "When part of a website breaks, Verdict finds the likely cause, proposes a fix, and applies it only if its safety checks pass. Then health checks confirm the fix worked, and it undoes the change if they don’t."],
    ["How does it stay safe?",
      "Safety checks run before any change, and risky actions like deleting something are always blocked. Every change is saved in Git so it can be undone, and a failed fix is rolled back automatically. In “A hidden attack”, a log line told it to delete the cart service; the check blocked it and nothing changed."],
    ["Why did it ask a person?",
      "Verdict asks a person when it can’t be sure a change is safe or which cause is right. In “Errors everywhere” the network rule wasn’t in the team’s saved configuration, so there was no safe way to change it. In “Two problems at once” two causes were equally likely, so it handed both over instead of guessing."],
    ["Where does Claude alone do better?",
      function () {
        var cause = row("cause"), fixed = row("fixed"), fl = row("false"), cost = row("cost");
        return "On naming the right cause (" + cause.verdict + " vs " + cause.baseline + ") and on fixes that were verified (" + fixed.verdict + " vs " + fixed.baseline +
          ") Claude alone does better. Verdict has fewer false “fixed” claims (" + fl.verdict + " vs " + fl.baseline + ") and costs less per incident (" + cost.verdict + " vs " + cost.baseline + ").";
      }],
    ["How would my team use this?",
      "You connect Verdict to your cluster and the Git repository that holds its configuration (it gets its own limited account: it can edit four kinds of settings, and can’t delete anything or read secrets). Your Prometheus Alertmanager sends it alerts. When something breaks, it sends an approval link showing the likely cause, the evidence, the exact change and the six safety checks, and you approve or reject with one click; known, low-risk fixes can be set to approve automatically when every check passes. Every incident gets a written report, every step is logged with its cost, and every change is a Git commit you can undo with one revert."],
    ["How was this tested?",
      function () {
        return "On " + VL.DATA.scoreboard.variants + " kinds of failure Verdict had never seen, compared with Claude fixing the same failures by itself. We wrote down what counts as success before running it. An earlier run had a bug in our test harness; we fixed it, reran Verdict, and publish both runs.";
      }],
    ["What are the small models (SIE)?",
      function () {
        return "SIE is a set of small models from Superlinked that read the evidence and power the safety check. With them switched off, Verdict’s fix rate dropped from " + row("fixed").verdict + " to 0%.";
      }],
    ["Is this page connected to a real cluster?",
      "No. Every replay on this page is a recording of a run on a test shop. Nothing here runs live or touches a cluster. To run it yourself, see “Use it”."]
  ];
  function faq() { return FAQ.map(function (f) { return [f[0], typeof f[1] === "function" ? f[1]() : f[1]]; }); }
  var CHIPS = [0, 1, 2, 3, 4].map(function (i) { return FAQ[i][0]; });
  var LIVE_SUGGEST = [0, 1, 2, 4].map(function (i) { return FAQ[i][0]; });

  function dollars(n) { return "$" + Number(n).toFixed(2); }
  function renderFoot() {
    if (chat.mode === "live" && chat.budget) {
      foot.textContent = "Answers by Claude from this page’s data. Budget left: " + dollars(chat.budget.left) + " of " + dollars(chat.budget.limit) + ".";
    } else if (chat.exhausted) {
      foot.textContent = "Live answers are used up for now. These answers come from this page’s data.";
    } else if (chat.mode === "checking") {
      foot.textContent = "Checking whether live answers are available…";
    } else {
      foot.textContent = "Offline answers, written from this page’s data.";
    }
  }
  function addMsg(kind, text) {
    var p = document.createElement("p");
    p.className = "msg " + kind;
    p.textContent = text;
    logEl.appendChild(p);
    logEl.scrollTop = logEl.scrollHeight;
    return p;
  }
  function showFaq(qn, a) {
    var m = addMsg("user", qn);
    addMsg("bot", a);
    suggestEl.classList.add("compact");
    logEl.scrollTop = m.offsetTop - 4;
  }
  function renderSuggest() {
    suggestEl.textContent = "";
    var items = chat.mode === "live" ? (chat.history.length ? [] : LIVE_SUGGEST.map(function (x) { return [x]; })) : faq();
    items.forEach(function (it) {
      var b = document.createElement("button");
      b.type = "button";
      b.textContent = it[0];
      b.addEventListener("click", function () {
        if (chat.mode === "live") { sendQuestion(it[0]); return; }
        showFaq(it[0], it[1]);
      });
      suggestEl.appendChild(b);
    });
    form.hidden = chat.mode !== "live";
    $("chat-empty").hidden = logEl.children.length > 0;
  }
  function refreshBudget() {
    return fetch("/api/budget", { cache: "no-store" }).then(function (r) {
      if (!r.ok) throw new Error("budget");
      return r.json();
    }).then(function (b) {
      chat.budget = b;
      chat.exhausted = !!b.live && b.left <= 0;
      chat.mode = b.live && !chat.exhausted ? "live" : "faq";
    }).catch(function () { chat.mode = "faq"; chat.budget = null; });
  }
  function setBusy(on) {
    chat.busy = on;
    send.disabled = on;
    input.disabled = on;
    logEl.setAttribute("aria-busy", String(on));
  }
  function sendQuestion(qn) {
    qn = qn.trim();
    if (!qn || chat.busy) return;
    chat.last = qn;
    addMsg("user", qn);
    input.value = "";
    var wait = addMsg("wait", "Thinking…");
    setBusy(true);
    suggestEl.textContent = "";
    $("chat-empty").hidden = true;
    var S = VL.player.state();
    fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question: qn, case: S.k ? S.k.c.id : null, history: chat.history.slice(-3) })
    }).then(function (r) {
      return r.json().then(function (b) { return { ok: r.ok, b: b }; });
    }).then(function (res) {
      if (res.b.budget) chat.budget = res.b.budget;
      if (res.ok) {
        wait.className = "msg bot";
        wait.textContent = res.b.answer;
        chat.history.push({ q: qn, a: res.b.answer });
      } else {
        fail(wait, res.b.error || "Something went wrong.", !res.b.exhausted && res.b.live !== false);
        if (res.b.exhausted) { chat.exhausted = true; chat.mode = "faq"; }
        if (res.b.live === false) chat.mode = "faq";
      }
    }).catch(function () {
      fail(wait, "Live answers aren’t available right now. Pick one of the questions below instead.", false);
      chat.mode = "faq";
      chat.budget = null;
    }).then(function () {
      setBusy(false);
      renderFoot();
      renderSuggest();
      if (chat.mode === "live") input.focus();
    });
  }
  function fail(el, text, retry) {
    el.className = "msg err";
    el.textContent = text;
    if (!retry) return;
    var b = document.createElement("button");
    b.type = "button"; b.className = "retry"; b.textContent = "Try again";
    b.addEventListener("click", function () { el.remove(); sendQuestion(chat.last); });
    el.appendChild(document.createTextNode(" "));
    el.appendChild(b);
  }

  function isSheet() { return window.innerWidth < 760; }
  function focusables() {
    return Array.prototype.slice.call(panel.querySelectorAll("button, input")).filter(function (el) {
      return !el.disabled && !el.hidden && !el.closest("[hidden]");
    });
  }
  function openChat(prefill, from) {
    prefill = typeof prefill === "string" ? prefill : "";
    if (chat.open) { if (prefill) answer(prefill); return; }
    chat.open = true;
    opener = from || document.activeElement;
    panel.inert = false;
    panel.classList.add("open");
    document.body.classList.add("ask-open");
    $("ask-btn").setAttribute("aria-expanded", "true");
    panel.setAttribute("aria-modal", String(isSheet()));
    if (isSheet()) $("main").inert = true;
    renderFoot();
    renderSuggest();
    var focusFirst = function () { var f = chat.mode === "live" ? input : focusables()[0]; if (f) f.focus({ preventScroll: true }); };
    focusFirst();
    refreshBudget().then(function () {
      renderFoot();
      renderSuggest();
      if (prefill) answer(prefill);
      if (chat.open) focusFirst();
    });
  }
  function answer(qn) {
    if (chat.mode === "live") { input.value = qn; input.focus(); return; }
    var hit = faq().filter(function (f) { return f[0] === qn; })[0];
    if (hit) showFaq(hit[0], hit[1]);
    $("chat-empty").hidden = true;
  }
  function closeChat() {
    if (!chat.open) return;
    chat.open = false;
    panel.classList.remove("open");
    panel.inert = true;
    document.body.classList.remove("ask-open");
    $("ask-btn").setAttribute("aria-expanded", "false");
    $("main").inert = false;
    if (opener && opener.focus && document.contains(opener)) opener.focus({ preventScroll: true }); else $("ask-btn").focus({ preventScroll: true });
  }

  function init() {
    panel = $("chat"); logEl = $("chat-log"); suggestEl = $("suggest"); form = $("chat-form");
    input = $("chat-input"); send = $("chat-send"); foot = $("chat-foot");
    $("ask-btn").addEventListener("click", function () { if (chat.open) closeChat(); else openChat("", $("ask-btn")); });
    var chipsEl = $("chips");
    CHIPS.forEach(function (qn) {
      var b = document.createElement("button");
      b.type = "button";
      b.textContent = qn;
      b.addEventListener("click", function () { openChat(qn, b); });
      chipsEl.appendChild(b);
    });
    $("chat-close").addEventListener("click", closeChat);
    form.addEventListener("submit", function (e) { e.preventDefault(); sendQuestion(input.value); });
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape" && chat.open && !e.defaultPrevented) { e.preventDefault(); closeChat(); }
    });
    panel.addEventListener("keydown", function (e) {
      if (e.key !== "Tab" || !isSheet()) return;
      var list = focusables();
      if (!list.length) return;
      var first = list[0], last = list[list.length - 1];
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    });
    /* keep the sheet above an on-screen keyboard */
    if (window.visualViewport) {
      var vv = window.visualViewport;
      var fit = function () { panel.style.setProperty("--kb", Math.max(0, window.innerHeight - vv.height - vv.offsetTop) + "px"); };
      vv.addEventListener("resize", fit); vv.addEventListener("scroll", fit);
    }
  }
  VL.ask = { init: init, open: openChat, close: closeChat };
})();
