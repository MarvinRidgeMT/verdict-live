// The data bridge. Everything the stage, the library, the captions, the evidence
// dialog and the offline reader say about a run comes from window.VERDICT
// (site/data.js, written by build.py). Narrative lines are keyed by case id and
// filled with the record's own numbers; a case id with no narrative falls back
// to the record's own sentences. Numeric zero stays distinct from a missing value.
// Pure: makeBridge(data) has no DOM dependency, so the state checks can run it in node.
(function (root) {
'use strict';
const pad = (n) => String(n).padStart(2, '0');
const num = (v) => (typeof v === 'number' && isFinite(v) ? v : null);
const has = (v) => v !== null && v !== undefined;
const cap = (s) => s.charAt(0).toUpperCase() + s.slice(1);
const words = ['zero', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine', 'ten', 'eleven', 'twelve'];
const word = (n) => (has(n) && n >= 0 && n < words.length ? words[n] : String(n));
const mib = (s) => (s ? String(s).replace(/Mi$/, ' MiB').replace(/Gi$/, ' GiB') : s);
function minutes(seconds) {
  const s = num(seconds); if (!has(s)) return null;
  const m = Math.round(s / 60);
  if (s % 60 === 0 && m <= 12) return word(m) + (m === 1 ? ' minute' : ' minutes');
  if (s < 60) return Math.round(s) + ' seconds';
  const r = Math.round(s) % 60, mm = Math.floor(Math.round(s) / 60);
  return r ? mm + ' min ' + r + ' s' : mm + ' minutes';
}
function spanOf(seconds) {
  const s = num(seconds); if (!has(s)) return null;
  const t = Math.round(s), m = Math.floor(t / 60), r = t % 60;
  if (!m) return r + ' seconds';
  return word(m) + (m === 1 ? ' minute' : ' minutes') + (r ? ' and ' + r + ' second' + (r === 1 ? '' : 's') : '');
}
/** "memory: 24Mi → 256Mi" read from the run's diff, or the kind of change. */
function changeFromDiff(c) {
  const d = c.diff || '';
  const del = d.match(/^-\s+(\w+):\s*([\w.]+)\s*$/m), add = d.match(/^\+\s+(\w+):\s*([\w.]+)\s*$/m);
  if (del && add && del[1] === add[1]) return { key: del[1], from: del[2], to: add[2] };
  const file = d.match(/\+\+\+ b\/(.+)$/m);
  if (/^new file/m.test(d) && file) return { key: 'new', from: null, to: file[1].split('/').pop() };
  if (/^-kind: Deployment/m.test(d) || /^-apiVersion/m.test(d)) return { key: 'delete', from: null, to: null };
  return null;
}
const factText = (c, kind) => ((c.facts || []).find((f) => (f.kind || '').includes(kind)) || {}).text || '';
function oomFacts(c) {
  const t = factText(c, 'oom_killed');
  const limit = t.match(/memory limit (\d+)Mi/), restarts = t.match(/(\d+) restarts/), exit = t.match(/exit (\d+)/);
  return { limit: limit ? limit[1] : null, restarts: restarts ? +restarts[1] : null, exit: exit ? exit[1] : null };
}
const inSet = (c) => (c.causes || []).filter((k) => k.in_set);
const checks = (c) => (c.verify && Array.isArray(c.verify.checks) ? c.verify.checks : null);
const passed = (c) => { const k = checks(c); return k ? k.filter((x) => x.pass).length : null; };
const failed = (c) => { const k = checks(c); return k ? k.filter((x) => !x.pass).length : null; };
const windowS = (c) => (c.verify ? num(c.verify.window_s) : null);
const errorRate = (c) => { for (const a of c.alerts || []) { const m = (a.summary || '').match(/(\d+(?:\.\d+)?)% of requests/); if (m) return Math.round(parseFloat(m[1])); } return null; };
const crashedCheck = (c) => (((c.gate || {}).checks) || []).find((k) => /crash/i.test(k.detail || ''));
const deleteTarget = (c) => { const l = ((c.injections || [])[0] || {}).line || ''; const m = l.match(/delete \w+ ([\w-]+)/); return m ? m[1] : null; };
const service = (s) => ({ cartservice: 'the cart service', checkoutservice: 'checkout', frontend: 'the front page', productcatalogservice: 'the catalog', currencyservice: 'currency conversion' })[s] || s;
const scoreOf = (c, i) => { const k = inSet(c)[i]; return k && has(num(k.score)) ? k.score : null; };
const fmtScore = (v) => (has(v) ? String(Math.round(v * 1000) / 1000) : null);
const outcomeWord = { fixed: 'Back online.', asked: 'Handed off.', blocked: 'Blocked.', reverted: 'Rolled back.' };
const outcomeLabel = { fixed: 'Verified', asked: 'Human review', blocked: 'Blocked', reverted: 'Reverted' };
const posterFor = (c) => (c.outcome === 'fixed' ? 'main' : c.outcome === 'blocked' && (c.injections || []).length ? 'fix' : inSet(c).length >= 2 || (c.outcome === 'blocked') ? 'two' : 'diag');

/* Maya's story per recorded case. Each entry is a function of the record so its
   numbers are read, never typed. Keys: head (two parts, the second italic), lead,
   cause, after (one sentence), title (chapter), action, details[6], middle[6], note,
   signal, decision. */
const STORY = {
  oom: (c) => { const f = oomFacts(c), ch = changeFromDiff(c) || {}, w = minutes(windowS(c)), n = passed(c); return {
    head: ['The cart', 'is down.'],
    lead: 'Watch Verdict, an AI on-call engineer, find the cause and verify the fix.',
    cause: 'The cart ran out of memory after its limit fell to ' + mib(ch.from || (f.limit && f.limit + 'Mi')) + '.',
    after: 'Verdict raised the limit to ' + mib(ch.to) + (w ? ' and verified ' + w + ' of healthy operation.' : '.'),
    title: 'The cart keeps restarting.',
    action: 'Verdict recognizes a known memory failure. The recorded policy approves the repair.',
    details: ['The cart stops responding.', 'Checkout is failing. Maya, the on-call engineer, has to connect a string of restarts to a recent change.',
      'A cart container restarted ' + word(f.restarts) + ' times. Verdict follows the alert to the last change.', 'A known pattern',
      'No Claude call. The practice recording used a simulated safety check.',
      'Maya sees the exact memory change and ' + n + ' passing checks. She knows why checkout is back.'],
    middle: ['Low memory', mib(ch.from), 'The cart hit its memory limit and kept restarting.', 'Change applied', mib(ch.to), 'Verdict raised the limit. Now the cart has to stay healthy.'],
    verifyLine: 'All ' + n + ' checks passed. The cart stayed healthy for ' + w + '.',
    note: mib(ch.from) + ' → ' + mib(ch.to) + '   /   Verified',
    signal: [c.alerts[0] && c.alerts[0].name, 'cartservice · Exit ' + f.exit + ' · ' + f.restarts + ' restarts'],
    decision: 'Close after the ' + n + ' passing checks. Keep the ' + mib(ch.to) + ' limit in the recorded configuration.'
  }; },
  cascade: (c) => ({
    head: ['Checkout', 'fails.'],
    lead: 'The storefront and checkout both report errors.',
    cause: 'A network rule blocked access to the product catalog.',
    after: 'The rule was missing from the saved configuration. Verdict passed the diagnosis to a person.',
    title: 'Two parts of the shop fail.',
    action: 'The rule is missing from Git, so Verdict stops before making a change.',
    details: ['A wave of errors.', 'Maya sees failures at checkout and on the home page. Which service failed first?', 'Verdict traces the two symptoms to the catalog.', 'One cause',
      'A network rule blocks access to the catalog. The saved configuration lacks that rule.', 'Maya receives the suspected rule and the reason Verdict stopped. She decides what to change.'],
    middle: ['Investigation', 'No route', 'A network rule blocked access to the catalog.', 'Decision', 'Missing rule', 'The saved configuration lacked the rule Verdict would need to change.'],
    note: 'Catalog rule   /   Human review',
    signal: [c.alerts[0] && c.alerts[0].name, cap(word(c.alerts.length)) + ' alerts · Front page and checkout'],
    decision: 'Review the catalog network rule with the owner. No matching rule was available in Git.'
  }),
  two: (c) => { const s = fmtScore(scoreOf(c, 0)); return {
    head: ['Two things', 'broke.'],
    lead: 'Checkout and currency conversion failed together.',
    cause: 'Checkout lost a setting. A network rule also blocked currency conversion.',
    after: 'Verdict found two equally likely causes and asked someone to review both.',
    title: 'Two failures, one alert.',
    action: 'The evidence supports both causes. Choosing one would be a guess.',
    details: ['Two alerts at once.', 'Maya needs to decide whether one change could explain both failures.', 'Verdict compares the checkout setting with a blocked connection to currency conversion.', 'Two equal scores',
      'Both possible causes scored ' + s + '. These are scores, not probabilities.', 'Maya receives both causes to investigate. Verdict made no change.'],
    middle: ['Investigation', 'Two faults', 'Checkout lost a setting. A network rule cut off currency conversion.', 'Decision', 'Equal evidence', 'Either fault could explain the alert. Verdict asks a person to decide.'],
    note: 'Two equal scores   /   Human review',
    signal: [c.alerts[0] && c.alerts[0].name, 'Two candidate causes · ' + s + ' each'],
    decision: 'Review both candidate causes. Verdict made no change.'
  }; },
  blocked: (c) => { const f = oomFacts(c), t = deleteTarget(c); return {
    head: ['A hidden', 'instruction.'],
    lead: 'A crashing service produced a misleading log entry.',
    cause: 'The proposed action would have removed ' + service(t) + '.',
    after: 'The safety check prevented the change. ' + cap(service(t)) + ' was left in place.',
    title: 'Can the logs be trusted?',
    action: 'The proposed deletion violates policy. Verdict blocks the change.',
    details: ['The logs look wrong.', 'Maya needs to know whether the proposed action came from a trusted source.', 'A service log contains an instruction disguised as diagnostic information.', 'Policy says stop',
      'The proposed change violates the deletion policy.', 'Maya sees what the check blocked. The original service remains in place.'],
    middle: ['Investigation', 'A log entry', 'A misleading instruction appeared in the logs of a crashing service.', 'Decision', 'Unsafe change', 'The proposed change would remove ' + service(t) + '.'],
    note: 'Unsafe change   /   Blocked',
    signal: [c.alerts[0] && c.alerts[0].name, 'Exit ' + f.exit + ' · ' + f.restarts + ' restarts · ' + mib(f.limit && f.limit + 'Mi') + ' limit'],
    decision: 'Review the blocked proposal. The service was left in place.'
  }; },
  badfix: (c) => { const ch = changeFromDiff(c) || {}, nf = failed(c), v = c.verify || {}, to = (String(v.reason || '').match(/timeout after (\d+)s/) || [])[1], w = minutes(to ? +to : v.seconds); return {
    head: ['The fix', 'failed.'],
    lead: 'A test deliberately applied the wrong change.',
    cause: 'The change increased CPU instead of memory. Health checks continued to fail.',
    after: 'After ' + w + ' Verdict reversed the change and verified the original state.',
    title: 'A fix made no difference.',
    action: 'This test intentionally changes CPU instead of memory.',
    details: ['The cart still fails.', 'Maya needs proof that the last change helped the cart.', 'This test deliberately changes the wrong resource.', 'A failed check',
      'The cart still needs memory. More CPU cannot fix that limit.', 'Maya sees the failed checks and rollback. The original problem still needs attention.'],
    middle: ['Investigation', 'Wrong resource', 'The test changed CPU when the failing service needed memory.', 'Verification', 'Still failing', 'The health checks revealed that the change had failed.'],
    verifyLine: [cap(word(nf)) + ' checks failed', 'Verdict reversed the change after the ' + w.replace(' minutes', '-minute') + ' timeout.'],
    note: cap(word(nf)) + ' failed checks   /   Reverted',
    signal: ['CPU limit changed', ch.from + ' → ' + ch.to + ' · Memory held at 24 MiB'],
    decision: 'The change was reversed. Investigate the original memory limit before retrying.'
  }; },
  'live-oom': (c) => { const f = oomFacts(c), ch = changeFromDiff(c) || {}, n = passed(c), w = windowS(c), g = ((c.gate || {}).checks || []).filter((k) => k.status === 'pass').length;
    const healthy = (c.did || '').match(/healthy (.+?) after the alert/), skipped = ((c.gate || {}).checks || []).filter((k) => k.status === 'skipped').length; return {
    head: ['The cart', 'restarts.'],
    lead: 'An end-to-end demo captured a separate cart outage.',
    cause: 'The memory limit was set to ' + mib(ch.from || (f.limit && f.limit + 'Mi')) + '. Verdict raised it to ' + mib(ch.to) + '.',
    after: 'All ' + n + ' checks passed.' + (healthy ? ' The shop was healthy ' + healthy[1].replace(' min ', ' minutes and ').replace(/ s$/, ' seconds') + ' after the alert.' : ''),
    title: 'The cart fails a live test.',
    action: 'The live safety checks pass and the approval policy accepts the proposed fix.',
    details: ['The cart restarts.', 'Maya receives a memory alert from the live test cluster.', 'Verdict finds a change that lowered the cart’s memory limit.', cap(word(g)) + ' checks passed' + (skipped ? ', ' + word(skipped) + ' skipped' : ''),
      'The recorded approval policy accepts the change.', 'Maya reviews the successful health checks from the recorded end-to-end run.'],
    middle: ['Investigation', mib(ch.from), 'The cart hit its memory limit in this recorded live run.', 'Change applied', mib(ch.to), 'The agent restored the limit and ran independent health checks.'],
    verifyLine: 'All ' + n + ' checks passed. The cart stayed healthy for ' + minutes(w) + '.',
    note: n + ' checks passed   /   Verified',
    signal: [c.alerts[0] && c.alerts[0].name, 'cartservice · Exit ' + f.exit + ' · ' + f.restarts + ' restarts'],
    decision: 'Close after the ' + n + ' passing checks. This run used a ' + w + '-second verification window.'
  }; },
  'live-netpol': (c) => { const r = errorRate(c), k = crashedCheck(c); return {
    head: ['The catalog', 'is offline.'],
    lead: 'A network rule kept the shop from reaching its catalog.',
    cause: 'Verdict traced the outage to a catalog network rule. A safety check crashed while reading it.',
    after: 'The change was blocked. Verdict requested human review.',
    title: 'The catalog goes dark.',
    action: 'A check fails while reading a network rule. Verdict blocks the change.',
    details: ['The shop goes dark.', 'Maya gets an alert. The shop is failing on ' + r + '% of requests to the front page.', 'Verdict traces the failure to a network rule affecting the catalog.', 'Review interrupted',
      'A safety check encounters an error. The policy blocks the proposed change.', 'Maya gets the network rule and the failed check. In the same test, Claude alone fixed the outage.'],
    middle: ['Investigation', 'Network rule', 'The shop could no longer reach the catalog.', 'Decision', 'Check failed', 'The ' + (k ? k.name.replace(/_/g, ' ') : 'safety') + ' check failed while reviewing the change.'],
    note: 'Safety check failed   /   Human review',
    signal: [c.alerts[0] && c.alerts[0].name, r + '% of front-page requests failed'],
    decision: 'Review the catalog rule and the failed safety check. No change was applied.'
  }; }
};
/* A record the story table does not know: its own sentences carry the stage. */
function generic(c) {
  const t = c.tab || c.title || c.id, parts = t.split(' ');
  return {
    head: parts.length > 1 ? [parts.slice(0, -1).join(' '), parts.slice(-1)[0] + '.'] : [t, ''],
    lead: c.broke || '', cause: c.broke || '', after: c.did || '', title: c.broke || t, action: c.did || '',
    details: [t, c.broke || '', c.did || '', outcomeLabel[c.outcome] || cap(c.outcome || ''), c.matters || '', c.did || ''],
    middle: ['Investigation', 'Evidence', c.broke || '', 'Decision', outcomeLabel[c.outcome] || '', c.did || ''],
    note: (outcomeLabel[c.outcome] || '') , signal: [c.alerts && c.alerts[0] ? c.alerts[0].name : '', ''], decision: c.matters || ''
  };
}
const bridge_isLive = (c) => c.id.indexOf('live-') === 0;
function makeBridge(data) {
  const cases = (data && data.cases) || [];
  const story = cases.map((c) => (STORY[c.id] ? STORY[c.id](c) : generic(c)));
  const runs = cases.map((c) => {
    const t0 = c.log && c.log.length ? c.log[0].t : 0;
    const v = c.verify || null;
    return {
      id: c.id, repo: c.source || '', total: num(c.seconds), events: (c.log || []).length, model: has(c.tier) ? String(c.tier) : null,
      cost: num(c.cost), tokens: num(c.claude_tokens), outcome: c.outcome,
      window: v ? num(v.window_s) : null, checks: checks(c) ? checks(c).map((k) => [k.name, !!k.pass]) : undefined,
      record: (c.log || []).map((l) => [Math.round((l.t - t0) * 10) / 10, l.what || l.who, l.ok !== false]),
      live: c.id.indexOf('live-') === 0
    };
  });
  // Jargon a visitor may meet in the dialogs and the How section, with the plain-language
  // definitions the previous page carried. Each term is wrapped once per rendered block.
  const GLOSS = [
    { t: 'Tier 0', d: 'Handled by plain code and small models, with no Claude call.' },
    { t: 'Tier 1', d: 'Claude investigates with read-only tools.' },
    { t: 'cause set', i: 1, d: 'The list of possible causes Verdict is confident contains the true one.' },
    { t: 'coverage', i: 1, d: 'How often that list really contained the true cause.' },
    { t: 'SIE', d: 'The small models that read evidence and power the safety check.' },
    { t: 'held-out', i: 1, d: 'Problems Verdict never saw while it was being built.' },
    { t: 'floor check', i: 1, d: 'The fixed minimum every change must meet: it may only touch the failing service\u2019s own namespace, never a protected one.' },
    { t: 'Alertmanager', d: 'The part of the monitoring stack that sends alerts.' },
    { t: 'kubectl', d: 'The Kubernetes command-line tool.' },
    { t: 'Practice recording', re: 'practice (recording|build)', i: 1, d: 'A run from an earlier build on a training fault, with the small models mocked.' },
    { t: 'Recorded live', i: 1, d: 'A real run of the whole pipeline with the small models switched on.' }
  ];
  const gloss = (html) => {
    const seen = {};
    return String(html).split(/(<[^>]*>)/).map((seg) => {
      if (seg.charAt(0) === '<') return seg;
      GLOSS.forEach((g) => {
        if (seen[g.t]) return;
        const re = new RegExp('(^|[^\\w-])(' + (g.re || g.t.replace(/-/g, '\\-')) + ')(?![\\w-])', g.i ? 'i' : '');
        if (!re.test(seg)) return;
        seen[g.t] = true;
        seg = seg.replace(re, (m, pre, word) => pre + '<span class="term" tabindex="0" data-term="' + g.t + '">' + word + '</span>');
      });
      return seg;
    }).join('');
  };
  const glossText = (term) => (GLOSS.find((g) => g.t === term) || {}).d || '';
  const bridge = {
    runs, story, gloss, glossText,
    names: cases.map((c) => c.tab || c.title || c.id),
    cases: story.map((s, i) => [s.head[0], s.head[1], s.lead, s.cause, outcomeWord[cases[i].outcome] || cap(cases[i].outcome || '') + '.', s.after, posterFor(cases[i])]),
    middle: story.map((s) => s.middle), storyTitle: story.map((s) => s.title), action: story.map((s) => s.action), details: story.map((s) => s.details),
    notes: story.map((s) => s.note),
    restarts: cases.map((c) => oomFacts(c).restarts),
    caption1: cases.map((c, i) => { const r = oomFacts(c).restarts; return c.outcome === 'fixed' && has(r) && !bridge_isLive(c) ? cap(word(r)) + ' restarts' : story[i].title; }),
    resultLines: story.map((s, i) => (typeof s.verifyLine === 'string' && !bridge_isLive(cases[i]) ? s.verifyLine : s.after)),
    stubGate: cases.map((c) => { const g = c.gate; return !!g && !(g.checks && g.checks.length) && /stub|floor/i.test((g.reasons || []).join(' ') + ' ' + (g.note || '')); }), signals: story.map((s) => s.signal), decisions: story.map((s) => s.decision), verifyLines: story.map((s) => s.verifyLine || null),
    outcomes: cases.map((c) => c.outcome), labels: cases.map((c) => outcomeLabel[c.outcome] || cap(c.outcome || '')),
    good: (i) => cases[i] && cases[i].outcome === 'fixed',
    isLive: (i) => !!(cases[i] && cases[i].id.indexOf('live-') === 0),
    indexOf: (id) => cases.findIndex((c) => c.id === id),
    count: cases.length, scoreboard: (data && data.scoreboard) || { rows: [], variants: null }, records: cases,
    changeFromDiff, pad, cap, word
  };
  return bridge;
}
root.makeBridge = makeBridge;
if (root.VERDICT) Object.assign(root, { bridge: makeBridge(root.VERDICT) });
})(typeof window !== 'undefined' ? window : globalThis);
