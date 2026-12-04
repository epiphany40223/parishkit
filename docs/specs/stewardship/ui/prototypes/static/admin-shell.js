/*
 * Admin shell behaviour (#2617), prototype version: the navigation drawer
 * below 60rem, as Sync's shell does it. Focus moves into the drawer and the
 * page behind is inert while it is open; Escape, the menu button or a press
 * on the scrim closes it and focus returns to the button. The Appearance
 * switch and the tab rows are the family script's, loaded before this file.
 */
(function () {
  "use strict";
  var shell = document.querySelector(".shell");
  var toggle = document.querySelector("[data-nav-toggle]");
  if (!shell || !toggle) {
    return;
  }
  var drawer = document.getElementById(toggle.getAttribute("aria-controls"));
  var topbar = toggle.closest(".topbar");
  var behind = Array.prototype.filter.call(shell.children, function (el) {
    return el !== drawer && el !== topbar;
  });
  var narrow = window.matchMedia("(width < 60rem)");

  /** Returns true while the drawer is open. */
  function isOpen() {
    return shell.hasAttribute("data-nav-open");
  }
  /** Sets the open state, the button's aria-expanded and the inert page. */
  function setOpen(open) {
    shell.toggleAttribute("data-nav-open", open);
    toggle.setAttribute("aria-expanded", open ? "true" : "false");
    behind.forEach(function (el) {
      el.toggleAttribute("inert", open);
    });
  }
  /** Closes the drawer and puts focus back on the menu button. */
  function close() {
    setOpen(false);
    toggle.focus();
  }

  toggle.addEventListener("click", function () {
    if (isOpen()) {
      close();
    } else {
      setOpen(true);
      drawer.querySelector("a[href], button, input").focus();
    }
  });
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && isOpen()) {
      close();
    }
  });
  // The scrim is the shell's ::after, so a press on it targets the shell.
  shell.addEventListener("click", function (event) {
    if (event.target === shell && isOpen()) {
      close();
    }
  });
  // Widening past 60rem shows the sidebar in place: leave nothing inert.
  narrow.addEventListener("change", function () {
    if (!narrow.matches && isOpen()) {
      setOpen(false);
    }
  });
})();
