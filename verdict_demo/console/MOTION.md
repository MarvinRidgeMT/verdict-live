# Motion (v10)

Plain CSS for the page, a small tween helper (`js/tween.js`) for the object. No animation library.

Three durations, all tokens in `css/tokens.css`:

| Token | Value | Used for |
| --- | --- | --- |
| `--t-small` | 160 ms | hover and press on controls, the seek thumb, the accordion chevron |
| `--t-detail` | 320 ms | copy swaps between replay stages, panels opening, the chat |
| `--t-camera` | 850 ms | the object moving between shots, the mint tint on a verified outcome |

Easing is `--ease-out` (cubic-bezier .22 .8 .3 1) for things that arrive and `--ease-settle` for the camera. Every transition is interruptible: a new shot cancels the lanes of the old one, so scrubbing the replay fast never queues motion.

The object renders on demand. The loop runs while a tween is live, while the page is scrolling with the object anchored on a phone, and for one frame after a resize; an idle page draws nothing. Measured in the desktop browser pane at 1440×900, device pixel ratio 2, while cycling every route and replay stage: 118 fps, longest frame 14 ms, no frame over 33 ms, JS heap under 8 MB.

Under `prefers-reduced-motion` the three tokens are 0 ms, `scene.js` jumps straight to each pose, and the page prefers the rendered stills over the live scene. `?static=1` forces the stills for review.
