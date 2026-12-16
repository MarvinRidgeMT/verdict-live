# Handoff: Verdict studio redesign (titanium / amber), 2026-12-15

Branch: `claude/verdict-studio-redesign-5ffb0c` (worktree `.claude/worktrees/verdict-studio-redesign-5ffb0c`), based on main `c305f28b`. **Committed, not pushed, not deployed.** The live site (verdict-live-six.vercel.app) still serves `verdict_demo/console/site/index.html` from main; deploying this branch is the owner's call.

## What is on the branch

A complete v10 of `verdict_demo/console/site/` to the brief in `docs/design/studio-brief.md` and the reference art in `docs/design/references/` (dark titanium, amber light, ivory type, one Bodoni italic phrase per heading, orbital arc). Everything the old page did still works and goes through the same paths: `build.py` → `data.js` (unchanged by this work), `serve.py` for `/api/budget` and `/api/chat`, the seven recorded runs, replay transport, evidence pages, results tables, setup, Ask.

- `site/index.html`, `site/css/{tokens,site,sections}.css`, `site/js/{main,scene,tween,replay,evidence,incidents,how,results,setup,ask,text,store}.js`, `site/fonts/` (DM Sans, Bodoni Moda italic, DM Mono; OFL), `site/img/*.webp` (rendered stills for reduced motion, `?static=1` and no-WebGL), `site/vendor/three` (r180).
- `verdict_demo/console/DESIGN.md` and `MOTION.md` describe the system; `docs/design/studio-redesign-progress.md` is the plan and the dated log of every review round and fix; `docs/design/shots/after/*.webp` (1440/768/390) and `docs/design/shots/motion-1280.webm` are the after-evidence, `shots/before-*.png` the before.
- Commits: `abdb16ca` redesign, `4e50443f` stills, `d93fe0be` diagnosis/safety/mint, `bcbd6a06` `282852dc` docs, `beadc602` phone cameras, `fd400521` review round one, `104183d8` engineer audit, `23756ebe` deliverables, `976787f5` round-two director fixes, `adb956d3` round-two engineer fixes, `8b1cfa83` docs and regenerated shots, `eefb818a` re-rendered stills.

## How to run and check

```
PORT=8811 uv run python verdict_demo/console/serve.py      # or make console
uv run pytest tests/test_guards.py verdict_demo/tests -q      # 81 passed on 2026-12-15
uv run python verdict_demo/console/build.py                   # data.js must come out unchanged
```
Routes: `#home`, `#incidents`, `#how`, `#results`, `#setup`, `#ask`, `#incident/<id>?t=<s>&i=<event>`, `#evidence/<id>`; `?static=1` forces the stills; `?snap=1` exposes `window.__verdictSnap(pose)` for rendering stills.

Measured on 2026-12-15 (desktop browser pane, 1440×900, dpr 2, 14 s cycling every route and replay stage): 119.8 fps, p95 frame 8.8 ms, one frame over 33 ms; idle page schedules no animation frame; 0 console errors across 15 routes × 390/768/1440; no horizontal overflow at those widths; keyboard: skip link, masthead, phone menu (inert when closed), replay listbox, accordion arrows all reachable; reduced motion shows the stills and jumps instead of gliding.

## Review rounds (fresh subagents each time, no prior scores shared)

Round one: creative director + judge (64/100 before fixes), five audiences, frontend engineer (240 route loads). Round two: director + judge, customer + engineer, on the fixed build. Findings and fixes are itemised by date in `docs/design/studio-redesign-progress.md`.

Round two (two fresh reviewers on the fixed build, no prior scores shared) reported on 2026-12-15 and scored 68/100 (director + judge) and 65/100 (customer + engineer) **before** their fixes. Everything they ranked was fixed in `976787f5` and `adb956d3` except what was judged correct as built:

- Director/judge, fixed: the italic phrase was missing from every incident-flow headline (now "Restore *the limit.*", "Back *online.*", "*Blocked.*", "Pick *one.*", "What *changed.*"); the safety close-up ran under the transport (camera pulled back, dotted ring leaves at lift); mint overload on Verified (headline ivory again, button ivory); the amber second ring read as a glitch line (removed, orbit tilt opened to 1.05 rad); the exploded glass looked like opaque plastic (opacity falls with explode, metal emissive lowered); the two-fault twin was hidden (0.85 scale, moved out); no stable first frame before three.js (the still is now the first frame and fades on the scene's first render); the incidents object was cropped; the Ask sphere read as a wire globe (nine luminous ribbons); the composer vanished offline (stays visible, free text gets the fallback answer).
- Customer/engineer, fixed: deep links waited for three.js (router and replay now initialise first, the scene loads after the first route and replays the state it missed); the phone CTA sat under the sticky transport on 390×664 (the bar pins only once a replay has started); the skip link was intercepted (now focuses `main`); playing a replay rewrote `#incidents` to `#incident/…` (regex fixed); "Safety: Passed." overclaimed the flagship run whose gate was a stub (now "Floor check only. This earlier build ran one check, not the full gate." and the approval line says so); result cards lacked denominators and the cost basis (each note names the 29 held-out failures; cost says model API spend only; the blocked attempts are attributed to the safety gate); jargon reached the hero without the glossary (first mention is glossed in the home and incidents notes, How and Setup copy); cold `#evidence/<id>` had CLS 0.776 (an inline script reserves the section before first paint; measured 0 after); tooltips died on keyboard focus (the tip now follows its term through the smooth scroll); lowercase "no Claude call"; `#speed` 40 → 44 px; focus lands on the section heading after a phone-menu link.
- Kept as built: "03" on the Blocked eyebrow (it is the third stage for that run); the ↗ glyph on "Explore all" and "Ask Verdict"; counts are not derived from the published percentages (74 % of 29 is not a whole number, so the cards show shares and the denominator, never invented counts).

Measured after round two (desktop browser pane, 1440×900, dpr 2, 14 s cycling every route and replay stage): 120 fps, 1677 frames, p95 frame 9.1 ms, longest 9.4 ms, 0 frames over 33 ms, JS heap 7.6 MB. 0 console errors and no horizontal overflow on 15 routes × 3 widths; `#evidence/oom` resolves with three.js delayed 6 s; 81 tests pass; `data.js` unchanged. No round-three score exists: the fixes above were verified by measurement and screenshots, not re-scored by a fresh reviewer.

## Known limitations (honest)

- The hero plays a practice recording (SIE models off) because `build.py` orders cases and the first is `oom`; the two live runs sit at 06 and 07. Reviewers suggested making a live run the hero; that is a `build.py`/data decision, not a site change, so it was left alone.
- Results shows two tables: the corrected run drives the cards; the original (test-harness bug) is labelled superseded and kept for the record.
- "Six safety checks" names the six steps in `agent/gate/gate.py`; the practice recordings' gates ran fewer, which the per-run evidence shows.
- Frame rate was measured on one Apple-silicon laptop; headless screenshots use software WebGL, so their colours are representative and their timing is not.
- 320 px is below the brief's 390 floor; the results tables scroll horizontally there rather than reflow.
- A Dec 15 decision in the owner's notes (another session) was to keep the live design and build only small additions; this branch is the full redesign the owner asked for in this session. Both exist; the owner chooses.

## If you continue

Keep the one-object rule (DESIGN.md), never type a number into the HTML, keep `data.js` generated, run the three commands above before a PR, then `gh pr merge --auto --merge <number>` per CLAUDE.md. Do not push or deploy without the owner.
