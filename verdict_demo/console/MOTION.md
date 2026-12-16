# Motion (v11, the Fable replay)

Plain CSS for the page; the stage is drawn by the scripts in `site/js/` (no animation library, no three.js). The approved prototype is the reference for every move; this file records how it is wired here.

## The stage

`#home` is 1200svh tall and the stage is sticky inside it. Scroll position maps to a phase from 0 to 1 (`goal`), smoothed into `phase` with a 72 ms exponential lerp, and `render(phase)` picks the image set, the copy block and the camera for that phase. Clicking a chapter or an incident jumps the phase (`jumpTo`, `cut`). Only this renderer owns the stage: the old three.js scene, its vendored library and its rendered stills are gone.

- **Two camera moves** open the replay: the opening stack to Maya's alert (about 2.3 s) and the alert to the particle field (about 2 s). Both are the prototype's etched-light transitions (`signal.js`: `moveCamera`, `openingFrame`, `endFrame`).
- **The hardware film** (`media/sequence.mp4`, 10 s, 5.6 MB) is scrubbed with `currentTime`; `stage.js` seeks only when the browser reports the film seekable, and gives up on a seek that stalls for 1.5 s, falling back to the WebP posters (`main`, `diag`, `fix`, `done`). `serve.py` answers byte-range requests (206) because Chromium cannot seek a video from a server that ignores `Range`.
- **The particle field** is the canvas in `depth.js`/`signal.js`, drawn only while the story is in view (`inStory`).
- **Guided tour** (`#tour`, `#demo`, 48 s): hero hold about 1.65 s, then the chapters, the closing controls at about 40.4 s, a 7.6 s review hold with a countdown and "Stay here", then the automatic return home with the `#homeFade` veil. The return is cancelled by Stay here, any keyboard exploring, opening Ask or Evidence, revisiting a chapter, or scrolling to another section. Space pauses and resumes once the replay is inside the film; Skip and Escape jump to the outcome; M toggles sound; Ctrl/Cmd+K opens Ask. None of these keys are captured inside a text field.
- **A jump straight into the film** (one fast trackpad gesture from the hero) no longer cuts past the opening. The camera still runs the split, the passage, a beat of about a second at Maya's desk and the opening into the field, at 1.1 / 0.3 / 1.45 route units per second (about 2.3 s in all), then the 360 ms covered cut to the film. The destination follows the scroll at every moment, so reversing runs the same camera back from wherever it is, and new input never stacks a second move (`signal.js` `moveCamera`, `stage.js` `render`; the frame loop in `pages.js` stays live while the mounted shot differs from the one the scroll asks for). Skip, Escape, the chapter buttons, section links and scrolling out of the replay still cut at once; reduced motion jumps.
- **Maya's reaction** is light only, since no motion footage exists: the alert lands on the monitor rim (route .94), runs down the rim, crosses her cheek and lifts the eye nearest the screen, whose catchlight slides toward the screen like a glance (`nightShift(..., react)`); it plays with the camera or over 1.3 s at rest, whichever is further, and arms again below route .9. The verified closing echoes it in cool light with a puff of steam over the mug, 1.6 s after the cut. The portraits never warp. Still needed for real motion: a matched, loop-free 2 to 3 s take of each portrait (a glance toward the screen; a settling shoulder or the mug lifting) with the lens and framing of `page.webp` and `clear.webp`.
- **A stop on the hardware result** (phase .775 to .864, the verification or review copy) rests 3 s, then the last check is carried back to the desk: the page drifts to phase .905 over 1.5 s (`carry` in `stage.js`, the spark in `horizon`), the covered cut lands on Maya, and the existing 2.55 s settle, the review hold, the countdown and the return follow. Any wheel, touch, pointer or key, a dialog, the tour or a section change ends the drift. Unresolved cases drift the same way and close on the alert portrait ("Maya takes over" or "Maya sees the risk"); only a verified repair shows the relieved portrait.
- **The review hold** names its seconds ("Returning home in 6 s · Stay here"). Only an intentional interaction keeps the outcome: Stay here, a control, a link, a dialog, the navigation or Tab. A click on empty background does not.
- **History**: Back and Forward land on the section, incident or dialog the hash names, without adding an entry; the return home keeps a nondefault incident's hash.
- **Filaments**: while the stack separates one amber trace runs along the seam, seen only through the gap, so it passes behind the middle plate; at verification each passing check sends a cool reflection along a rim filament; on recovery the carried check travels toward Maya.

## What is drawn when

Measured with Playwright (Chromium, 1440×810), counting canvas clears over three idle seconds per section, after `ca08faa5`:

| Section | Canvases painted | Clears / 3 s |
| --- | --- | --- |
| Home | nav orb, particle field | 120 |
| Incidents | nav orb, library rig, method rig (within 80 px) | 240 |
| How it works, Results | nav orb, method rig | 150 |
| Setup, Ask | nav orb, finale orb | 240 |
| Hidden tab | none | 0 |

No long tasks were recorded in any section or during a 60-step scrub of the whole replay. Rigs and the finale orb paint only while an IntersectionObserver reports them in view; the film is not touched outside the story; the sound engine suspends and the tour stops when the tab is hidden. The frame loop is one `requestAnimationFrame` chain and returns early on a hidden tab.

## Reduced motion and `?static=1`

Both set `motion.matches`. The stage becomes a text replay (`#reading`) under the opening still, the film and the tour are off, the rigs paint once per change, and nothing returns home by itself. The CSS for this lives under `@media (prefers-reduced-motion: reduce)` and is mirrored under `html.static`, which `engine.js` sets for the review switch.
