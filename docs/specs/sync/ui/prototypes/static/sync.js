/*
 * ParishKit Sync page behaviour shared by every page (#2436).
 *
 * Prototype version: Sync's shell behaviour, the navigation drawer below
 * 60rem (focus moves into it and the page behind is inert while it is
 * open; Escape, the menu button or a click on the scrim closes it), and
 * in-place forms. Family component behaviour (the Appearance switch, rows
 * of section links) is in parishkit.js, loaded before this file.
 * The in-place update helper is specified in docs/specs/sync/ui/spec.md;
 * component behaviour is prototyped in static/components/.
 */
(function () {
  "use strict";

  /**
   * Opens and closes the sidebar drawer on narrow screens (below 60rem).
   *
   * Opening moves focus to the first control in the drawer, and marks
   * everything else in the shell except the top bar inert, so Tab cycles
   * through the menu button and the drawer and never reaches the page
   * behind the scrim (UI-A-005). The top bar stays above the scrim, so
   * its menu button still closes the drawer. The button, Escape or a
   * click on the scrim closes it and puts focus back on the button. If
   * the window widens past 60rem while the drawer is open, the drawer
   * closes too, so no inert content is left behind on the wide layout.
   */
  function initNavDrawer() {
    var shell = document.querySelector(".shell");
    var toggle = document.querySelector("[data-nav-toggle]");
    if (!shell || !toggle) {
      return;
    }
    var drawer = document.getElementById(toggle.getAttribute("aria-controls")) || shell.querySelector(".sidebar");
    var topbar = toggle.closest(".topbar");
    // The page behind the open drawer: the shell's other regions (main).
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
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && isOpen()) {
        close();
      }
    });
    // The scrim behind the open drawer is the shell's ::after, so a click
    // on it targets the shell itself.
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
  }

  /**
   * Forms marked data-inplace never submit natively, so Enter in a field
   * cannot leave the page and lose edits (UI-R-010). The portal's in-place
   * helper sends them with fetch (docs/specs/sync/ui/spec.md); the static
   * prototype only stops the navigation.
   */
  function initInplaceForms() {
    document.addEventListener("submit", function (event) {
      if (event.target.matches("form[data-inplace]")) {
        event.preventDefault();
      }
    });
  }

  initNavDrawer();
  initInplaceForms();
})();
