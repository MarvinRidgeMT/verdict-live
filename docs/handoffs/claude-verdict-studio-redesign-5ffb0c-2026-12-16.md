# Handoff: the Fable replay in the console (2026-12-16)

**Branch:** `claude/verdict-studio-redesign-5ffb0c` (worktree `.claude/worktrees/verdict-studio-redesign-5ffb0c`). **Not pushed, not deployed.** Commits since `9230c963`: `6a24c102` (the replay), `6b2fcd08` (byte ranges + seek fallback), `ca08faa5` (`?static=1`), `4321b472` and `7f194751` (docs and review sheets), `4bf399fc` (arrow glyphs from the kit's DM Sans subset), `ff58fede` (glossary tooltips), then the audit docs commit.

## What changed

`verdict_demo/console/site/` is the approved `Verdict_Fable` prototype wired to the console's data and services. Read `verdict_demo/console/DESIGN.md` §3 and §7 and `MOTION.md` first, then `docs/design/fable-replay-progress.md` (plan, log, every check run). The kit itself is not in the repository; its six reference screenshots are in `docs/design/references/fable/`.

- Stage scripts: `js/bridge.js` (all copy and numbers from `data.js`), `engine.js`, `depth.js`, `signal.js`, `stage.js`, `pages.js`; `css/replay.css`; `media/` (posters, portraits, `sequence.mp4`).
- Removed: `js/{main,scene,replay,text,store,evidence,incidents,results,ask,how,setup,tween}.js`, `vendor/three*`, `css/{site,sections,tokens}.css`, `img/{stack,stack-layers,sphere}.webp`.
- `serve.py`: byte-range GETs (the film cannot seek without them); API unchanged. `verdict_demo/tests/test_serve_range.py` covers it.
- `checks/replay-check.cjs` and `checks/check-console.cjs`: the kit's two checks, pointed at this layout. Run from the repository root with `node`.

## How to look at it

```
make console            # build data.js and serve on http://127.0.0.1:8800
```

Review switches: `?ask=offline` (never calls the API), `?static=1` (text version). `#demo` starts the guided tour. If a key is present in `.secrets/anthropic-eval.key` the Ask drawer is live and each question costs money: use `?ask=offline` unless you mean it.

## The audit (same day)

Visual and motion audit against the prototype, the performance audit and the outside-reviewer pass are logged in `docs/design/fable-replay-progress.md` (entries marked "audit"). Two fixes came out of it: the ↗ glyph (`4bf399fc`) and the restored jargon glossary (`ff58fede`, `bridge.gloss`, `.term`, `#tip`). The final tour recording is `verdict_demo/console/shots/fable/tour-1440x810.webm` if it fit the size budget, otherwise it stayed in the session scratchpad and the progress log says so.

## Open threads

- Safari and Firefox were not tested (no WebKit build for Playwright on this machine). The film relies on `video.seekable` and byte ranges; check it in Safari once.
- The real `/api/chat` path was only exercised with Playwright route mocks. One real question before the demo would confirm the server side end to end (it costs a few cents).
- The kit's scratch tooling (still capture, contact sheets, the tour and mode scripts) lived in the session scratchpad and was not committed; the progress log lists what each did.
