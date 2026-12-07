# Motion (v9)

Plain CSS plus the View Transitions API (CSS keyframe fallback). No library. The motion table and rules live in `DESIGN.md` section 5: everything under ~300 ms, exponential ease-out, interruptible, and switched off under `prefers-reduced-motion`.

The hero stage is the one exception: its incident plays once over 6 s, then holds until the pointer moves, and the pointer tilt only starts after the reveal finishes.
