"use strict";

// The Admin shell's drawer (#2615; admin-shell.html, stewardship-admin.css).
// Below 60rem the sidebar is off screen until the top bar's menu button opens
// it. Focus then moves into it and the page behind is inert, so a keyboard
// never reaches a control the drawer covers. The button, Escape, the scrim or
// a wider window closes it; focus goes back to the button.
//
// It copies Sync's drawer (sync.js); #2627 replaces both with one shared
// script in parishkit.ui, so change the two together until then.
(() => {
  const shell = document.querySelector("[data-shell]");
  const toggle = shell && shell.querySelector("[data-nav-toggle]");
  if (!toggle) return;
  const drawer = document.getElementById(toggle.getAttribute("aria-controls"));
  const topbar = toggle.closest(".topbar");
  // The skip link stands outside the shell, before it; it is inert too, or it
  // would lead to the inert page.
  const behind = [...shell.children].filter((part) => part !== drawer && part !== topbar);
  const skip = document.querySelector("[data-skip-link]");
  if (skip) behind.push(skip);
  const narrow = window.matchMedia("(max-width: 59.99rem)");
  const isOpen = () => shell.hasAttribute("data-nav-open");

  const set = (open) => {
    shell.toggleAttribute("data-nav-open", open);
    toggle.setAttribute("aria-expanded", String(open));
    behind.forEach((part) => part.toggleAttribute("inert", open));
  };
  const close = () => {
    set(false);
    toggle.focus();
  };

  toggle.addEventListener("click", () => {
    if (isOpen()) {
      close();
      return;
    }
    set(true);
    const first = drawer.querySelector("a[href], input, button");
    if (first) first.focus();
  });
  // The scrim is the shell's own ::after, so a click on it targets the shell.
  shell.addEventListener("click", (event) => {
    if (event.target === shell && isOpen()) close();
  });
  document.addEventListener("keydown", (event) => {
    // Find a Family closes its open matches first (find-family-v1.js).
    if (event.key === "Escape" && isOpen() && !event.defaultPrevented) close();
  });
  narrow.addEventListener("change", () => {
    if (!narrow.matches && isOpen()) set(false);
  });
})();
