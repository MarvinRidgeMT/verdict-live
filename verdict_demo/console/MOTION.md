# Motion (v10)

Plain CSS for the page, a small tween helper (`js/tween.js`) for the object. No animation library.

Three durations, all tokens in `css/tokens.css`:

| Token | Value | Used for |
| --- | --- | --- |
| `--t-small` | 160 ms | hover and press on controls, the seek thumb, the accordion chevron |
| `--t-detail` | 320 ms | copy swaps between replay stages, panels opening, the chat |
| `--t-camera` | 850 ms | the object moving between shots, the mint tint on a verified outcome |

Easing is `--ease-out` (cubic-bezier .22 .8 .3 1) for things that arrive and `--ease-settle` for the camera. Every transition is interruptible: a new shot cancels the lanes of the old one, so scrubbing the replay fast never queues motion.

The object renders on demand. The loop runs while a tween is live, while the page is scrolling with the object anchored on a phone, and for one frame after a resize; an idle page schedules no animation frame at all (measured: 0 requestAnimationFrame calls in 2 s on a settled page). Measured in the desktop browser pane at 1440×900, device pixel ratio 2, while cycling every route and replay stage for 14 s (after round two, `adb956d3`): 120 fps, p95 frame 9.1 ms, longest 9.4 ms, no frame over 33 ms, JS heap 7.6 MB. The still image is the page's first frame: it is in the HTML, loads eagerly, and fades over `--t-detail` when the scene draws its first frame (`body.scene-ready`). The router, replay and sections initialise before three.js is imported, so a deep link resolves while the scene is still loading; calls made to the scene before it exists are remembered and replayed when it arrives.

Under `prefers-reduced-motion` the three tokens are 0 ms and the live scene is never started: `main.js` shows the rendered stills instead, so nothing moves. `?static=1` forces the stills for review.
