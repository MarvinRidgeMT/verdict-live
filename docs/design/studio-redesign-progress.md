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
- DM Sans (variable, self-hosted) for everything by default; large headings at weight 300–400 with tight tracking.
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
- URL state: `#incident/<id>?t=<seconds>` for the replay (Back restores run and time), `#evidence/<id>`, `#incidents`, `#how`, `#results`, `#setup`, `#ask`.

## Progress log

- 2026-12-15: references studied (Art, Frames, prototype, EDOLUS loader → full-screen 3D with scroll-driven camera, type overlaid left-bottom, hairline HUD). Before-screenshots captured. Fonts self-hosted (`site/fonts/`, OFL). Plan written.
