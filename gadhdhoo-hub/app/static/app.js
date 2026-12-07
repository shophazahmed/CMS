// Progressive enhancements only; every page works without JavaScript.
document.addEventListener("submit", (event) => {
  const message = event.target.dataset.confirm;
  if (message && !window.confirm(message)) event.preventDefault();
});
document.addEventListener("change", (event) => {
  if (event.target.matches("[data-autosubmit]")) event.target.form.requestSubmit();
});
document.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-copy]");
  if (!button) return;
  event.preventDefault();
  const target = button.dataset.copy.startsWith("#") ? document.querySelector(button.dataset.copy) : null;
  const text = target ? target.value || target.textContent : button.dataset.copy;
  try { await navigator.clipboard.writeText(text); button.textContent = "Copied ✓"; }
  catch (err) { window.prompt("Copy this:", text); }
});
document.addEventListener("focusin", (e) => { if (e.target.matches("[data-select-all]")) e.target.select(); });

// Left menu: a drawer on phones and tablets (Menu button), always open on big screens.
(() => {
  const body = document.body;
  const openers = document.querySelectorAll("[data-nav-open]");
  if (!openers.length) return;
  const set = (open) => {
    body.classList.toggle("nav-open", open);
    openers.forEach((b) => b.setAttribute("aria-expanded", open ? "true" : "false"));
    if (open) { const first = document.querySelector(".sidebar .side-link"); if (first) first.focus({ preventScroll: true }); }
  };
  openers.forEach((b) => b.addEventListener("click", () => set(!body.classList.contains("nav-open"))));
  document.querySelectorAll("[data-nav-close]").forEach((b) => b.addEventListener("click", () => set(false)));
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && body.classList.contains("nav-open")) set(false); });
  // keep the current page in view in a long menu
  const here = document.querySelector(".side-link[aria-current]");
  if (here) here.scrollIntoView({ block: "nearest" });
})();

// Pin / unpin the left menu on big screens; remembered in a cookie so the page opens the same way.
(() => {
  const pin = document.querySelector("[data-nav-pin]");
  if (!pin) return;
  pin.addEventListener("click", () => {
    const rail = !document.body.classList.contains("nav-rail");
    document.body.classList.toggle("nav-rail", rail);
    pin.setAttribute("aria-pressed", rail ? "false" : "true");
    pin.title = rail ? "Pin the menu open" : "Unpin: shrink the menu to icons";
    document.cookie = "nav=" + (rail ? "rail" : "pinned") + "; path=/; max-age=31536000; SameSite=Lax; Secure";
    pin.blur();
  });
})();

