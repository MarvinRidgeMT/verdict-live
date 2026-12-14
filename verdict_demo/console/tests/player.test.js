// node --test verdict_demo/console/tests/player.test.js (run by test_player_js.py)
// The player's DOM-free half (site/player.js): replay events, live feeding, offsets, cost text.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const SITE = path.join(__dirname, "..", "site");
const VP = require(path.join(SITE, "player.js"));
const box = { window: {} };
vm.runInNewContext(fs.readFileSync(path.join(SITE, "data.js"), "utf8"), box);
const DATA = box.window.VERDICT;

// The replay's event builder as PR #123 shipped it, to prove the shared one is unchanged.
function eventsBefore(c) {
  const log = c.log.filter((l) => !/^report\./.test(l.who) && !(l.stage === "harness" && /restores/i.test(l.summary)));
  const ev = [], inject = log.filter((l) => l.stage === "harness")[0];
  const rest = log.filter((l) => l.stage !== "harness");
  if (inject) ev.push({ t: inject.t, l: inject, stage: null });
  if (c.alerts.length && c.stages.alert !== "elsewhere") ev.push({ t: rest.length ? rest[0].t : 0, stage: "alert", alert: true });
  rest.forEach((l) => ev.push({ t: l.t, l: l, stage: VP.stageOf(l) }));
  ev.push({ t: ev.length ? ev[ev.length - 1].t : 0, end: true });
  return ev;
}

test("replay events are what the recorded player built, for every case", () => {
  assert.ok(DATA.cases.length >= 5);
  for (const c of DATA.cases) assert.deepEqual(VP.events(c), eventsBefore(c), c.id);
});

test("report lines and the harness restore line are hidden", () => {
  assert.equal(VP.hidden({ who: "report.source", stage: "evidence", summary: "read verdict.json" }), true);
  assert.equal(VP.hidden({ who: "platform", stage: "harness", summary: "Test harness restores the cluster" }), true);
  assert.equal(VP.hidden({ who: "platform", stage: "harness", summary: "Test harness injects the fault" }), false);
  assert.equal(VP.hidden({ who: "sie.decide", stage: "evidence", summary: "system_one ok" }), false);
});

function liveRun(c, lines, from, total, status) {
  return { id: "run-0123456789ab", from: from, next: from + lines.length, total: total, status: status, lines: lines, case: c };
}

test("live feeding in chunks gives the same events as the replay", () => {
  const c = DATA.cases.filter((k) => k.id === "live-oom")[0];
  const log = c.log, want = VP.events(c), st = {}, got = [];
  for (let i = 0; i < log.length; i += 7) {
    const chunk = log.slice(i, i + 7), done = i + 7 >= log.length;
    got.push(...VP.feed(st, liveRun(c, chunk, i, Math.min(i + 7, log.length), done ? "finished" : "running")));
  }
  assert.deepEqual(got.map((e) => [e.t, e.stage, !!e.alert, !!e.end, e.l && e.l.summary]),
    want.map((e) => [e.t, e.stage, !!e.alert, !!e.end, e.l && e.l.summary]));
  assert.equal(st.next, log.length);
});

test("live feeding ignores repeats and only ends once every line is in", () => {
  const c = DATA.cases.filter((k) => k.id === "live-oom")[0];
  const st = {};
  assert.equal(VP.feed(st, liveRun(c, c.log.slice(0, 3), 0, 3, "running")).length > 0, true);
  assert.deepEqual(VP.feed(st, liveRun(c, c.log.slice(0, 3), 0, 3, "running")), []); // same lines again
  assert.deepEqual(VP.feed(st, liveRun(c, [], 3, 10, "finished")), []); // finished, 7 lines still to come
  const tail = VP.feed(st, liveRun(c, c.log.slice(3, 10), 3, 10, "finished"));
  assert.equal(tail[tail.length - 1].end, true);
  assert.deepEqual(VP.feed(st, liveRun(c, [], 10, 10, "finished")), []); // ends once
});

test("the alert waits until the case knows its alerts", () => {
  const c = { alerts: [], stages: {}, causes: [] };
  const st = {};
  const row = (t, who) => ({ t: t, who: who, stage: "evidence", summary: "x" });
  let ev = VP.feed(st, liveRun(c, [row(1, "evidence")], 0, 1, "running"));
  assert.equal(ev.some((e) => e.alert), false);
  c.alerts = [{ name: "HighErrorRate", service: "frontend" }];
  ev = VP.feed(st, liveRun(c, [row(2, "sie.extract")], 1, 2, "running"));
  assert.equal(ev[0].alert, true);
  assert.equal(ev[0].t, 2);
});

test("offsets ask for each run from where the page got to", () => {
  assert.equal(VP.offsets({}), "");
  assert.equal(VP.offsets({ "run-aaaaaaaaaaaa": { next: 12 }, "run-bbbbbbbbbbbb": {} }), "run-aaaaaaaaaaaa:12,run-bbbbbbbbbbbb:0");
});

test("SIE calls show model time and cost; small costs keep their digits", () => {
  assert.equal(VP.costText(0), "$0");
  assert.equal(VP.costText(0.00012), "$0.00012");
  assert.equal(VP.costText(0.00010472), "$0.000105");
  assert.equal(VP.costText(1.234), "$1.23");
  assert.equal(VP.callText({ who: "sie.decide", tokens: 374, ms: 135, cost: 0.000105 }), " · 374 tok · 135 ms · $0.000105");
  assert.equal(VP.callText({ who: "sie.embed", tokens: 0, cost: 0.0001 }), " · $0.0001");
  assert.equal(VP.callText({ who: "sie.decide", tokens: 0, ms: 116091, cost: 0.0001 }), " · 116.1 s · $0.0001");
  assert.equal(VP.callText({ who: "gate", tokens: 0, cost: 0 }), "");
});

test("the map model marks the gate's target for a live blocked case", () => {
  const m = VP.model({ alerts: [{ name: "HighErrorRate", service: "frontend" }], causes: [], targets: ["NetworkPolicy/boutique/productcatalogservice"] });
  assert.deepEqual(m, { down: ["frontend"], cause: [], target: ["catalog"] });
});
