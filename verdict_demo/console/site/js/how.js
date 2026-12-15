// How it works: four layers, one open at a time; the open one lights its layer in the scene.

const $ = (id) => document.getElementById(id);

export function initHow(scene) {
  const btns = Array.from(document.querySelectorAll("#layers .acc-btn"));
  function open(i) {
    btns.forEach((b, j) => {
      const on = i === j;
      b.setAttribute("aria-expanded", String(on));
      b.querySelector(".pm").textContent = on ? "−" : "+";
      const d = $(b.getAttribute("aria-controls"));
      d.classList.toggle("open", on);
      d.inert = !on;
    });
    if (scene) scene.setLayer(i);
  }
  btns.forEach((b, i) => {
    b.addEventListener("click", () => open(b.getAttribute("aria-expanded") === "true" ? i : i));
    b.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown") { e.preventDefault(); btns[(i + 1) % btns.length].focus(); }
      if (e.key === "ArrowUp") { e.preventDefault(); btns[(i - 1 + btns.length) % btns.length].focus(); }
    });
  });
  open(0);
  return { open };
}
