# Motion (v10)

CSS transitions, the Web Animations API for the map signal and stacked-layout moves, and one `requestAnimationFrame` loop in `site/assets/player.js` that owns playback. No library. The table and rules are in `DESIGN.md` section 6.

The one large move is overview to replay: the map camera (the SVG viewBox) widens from the failing service to the whole shop over 500ms while the headline gives way to the run log. It is the same diagram before and after.
