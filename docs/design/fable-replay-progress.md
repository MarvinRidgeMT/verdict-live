# Fable replay: integrating the approved prototype into the console (2026-12-16)

Reference: the `Verdict_Fable` kit (`START_HERE.md`, `Study/`, `Verdict_Replay.html`). Its six screenshots are kept in `docs/design/references/fable/`. The kit itself stays outside the repository (it carries a 12 MB packed movie).

## What the prototype is

One scroll-driven stage (`#home`, 1200svh) with five image sets and four copy blocks: the opening titanium stack (`opening.webp`), Maya at her desk (`page`), the particle field (canvas only), the hardware film (`sequence.mp4`, posters `main/diag/fix/done/two.webp`), and Maya relieved (`clear`). Two timed camera moves lead from the stack through the circuit corridor to the desk, then through the alert aperture into the particle field; the rest of the replay follows the film's timing. A guided tour (48 s), a shutter-covered return to Maya, a 7.6 s review hold with a countdown and "Stay here", then an automatic return home. Canvas 2D only, an original Web Audio score, pointer parallax. Sections: incidents (a drawn, draggable two-plate model), how it works (a four-plate model tied to an accordion), results, setup, Ask (a drawn ring of light) plus an evidence dialog and an Ask drawer.

## Plan

1. Replace the three.js hero (`js/scene.js`, `vendor/three*`, the rendered stills) with the prototype's stage: one renderer owns `#home`.
2. Port `engine.js`, `depth.js`, `signal.js` and `app.js` as classic scripts in `site/js/` (they share module-level state, which is why they are not ES modules). `app.js` is split into `stage.js` (replay, camera, tour, outcome hold, return home) and `pages.js` (library, how, results, setup, evidence dialog, Ask drawer).
3. `js/bridge.js` replaces the kit's `events.js` fixture: every run (`runs[]`), every headline pair, caption number, check count, window, cost, token count, elapsed time, alert, score, diff and event comes from `window.VERDICT` (`data.js`, built by `build.py`, never hand-edited). The narrative lines per incident (Maya's story) are keyed by case id with the record's numbers filled in; a case id the table does not know falls back to the record's own `broke` / `did` / `matters` sentences. Numeric zero stays distinct from missing (`verify` absent means "not recorded", not 0).
4. Evidence keeps everything the old evidence section showed, inside the prototype's dialog: the diff, source, time and cost, the key recorded events (each seeks the replay to its chapter), all health checks, the raw log, the service map, the on-call handoff, source links and "Ask about this".
5. Ask keeps `serve.py` as it is: `GET /api/budget` decides live or offline; live questions go to `POST /api/chat` with the case id and the last three exchanges; offline, the drawer answers from the records with the prototype's local reader. The composer stays visible offline.
6. Results: the four cards, the reading line and the methodology dialog come from `scoreboard.rows` (corrected run), with the original run's table kept in the dialog.
7. Routes: `#home #incidents #how #results #setup #ask` plus aliases `#overview` → home, `#demo` → home and start the guided tour, `#use` → setup, `#examples` → incidents; `#incident/<id>` selects a run (`?i=<event>` seeks its chapter); `#evidence/<id>` opens the dialog.
8. `?static=1` and `prefers-reduced-motion` share one path: no film, no camera, the opening still, the text replay (`#reading`), and no automatic return.
9. Checks: `verdict_demo/console/checks/replay-check.cjs` (the kit's state test, pointed at `site/js`), `checks/check-console.cjs` (the kit's data check), `node --check`, pytest guards, then the browser: two full tours, both boundaries scrubbed, all seven outcomes, offline and mocked live Ask, blocked video, reduced motion, static, at 1440×810, 1000×850, 768×1024, 390×844, 844×390, 1366×768, 1512×761.

## Log

- 2026-12-16: kit read, records compared with the prototype's fixture (all 7 agree: restarts, limits, 14/14 and 10/14 checks, 120 s and 60 s windows, 0.722 scores, 81.03 %, the crashed allowlist check). Media copied to `site/media/` (portraits converted from PNG to WebP q92: 1.2 MB → 96 KB and 73 KB). Fonts reuse `site/fonts/` (DM Sans variable, Bodoni Moda italic, DM Mono; OFL).
