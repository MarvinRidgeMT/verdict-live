---
name: Verdict Console
description: A graphite playback instrument. The recorded incident is the first screen; one persistent service map, one timeline, one clock.
colors:
  canvas: "#090C10"
  raised: "#11171E"
  raised-2: "#161D26"
  well: "#06080B"
  text: "#F3F6FA"
  supporting: "#ADB9C8"
  dim: "#8794A5"
  seam: "rgba(173,185,200,.14)"
  seam-strong: "rgba(173,185,200,.28)"
  interactive: "#79B8FF"
  verified: "#5FD4A0"
  asked: "#F2B450"
  blocked: "#FF7A6B"
  rolled-back: "#B79CFF"
typography:
  display: "Instrument Sans, variable weight and width, set at width 84-88%, weight 600"
  body: "Instrument Sans 16-18px, weight 400-500"
  data: "JetBrains Mono 12-15px with tabular numerals (log, clock, values, service names)"
  files: "site/fonts/*.woff2, self-hosted, SIL OFL 1.1; system fallbacks are tested"
rounded:
  control: "7-8px"
  panel: "9-10px"
  tag: "5px"
---

# Design system: Verdict Console (v10)

v10 replaces the v9 page and its 3D monitor-and-tower scene. The idea is that the incident is the hero: the first screen is the recorded out-of-memory case, paused at a meaningful moment, and pressing **Play incident** opens that same diagram into the full replay. Nothing on the page is a live cluster and every label says so.

What did not change: every number comes from `site/data.js` (built by `build.py` from `docs/examples/*` and `scoreboard.json`), the anchors `#overview #demo #how #use #examples #results #ask` still work, and `/api/budget` and `/api/chat` are untouched.

## 1. Structure

One page, six parts.

1. **Console** (`#overview`, `#demo`). A full-height frame with three regions: left pane, service map, timeline rail. It has two modes on the same DOM.
   - `overview`: the left pane holds the headline, the two actions and three figures from the scoreboard. The map camera is framed on the failing service.
   - `replay`: the left pane holds the case picker, the current step, the outcome summary and the run log. The camera widens to all 11 services and a tray opens under the map with safety checks, the change and the proof.
   - `#demo` opens replay mode directly. `#overview` returns to the overview and keeps the case and position.
2. **How it decides** (`#how`): one branching diagram (known problem by code and small models, new problem by Claude, shared safety, approval and verify) and five rows that each open a representative recording.
3. **Use it** (`#use`): four setup steps, one example approval page (a picture, enlargeable, never a control), and the exact commands.
4. **Recordings** (`#examples`): all seven recordings, two end-to-end laptop runs grouped apart from five earlier examples. Selection is shared with the console.
5. **Results** (`#results`): one comparison of Verdict and Claude alone. Rows where Claude alone is better come first and get the same size.
6. **Questions** (`#ask`) and the footer. Ask is a side panel on desktop and a sheet on phones.

Below 1000px the console stacks: copy, map, rail, then figures in overview; head, map, tray, sticky rail, log in replay.

## 2. Colour and shape

Graphite canvas, silver type, one blue for anything interactive or selected. Four outcome colours, and each one always comes with its own shape and a word, so colour is never the only signal.

| Meaning | Colour | Shape | Word |
|---|---|---|---|
| Verified recovery | mint | filled circle with check | Fixed, healthy again |
| Asked a person | amber | rounded square with question mark | Asked a person |
| Blocked or failing | coral | octagon with bar (blocked), triangle (symptoms) | Blocked, errors |
| Rolled back | violet | counter-clockwise arrow | Rolled back |
| Likely cause | blue | diamond | likely cause |

Stage states on the rail use rings: empty (not yet), ring with dot (now), ring with check (done), dashed ring (not reached, or not part of this recording).

## 3. The mark

A signal line that branches and folds into a V (`img/favicon.svg`, symbol `#mark`). One colour, readable at 16px. The same V is the timeline playhead (`#i-v`), and the chamfered 45-degree trace it is drawn with is how every connection on the map, every stage tap on the rail and the "How it decides" diagram are drawn.

## 4. The map

- The 11 services of Online Boutique in three planes: entry, services, dependencies. Edges are the real call graph (`VL.map.EDGES`); no edge is added for effect.
- An edge is marked only when the service being called is failing, or both ends are part of the incident.
- Two layouts from one description: wide (764x478) and tall (364x484, used when the pane is under 560px). The camera is the SVG viewBox; overview and replay are two framings of the same drawing.
- Selecting a service outlines it in blue, lights its connections, opens a card with what the recording says about it, and marks the log lines that mention it. Selecting such a log line does the reverse.

## 5. Type and surface

- Headline 60-72px on desktop (clamped by height so 1280x720 fits), 36-46px on phones. Section titles 30-50px. Prose 16-18px. Log 13px, 12.5px on phones.
- Tabular numerals everywhere a number can change.
- Panels are separated by 1px seams, not by cards. Radii stay between 5 and 10px.
- No gradient text, glow, particles or count-up numbers.

## 6. Motion

One clock: `VL.player` holds the event index and replay position; the rail, log, map, tray and clock all render from it. There is one `requestAnimationFrame` loop and no second timer.

| What | Duration | Easing |
|---|---|---|
| Press | 100ms | ease-out |
| Hover, focus, nav underline | 160ms | ease-out |
| New log entry | 140ms | fade and 3px settle |
| Case or evidence switch | 220ms | `cubic-bezier(.65,0,.35,1)` |
| Active stage or service | 280ms | ease-out |
| Ask panel, details, phone sheet | 280ms in, 220ms out | `cubic-bezier(.22,1,.36,1)` in |
| Overview to replay | 500ms camera, copy out 170ms, panes in 300ms after 150ms | camera cubic in-out |

Rules: transforms, opacity and the viewBox only. Everything can be interrupted. The log follows playback only while the reader is at the end; otherwise a "Jump to latest" button appears. Playback pauses when the tab is hidden. There are no ambient loops. With `prefers-reduced-motion` or `?static=1` every change is instant, nothing autoplays and Play shows the finished recording at once.

## 7. Honesty rules

- "Recorded preview" and "Recorded run / Not a live cluster" are always on the map. The approval page is labelled as an example picture.
- Stages a recording never reached are drawn as not reached; stages that happened outside a recording say "not part of this recording".
- Waits are shortened in the replay and drawn as hatched stretches on the timeline; the readout says by how much. Log lines keep their original timestamps.
- The outcome panel states which clock each time is on (see the note on intervals in the PR that introduced v10).
- Results use zero-based bars, units, a direction label per row and "not measured" where the baseline has no value.

## 8. Files

- `site/index.html`: markup and the SVG symbol sprite.
- `site/assets/verdict.css`: all styles.
- `site/assets/core.js` (data helpers, wording), `map.js` (topology, camera), `player.js` (the single clock, rail, log, tray, outcome), `sections.js` (recordings, results), `ask.js` (Ask panel, FAQ fallback), `main.js` (routing, nav, tooltips, copy, dialog). Classic scripts sharing `window.VL`; no build step, no framework.
- `site/fonts/`: two variable fonts and their licences.
- `site/data.js`: generated, do not edit.

The v9 scene (`rig.js`, `vendor/three*.js`, `img/rig.svg`) is removed; nothing loads WebGL.
