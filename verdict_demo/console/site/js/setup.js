// Setup: one terminal per copy action, with feedback in the button itself.

export function initSetup() {
  document.querySelectorAll("button.copy[data-copy]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const box = document.getElementById(btn.dataset.copy);
      const text = Array.from(box.querySelectorAll("code")).map((c) => c.textContent).join("\n");
      const done = (ok) => {
        btn.textContent = ok ? "Copied" : "Select and copy";
        btn.classList.toggle("done", ok);
        setTimeout(() => { btn.textContent = "Copy"; btn.classList.remove("done"); }, 1800);
      };
      if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(text).then(() => done(true), () => done(false));
      else done(false);
    });
  });
}
