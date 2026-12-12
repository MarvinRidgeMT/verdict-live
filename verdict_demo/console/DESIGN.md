---
name: Verdict Console
description: A dark, product-first page. One real-time 3D stage, large tight display type, mono labels, glass panels and seven sections. v9 replaces the white editorial page of v5-v8.
colors:
  page: "#07080B"
  panel: "#0D1017"
  panel-2: "#11151D"
  ink: "#F4F6FA"
  muted: "#9AA3B2"
  dim: "#6B7484"
  line: "rgba(255,255,255,.08)"
  line-strong: "rgba(255,255,255,.14)"
  accent: "#8E7DFF"
  fixed: "#46D39A"
  asked: "#F0A93C"
  blocked: "#FF6470"
  reverted: "#BFA6FF"
typography:
  display:
    fontSize: "clamp(44px, 6.6vw, 92px)"
    fontWeight: 600
    letterSpacing: "-0.04em"
    lineHeight: 0.98
    note: "hero only, max 18ch"
  section:
    fontSize: "clamp(30px, 3.6vw, 46px)"
    fontWeight: 600
    letterSpacing: "-0.028em"
    note: "h2.title, every section"
  body:
    fontSize: "17px"
    lineHeight: 1.6
  lead:
    fontSize: "18px"
    note: "section intros, hero sub"
  small:
    fontSize: "14px"
    note: "cards, notes, chips, table cells"
  label:
    fontFamily: "ui-monospace, SFMono-Regular, Menlo, monospace"
    fontSize: "11.5px"
    letterSpacing: ".16em"
    textTransform: "uppercase"
    note: "eyebrows, card headings, captions, footer"
  number:
    fontFamily: "ui-monospace, SFMono-Regular, Menlo, monospace"
    fontSize: "46px"
    note: "stats strip and result takeaways"
  data:
    fontFamily: "ui-monospace, SFMono-Regular, Menlo, monospace"
    fontSize: "12.5px"
    note: "run log, diff, stat line, stage caption"
rounded:
  card: "20px"
  stage: "26px"
  chat: "20px"
  pill: "999px"
---

# Design System: Verdict Console (v9)

v9 is a full makeover, not a refinement. The page moved from a white editorial sheet to a dark product page in the register of lusion.co, spline.design and threekit.com: a black canvas, one large 3D stage, display type at 92px, mono labels for structure, and panels that sit on a surface with a hairline rather than a shadow.

What did not change: every number still comes from `scoreboard.json` and `data.js`, every section is still the same six claims in the same order, and every stage name, metric and outcome is real HTML. The 3D never carries copy.

## 1. Structure

Seven sections, each with a mono eyebrow and a numbered prefix:

1. **Overview** — hero, the stage, the stat strip
2. **Watch it work** (`#demo`, nav "Demo") — the replay player: incident pills, a now-line with the run clock, the six-step pipe, the demo shop's service map beside the streaming run log, an end card, and Play / Restart / speed / scrubber. It replays a recorded run from `data.js` (every line is the run's own log), plays once when 35% visible, compresses long waits into a labelled "··· N pass" line, and says on the page that it is a compressed replay. Under 560px the map switches to a three-per-row layout so labels stay readable; reduced motion shows the finished state.
3. **How it works** — four cards, two notes
4. **Use it** — four numbered steps, the approval screenshot, the command panel
5. **Examples** — incident pills, the story panel, step and run-log drawers
6. **Results** — three takeaways, paired bars, the full-table drawer
7. **Ask** — question chips, then the footer

The shell is `min(1200px, 100% - 64px)`, centred. Sections are separated by `--rhythm` (clamp from 96px to 168px of vertical air) and nothing else; there are no drawn section dividers.

## 2. Colour

Near-black page `#07080B`, panels `#0D1017` to `#11151D`, hairlines at 8% white. Text is `#F4F6FA` (about 17:1 on the page), secondary `#9AA3B2` (about 7:1), tertiary `#6B7484` (about 3.6:1, used only for labels and captions, never for a sentence a reader needs).

The four outcome colours survive from v5, brightened for a dark surface: fixed green, asked amber, blocked red, reverted violet. They are never the only signal — the outcome is always a word too, and unreached steps stay hollow.

One accent, violet `#8E7DFF`, is used for the stage glow, focus rings, the nav underline and the brand mark (flat, no gradient). It is never used for body text. The hero is lit by a single violet source: a second emitter reads as an AI gradient mesh.

## 3. The stage

The hero's product shot is real-time 3D: a low-poly monitor and tower (procedural geometry, no model files) that plays one incident through the six stages, on a grid floor, on the panel surface.

- **Framing:** `fitCamera()` derives the camera distance from the panel's aspect, fitting 3.5 units of width and never less than 2.18 of height, so the rig reads the same at 2:1 and 4:3.
- **The panel** is flat `#0B0E14` with no top-lit gradient; the render does the lighting. Materials are matte (metalness ≤ .22, since there is no environment map to reflect), with one dominant key from above and a single violet rim.
- **The screen** is a 1024x640 canvas texture drawn in the page's own type and colours: six rows, one dot per stage, values right-aligned in mono. It is legible because the monitor is large, not because the text is.
- **The tower** repeats the same six stages as status lights, so colour is never the only carrier.
- **Motion:** the incident plays once over 6 s when the stage is 35% visible, then holds; the pointer tilts the camera afterwards. The loop stops when it settles and when the stage leaves the viewport, so an idle page costs nothing.
- **Fallbacks:** under 560px, with `prefers-reduced-motion`, without WebGL, or with `?static=1`, the panel shows `img/rig.svg` instead. three.js is loaded by dynamic import only when the scene will run.
- **Controls for review:** `?t=0` to `?t=1` holds a single frame.

The 3D has one job: show the pipeline as a system. It is not a background, it does not loop for decoration, and it appears in exactly one place.

## 4. Type and surface

One sans (system stack) and one mono (system stack). Display type is tight and large; every structural label is mono, uppercase, and shares one tracking token, `--label` (.16em). The stage caption (.06em) and the footer (.10em) are the two declared exceptions. Two measures exist as tokens, not literals: `--measure` (62ch) for body, `--rhythm` (clamp 96–168px) for section air. Panels use `--panel-fill` (2% white), a 1px 8% white hairline and a 1px 6% white inset highlight — never a gradient sheen, never a drop shadow — so the page reads as one surface with things placed on it. One material for every panel: cards, notes, takeaways, bars, the story panel. Only the stage, the command panel and the chat carry a real shadow.

Buttons: primary is solid white on near-black, one per section. The hero's secondary is a quiet text link with a 50px target (spline pairs one filled button with one plain action); elsewhere the ghost is a hairline pill. Every pressable element scales to .98 on press. Hover lifts are gated behind `(hover: hover) and (pointer: fine)`.

## 5. Motion

All UI motion is under 300 ms with `cubic-bezier(.2,.7,.2,1)`, removed under `prefers-reduced-motion`.

| What | How |
| --- | --- |
| Nav underline | transform slide, 260 ms, enabled only after it is placed (never on load) |
| Tab pills | colour and background, 160 ms; press scale .98 |
| Story and table drawers | `grid-template-rows` 0fr to 1fr, 280 ms |
| Chat panel | translate and scale from .98, 220 ms in, 150 ms out, origin at the Ask button |
| Tooltips | 320 ms delay before the first, then fade and 4px rise, 160 ms; instant while moving between terms |
| Stage reveal | six stages in order over 6 s, once; pointer parallax after |

## 6. Rules

These rules cover `verdict_demo/console` only. The approval page (`agent/gate/approve_server.py`) is the gate's UI and follows its own brief.

**A makeover replaces the shell in one pass:** page colour, type scale, header and nav, section rhythm, panel treatment, footer. Restyling a section inside the old system is not a makeover.
Why: local polish leaves the old system visible around the edges, so the page reads as one patched spot.
<!-- 2026-12-07: "no, it needs to be a full site makeover, not one small area" -->

**Every console page stays in the dark product register,** including pages added later: near-black canvas, display type, mono structural labels, hairlines instead of card shadows, one real-time 3D stage in the hero. No page reverts to a light editorial sheet or white cards.
Why: the standard is three dark, 3D-product sites (lusion.co, spline.design, threekit.com); a light page beside this one reads as a different product.
<!-- 2026-12-07: "it needs to look professional / ex. lusion.co spline.design threekit.com", and "yes, new pages" -->

**Never ship these three tells:** gradient-filled headline text; emoji as icons; blur or glass on anything except the header and the chat.
Why: they are what makes a page look generated rather than designed, which is exactly what "anti slop" rules out.
<!-- 2026-12-07: "i need a ui skill, anti slop", narrowed to these three by Sid -->

**Do:** keep numbers in HTML and read them from data; keep the mono label system for anything structural; keep one accent; let the page be black and quiet between panels; test the hero at 2:1 and 4:3.

**Don't:** animate anything on page load (the nav underline is placed, not slid in); animate a hover lift on a touch screen; add a second accent or a second font; put 3D anywhere but the hero stage; put copy inside the canvas; use the tertiary grey for body text; use drop shadows on cards.

## 7. Files

- `site/index.html` — shell, styles and the page logic (no build step);
- `site/data.js` — generated by `build.py` from recorded runs;
- `site/rig.js` — the hero scene, ~400 lines, dynamic-imports three.js;
- `site/vendor/three.module.min.js`, `site/vendor/three.core.min.js` — three.js r180, MIT, 703 KB combined, desktop only;
- `site/img/rig.svg` — the static still of the stage;
- `site/img/approval.png` — the approval page screenshot used in Use it;
- `serve.py` — stdlib server for the page and the Ask helper (the API key stays in server memory).

The v2 `site/vendor/` folder (Motion and font files) is still gone; this vendor folder is different and used.
