# Studio redesign: plan and progress

Branch `claude/verdict-studio-redesign-5ffb0c`, started 2026-12-15. Brief: `docs/design/studio-brief.md`. References: `docs/design/references/` (downsized copies of the supplied Art and Frames; the prototype, video and originals live outside the repo). Before-screenshots of the deployed site: `docs/design/shots/before-*.png`.

## Scope and sizing

Whole-site redesign of `verdict_demo/console/site/` (one page, no component family to inherit from; the supplied Art frames are the named reference). Everything else is untouched: `build.py` keeps generating `data.js`, `serve.py` keeps serving `/api/budget` and `/api/chat`, Abhinav's and Sid's directories are not edited.

## Design plan

**Subject.** An on-call engineer for Kubernetes that fixes outages and proves it. The one physical idea: a softly bevelled stack of brushed titanium (base, board, glass layer, lid) with a small etched V, lit from the upper right by a cool blue-steel key light and by one low warm amber reflection. A fine orbital arc passes behind and in front of it. Hardware never looks broken; the stack opens, a glass tile catches the light while Verdict reads evidence, the seam turns mint only once an independent health check has passed.

**Palette** (from the brief, used exactly):
- page `#07080B`, deep panel `#0B0D12`
- ivory `#FAF7EF` text and primary actions
- silver `#C0C4CC` supporting text and hairlines (dimmer `rgba(192,196,204,.22)` for rules)
- amber `#FFAE52` active selection, the moving light, the alert seam
- mint `#81F3C8` only for an independently verified recovery; always paired with the word "Verified"

**Type.**
- DM Sans (variable, self-hosted) for everything by default; large headings at weight 700 with tight tracking (the reference art sets them bold; the first build used 300 and the creative-director review called it out).
- Bodoni Moda italic for one short phrase per large heading ("is down.", "Back online.") and nothing else.
- DM Mono for incident numbers, labels, code, timestamps and metrics; upright figures in tables; value and unit never wrap.
- Scale: 11 / 13 / 15 / 18 / 24 / 36 / 56 / 88 px (clamped with vw on the two largest).

**Layout.**
```
┌ masthead 10vh ───────────────────────────────────────────┐
│ VERDICT                 Incidents  How it works  Results  Setup  Ask Verdict │
├──────────────────────────────────────────────────────────┤
│ 01 / 07  OUT OF MEMORY                                   │
│ The cart                         ╭──── titanium stack ───╮│
│ is down.  (italic)               │  orbital arc, ~70% vw ││
│ copy, two buttons                ╰───────────────────────╯│
│ ○ 01 / OUT OF MEMORY ───── scrubber ───── CONDENSED REPLAY│
└──────────────────────────────────────────────────────────┘
```
Wordmark and hero copy share a 5.5vw left inset. Copy is left aligned; the Ask composer is the one centred composition. The 3D scene is one persistent fixed canvas; each section declares a shot (camera, pose, light, how open the stack is) and scrolling between sections tweens 700–1000 ms with ease-then-settle. On phones the stack sits above the copy.

**Principles.** One object, many states. Every state has a word next to it. Numbers come from `data.js`, never typed in. Motion answers the visitor (play, seek, select, open); the only self-starting motion is the replay once the visitor presses Play, plus the light that moves during a camera move. Nothing autoplays audio, nothing locks scroll.

**Review against the brief / generic tells.** The brief pins palette, type, the object and the layout, so they are followed exactly. Where the brief left things open: no cards-with-shadows kit (sections are separated by space and one hairline); no all-caps eyebrow on every heading (only the mono incident labels the brief asks for, e.g. `01 / DIAGNOSIS`); no "→" on buttons except the single evidence link the Frame shows; numbering only where the content is a sequence (incident 01/07, the four How-it-works layers, the four setup commands).

## Architecture

- `index.html`: shell, masthead, sections (`#home`, `#evidence`, `#incidents`, `#how`, `#results`, `#setup`, `#ask`), inline static SVG of the stack for no-WebGL / reduced motion / `?static=1`.
- `css/tokens.css`, `css/site.css`, `css/sections.css`.
- `js/main.js` (boot, router, scroll-spy, nav), `js/tween.js` (eased tweens with cancellation), `js/scene.js` (three.js stack; lazy import of the vendored build), `js/text.js` (stage descriptions, jargon glossary, sentence builders carried over from the previous page), `js/replay.js` (timeline from `data.js` log events; play/pause/seek/speed/prev/next/skip), `js/evidence.js`, `js/incidents.js`, `js/how.js`, `js/results.js`, `js/setup.js`, `js/ask.js`.
- URL state: `#incident/<id>?t=<seconds>&i=<event>` for the replay (Back restores run, time and the exact event), `#evidence/<id>`, `#incidents`, `#how`, `#results`, `#setup`, `#ask`.

## Progress log

- 2026-12-15: references studied (Art, Frames, prototype, EDOLUS loader → full-screen 3D with scroll-driven camera, type overlaid left-bottom, hairline HUD). Before-screenshots captured. Fonts self-hosted (`site/fonts/`, OFL). Plan written.
- 2026-12-15 (later): v10 built and committed in stages (full redesign `abdb16ca`; WebP stills for the static and reduced-motion fallback `4e50443f`; diagnosis lift, safety close-up, verified mint `d93fe0be`; DESIGN.md/MOTION.md `bcbd6a06`, `282852dc`; phone cameras `beadc602`).
- 2026-12-15 review round one (creative director + judge, five audiences, frontend engineer production audit, each a fresh subagent). Scores before fixes: 64/100 (director/judge). Top findings and what was done, commit `fd400521`: headlines were weight 300 against bold reference art → 700; How it works heading sat above both columns → now above the accordion, model left, and a closed row no longer shows a clipped line (the drawer's inner box carried padding, so `grid-template-rows: 0fr` could not reach 0); the active layer barely lit → clear amber emissive per layer; material read navy and glossy → darker, rougher titanium, dimmer cool panels, a floor disc catching the amber pool; Ask sphere read as grey dust → ivory/amber filaments with a low amber horizon; orphan mini-stack on evidence/results/setup → hidden; incidents object too small → reference scale; phone transport below the fold → sticky two-row transport; copy: "from alert to outcome" was really start-to-finish, SIE named, the six safety checks named (allow-list, deny policy, hidden-instruction scan, SIE guard model, fix test, dry run: the six steps in `agent/gate/gate.py`), the four editable kinds named, Tier 0 explained, the superseded results table labelled with no empty cell.
- 2026-12-15 engineer audit (240 route loads, 0 console errors; ten defects) fixed in `104183d8`: closed phone menu was still in the tab order → `inert`; cold deep links glided (CLS 1.0 under reduced motion) → instant; `hashchange` + `popstate` ran the router twice → one listener; `?t=` could not tell four events at the same second apart → `&i=<event>`; a blocked run showed a memory number as its headline → the hidden instruction comes first; hardcoded "7", "Seven", "first five", "Dec 4", "Dec 2026", "to 0%" → derived from `data.js`; 13 px text at 4.28:1 and control borders at 2.05:1 → 4.5:1 and 3:1; 19 px text links and 36 px Copy → 44 px; 390 overflow (9 px from the transport) → fits, 320 tables scroll; idle loop kept 60 rAF/s → sleeps; pod names mangled in the text replay → service prefix kept.
- Measured after the two batches (desktop browser pane, 1440×900, dpr 2, 14 s cycling every route and stage): 119.8 fps, p95 8.8 ms, one frame over 33 ms; 0 console errors on 15 routes × 3 widths; no horizontal overflow at 390/768/1440; `uv run pytest tests/test_guards.py verdict_demo/tests -q` 81 passed; `build.py` regenerates `data.js` unchanged.
- After-screenshots: `docs/design/shots/after/*.webp` (1440, 768, 390); motion demo `docs/design/shots/motion-1280.webm`.
- 2026-12-15 review round two (two fresh subagents on the fixed build, no prior scores): director + judge 68/100, customer + engineer 65/100 before fixes. Director's ten: italic phrase missing from incident headlines; safety close-up overflowing the frame; mint overload on Verified; amber ring read as a glitch line; exploded glass like tan plastic; twin stack hidden; no stable first frame before three.js; incidents object cropped; Ask sphere a wire globe and the composer hidden offline. Engineer's ten: router waited for three.js (8.1 s deep link at 1.5 Mbps); phone CTA under the sticky transport at 390×664; skip link intercepted; `#incidents` clobbered mid-play; "Safety: Passed." on a stub gate; result cards without denominators or cost basis; jargon unglossed outside Results; cold evidence CLS 0.776; tooltip lost on keyboard focus; copy polish. All fixed in `976787f5` and `adb956d3` except the Blocked eyebrow number, the ↗ glyphs and derived counts (kept; see the handoff). Measured after: 120 fps, p95 9.1 ms, 0 frames over 33 ms, heap 7.6 MB; cold `#evidence/oom` CLS 0; deep link resolves with three.js delayed 6 s; 0 errors, no overflow at 390/768/1440; 81 tests; `data.js` unchanged. After-screenshots and the motion demo regenerated against `adb956d3`.
- 2026-12-15 (last): the three stills (`img/stack.webp`, `stack-layers.webp`, `sphere.webp`) re-rendered from the current scene with `?snap=1`, without the floor pool, so the first frame and the reduced-motion page match the live object and the Ask sphere on phones shows the ribbons. 66 to 94 KB.
