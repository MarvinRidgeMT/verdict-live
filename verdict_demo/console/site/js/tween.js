// Small tween helper: eased, cancellable, no dependencies.
// Camera moves use easeSettle (quick start, long settle); small controls use CSS.

export const easeSettle = (t) => 1 - Math.pow(1 - t, 3.4);
export const easeInOut = (t) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);

const reduced = () => window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

/** Tween a plain object's numeric keys toward `to` over `ms`. Returns a handle with cancel(). */
export function tween(obj, to, ms, { ease = easeSettle, onUpdate, onDone } = {}) {
  const keys = Object.keys(to).filter((k) => typeof to[k] === "number");
  const from = {};
  keys.forEach((k) => { from[k] = typeof obj[k] === "number" ? obj[k] : to[k]; });
  let raf = 0;
  let cancelled = false;
  const dur = reduced() ? 0 : ms;
  const start = performance.now();
  const apply = (p) => {
    keys.forEach((k) => { obj[k] = from[k] + (to[k] - from[k]) * p; });
    if (onUpdate) onUpdate(p);
  };
  const step = (now) => {
    if (cancelled) return;
    const t = dur <= 0 ? 1 : Math.min(1, (now - start) / dur);
    apply(ease(t));
    if (t < 1) raf = requestAnimationFrame(step);
    else if (onDone) onDone();
  };
  raf = requestAnimationFrame(step);
  return {
    cancel() { cancelled = true; cancelAnimationFrame(raf); },
    finish() { cancelled = true; cancelAnimationFrame(raf); apply(1); if (onDone) onDone(); }
  };
}

/** Keeps at most one tween per key; starting a new one cancels the old. */
export function tweenLane() {
  const lanes = new Map();
  return {
    run(key, obj, to, ms, opts) {
      const old = lanes.get(key);
      if (old) old.cancel();
      const h = tween(obj, to, ms, opts);
      lanes.set(key, h);
      return h;
    },
    cancelAll() { lanes.forEach((h) => h.cancel()); lanes.clear(); }
  };
}
