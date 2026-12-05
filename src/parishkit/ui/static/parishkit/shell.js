/*
 * ParishKit sidebar shell: the drawer below 60rem (#2627, UI-R-007).
 *
 * Opens and closes the sidebar as a drawer on narrow screens. Opening
 * moves focus to the first control in the drawer and marks everything else
 * in the shell except the top bar inert, and the skip link with it, so Tab
 * cycles through the menu button and the drawer and never reaches the page
 * behind the scrim (UI-A-005). The top bar stays above the scrim, so its
 * menu button still closes the drawer. The button, Escape or a press on the
 * scrim closes it and puts focus back on the button; an Escape while a
 * modal dialog shows closes only the dialog. If the window widens past
 * 60rem while the drawer is open, the drawer closes too, so no inert
 * content is left behind on the wide layout.
 *
 * Built from Sync's drawer, whose behaviour is kept; Sync's pages load
 * this file in place of their own copy since step 2 of #2627. Markup is
 * the whole interface, through data attributes only, never a product's
 * class names (docs/specs/ui-conventions/spec.md, "The shell"):
 *   data-shell        the shell; its direct children are the top bar, the
 *                     drawer and the page behind them;
 *   data-nav-toggle   the menu button in the top bar, whose aria-controls
 *                     names the drawer;
 *   data-skip-link    the skip link, before the shell (optional).
 * The script sets data-nav-open on the shell while the drawer is open, and
 * the inert attribute on what is behind it. Load it with defer. No
 * dependencies and no build step (UI-S-002).
 */
(function () {
  "use strict";

  var shell = document.querySelector("[data-shell]");
  var toggle = shell && shell.querySelector("[data-nav-toggle]");
  var drawer = toggle && document.getElementById(toggle.getAttribute("aria-controls"));
  if (!drawer) {
    return; // A bare shell (no sidebar) has no drawer to wire.
  }
  // The top bar is the shell's child that holds the menu button.
  var topbar = Array.prototype.find.call(shell.children, function (el) {
    return el.contains(toggle);
  });
  // The page behind the open drawer: the shell's other regions (main), and
  // the skip link, which would otherwise lead into the inert page.
  var behind = Array.prototype.filter.call(shell.children, function (el) {
    return el !== drawer && el !== topbar;
  });
  var skip = document.querySelector("[data-skip-link]");
  if (skip && !shell.contains(skip)) {
    behind.push(skip);
  }
  // The exact query of shell.css's narrow layout (max-width, which older
  // iOS understands, rather than range syntax).
  var narrow = window.matchMedia("(max-width: 59.99rem)");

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
  /** Opens the drawer and moves focus to its first control. */
  function open() {
    setOpen(true);
    var first = drawer.querySelector("a[href], button, input, select, textarea, [tabindex]");
    if (!first) {
      drawer.setAttribute("tabindex", "-1");
      first = drawer;
    }
    first.focus();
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
      open();
    }
  });
  // An Escape that something in the drawer already used (it closed its own
  // popup and called preventDefault) leaves the drawer open. So does one
  // pressed while a modal dialog shows, wherever focus is (in the dialog,
  // or on the body): the dialog owns it, and the browser closes the dialog
  // after this keydown unless the keydown is used up. A non-modal dialog
  // does not close on Escape, so it does not count. :modal is at the
  // browser floor (Safari 15.6, Chrome 105, Firefox 103; UI-B-001). When
  // the drawer does close, the Escape is used up (preventDefault), so one
  // press never also closes another panel that skips a used Escape.
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && isOpen() && !event.defaultPrevented &&
        document.querySelector("dialog:modal") === null) {
      event.preventDefault();
      close();
    }
  });
  // The scrim behind the open drawer is the shell's ::after, so a press on
  // it targets the shell itself.
  shell.addEventListener("click", function (event) {
    if (event.target === shell && isOpen()) {
      close();
    }
  });
  // Widening past 60rem shows the sidebar in place and hides the menu
  // button, so close without moving focus (the button is not shown).
  narrow.addEventListener("change", function () {
    if (!narrow.matches && isOpen()) {
      setOpen(false);
    }
  });
})();
