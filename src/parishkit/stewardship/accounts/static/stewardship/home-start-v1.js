"use strict";

// Home's Getting started panel (#3028; admin-portal spec "Home page"): its
// Hide/Show and All three parts controls, both acting in place (no reload;
// focus stays on the clicked button, which does not move).
//
// Hide is remembered per browser, as remember-open-v1.js remembers a
// disclosure open (#1653; ui-conventions "Disclosures"): the page loads this
// file without defer straight after the panel, so a remembered Hide applies
// while the page is still being parsed, before Next steps is drawn, and never
// moves the page after it shows (no layout shift). Shown is the default, so
// only a "hidden" marker is stored, and Show removes it. Storage can be
// unavailable (a private window, blocked site data); every access is guarded
// and the panel then just starts shown.
(() => {
  const panel = document.currentScript?.previousElementSibling;
  if (!(panel instanceof HTMLElement) || !panel.hasAttribute("data-getting-started")) return;
  const key = "pk-remember-hidden:home-getting-started";
  const toggle = panel.querySelector("[data-getting-started-toggle]");
  const more = panel.querySelector("[data-getting-started-more]");
  const now = document.getElementById("getting-started-now");
  const parts = document.getElementById("getting-started-parts");
  if (!toggle || !now) return;

  /** Show or hide ``part``, saying so on the ``button`` that controls it. */
  const expand = (button, part, open) => {
    part.hidden = !open;
    button.setAttribute("aria-expanded", String(open));
  };

  /** Show or hide the panel's part; hiding also closes All three parts. */
  const show = (shown) => {
    expand(toggle, now, shown);
    if (!shown && more && parts) expand(more, parts, false);
  };

  try {
    if (window.localStorage.getItem(key) === "hidden") show(false);
  } catch (error) { /* Start shown. */ }
  toggle.addEventListener("click", () => {
    const shown = toggle.getAttribute("aria-expanded") !== "true";
    show(shown);
    try {
      if (shown) window.localStorage.removeItem(key);
      else window.localStorage.setItem(key, "hidden");
    } catch (error) { /* Nothing to remember without storage. */ }
  });
  if (more && parts) {
    more.addEventListener("click", () => {
      expand(more, parts, more.getAttribute("aria-expanded") !== "true");
    });
  }
})();
