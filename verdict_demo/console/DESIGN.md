---
name: Verdict Console
description: A white page that reads like a sentence. Tabs across the top, one title, one outcome line, six step rows. v6 adds plain-language explanations, an Ask helper and a light liquid-glass layer with short, smooth transitions.
colors:
  page: "#FFFFFF"
  ink: "#111827"
  muted: "#6B7280"
  line: "#E5E7EB"
  fixed: "#15803D"
  asked: "#B45309"
  blocked: "#B91C1C"
  reverted: "#7E22CE"
  glass: "rgba(255,255,255,.72)"
  glass-strong: "rgba(255,255,255,.86)"
  glass-line: "rgba(17,24,39,.10)"
typography:
  body:
    fontFamily: "system-ui, -apple-system, Segoe UI, Roboto, Helvetica Neue, Arial, sans-serif"
    fontSize: "17px"
    lineHeight: 1.5
  title:
    fontSize: "32px"
    fontWeight: 600
  hero:
    fontSize: "56px"
    fontWeight: 600
    letterSpacing: "-0.02em"
    note: "page headline; 36px on phones; 56px matches comparable SaaS heroes (56-72px)"
  section-title:
    fontSize: "28px"
    fontWeight: 600
    note: "24px on phones"
  big-number:
    fontSize: "44px"
    fontWeight: 600
    note: "Results takeaways; 40px on phones"
  lead:
    fontSize: "19px"
    note: "sub-headline under the hero; 17px on phones"
  phone-sizes:
    fontSize: "36px"
    note: "phone steps: hero 36px, section title 24px, big number 40px"
  phone-title:
    fontSize: "24px"
  phone-number:
    fontSize: "40px"
  compact:
    fontSize: "15px"
    note: "diagram boxes, takeaway sentences, buttons, chips, stat line"
  small:
    fontSize: "14px"
    note: "tabs, step names, explanations, tooltips, chat, details"
  data:
    fontFamily: "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace"
    fontSize: "14px"
    note: "the diff and the run log only"
rounded:
  tooltip: "10px"
  drawer: "14px"
  chat: "18px"
  pill: "22px"
---

# Design System: Verdict Console (v7)

v7 turns the page into one scrolling story in five sections (Overview, How it works, Examples, Results, Ask) written for someone who has never heard of Kubernetes. Look, glass, motion and the Ask chat are unchanged from v6; the added type steps above serve the hero, section titles and the three big numbers.

## 1. Overview

Refinement of the approved v5 page, not a redesign. One white page, one system font, five type sizes, one coloured dot per case. v6 changes what the page says and how it moves: every step now says what it is, every case says what it shows, jargon explains itself once, and a small Ask helper answers questions from the page's own data with a visible credit budget.

Mode: Read. The viewer needs to understand one incident in about 20 seconds; scrolling a little is fine, hunting is not. At 1440x900 the six rows fit with details closed.

## 2. Colors

Unchanged from v5. Text `#111827`, muted `#6B7280` (4.8:1 on white), hairlines `#E5E7EB`. The single coloured dot and the outcome word use one of four outcome colours (fixed green, asked orange, blocked red, reverted purple); colour never carries state alone (the outcome is also a word, unreached steps are hollow dots).

The only addition is a static, barely visible neutral tint at the left and right page edges (ink at 3% fading to nothing by 14%). It exists so the glass has something to read against. No blobs, glows, or gradients behind the title.

## 3. Typography

System sans only. 32px title, 17px body (outcome, "What this case shows", step sentences), 14px for everything quieter (tabs, step names, the muted line under each step, tooltips, chat, details, table headers). Mono at 14px for the diff and run log. Jargon is marked with a dotted underline.

## 4. Light liquid glass

Glass is used on exactly five surfaces, always with a 1px `glass-line` border, a soft offset shadow and `backdrop-filter: blur(14 to 24px) saturate(1.5)`:

- the sticky top bar, which is flat white at the top and frosts only once content scrolls under it (an IntersectionObserver sentinel toggles it);
- the Ask button and the chat panel;
- the details drawer (one tier lighter, no shadow);
- tooltips.

Text on glass stays at 4.5:1 or better: glass is 72% to 86% white, so the effective background is near white.

## 5. Components

- **Tabs:** one underline that slides to the active tab (transform only). Also a named view-transition element, so it morphs between cases.
- **Intro line:** one muted line above the first case title.
- **Step row:** dot, name, the sentence for this case, then a muted 14px line saying what the step is. Unreached steps stay visible but hollow.
- **What this case shows:** one sentence under the outcome, bold lead-in, body size.
- **Tooltip:** `Tier 0`, `Tier 1`, `cause set`, `coverage`, `SIE`, `held-out`. Only the first mention per page is marked. Hover, keyboard focus and tap all open it; Esc or a tap elsewhere closes it.
- **Details drawer:** collapsed by default. A one-line explanation sits above "Change" and above the run log.
- **Results:** a table with one plain-language line under each measure, an SIE line, the harness-bug note, and a collapsed drawer holding the original run's numbers. Everything is read from `scoreboard.json`.
- **Ask Verdict:** a small "Ask" button bottom right opens a glass panel: 3 suggested questions, messages, an input, and a footer reading "Answers by Claude from this page's data. Budget left: $X of $Y." Esc closes it, focus is trapped while open, and the page behind is inert. Without the server or a key, the panel shows 6 fixed FAQ answers instead.

## 6. Motion

All under 300 ms, exponential ease-out (`cubic-bezier(.2,.7,.2,1)`), interruptible, and removed under `prefers-reduced-motion`.

| What | How |
|---|---|
| Tab underline | `transform` slide, 260 ms |
| Switching cases | View Transitions API: old page fades up 140 ms, new page fades in 240 ms; CSS keyframe fallback |
| Play | rows reveal one by one every 450 ms, each fading and rising 6px over 240 ms |
| Details, Results drawer | grid-row expand with a fade, 260 ms |
| Tooltips | fade and 4px rise, 160 ms |
| Chat panel | scales from 94% and fades in from the button, 240 ms |
| Top bar | background and blur fade, 220 ms |

## 7. Do's and Don'ts

**Do:** keep every sentence plain enough for someone who has never used Kubernetes; show the baseline's wins as plainly as Verdict's; read all numbers from `scoreboard.json` and `data.js`.
**Don't:** add numbers that aren't in the data; add colour, a second font or new type sizes; put a label above a heading; use glass for decoration, or any blobs, glows or 3D; animate with anything longer than ~300 ms.

## 8. Files

`site/index.html` and `site/data.js` (generated by `build.py`) are the whole front end; no dependencies. `serve.py` serves it and proxies the Ask helper (stdlib only; the API key stays in server memory). The v2 `site/vendor/` folder (Motion and three font files) is gone: nothing uses it.
