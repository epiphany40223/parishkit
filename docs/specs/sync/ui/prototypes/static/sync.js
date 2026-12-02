/*
 * ParishKit Sync page behaviour shared by every page (#2436).
 *
 * Prototype version: the navigation drawer below 60rem (focus moves into
 * it and the page behind is inert while it is open; Escape, the menu
 * button or a click on the scrim closes it) and the Appearance switch.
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
   * Wires the Appearance radio group: Light, Dark or Device. The choice is
   * the signed-in administrator's preference: it applies at once, then is
   * saved to the account in place (the form's action, CSRF token included),
   * so it follows them to every computer. One save is in flight at a time
   * (UI-R-010): a choice made while saving waits, and only the latest one
   * is sent when the current save settles. A failed save puts the last
   * saved choice back and says so on the group's status line, unless a
   * newer choice is already waiting to be sent. Without a form action (the
   * static prototype) the choice lasts for this page only.
   */
  function initAppearance() {
    var root = document.documentElement;
    var form = document.querySelector("[data-appearance]");
    if (!form) {
      return;
    }
    var radios = form.querySelectorAll('input[name="appearance"]');
    var status = form.querySelector("[data-appearance-status]");
    // Enter on a radio would submit the form natively (implicit
    // submission) and leave the page; every change already saves in place.
    form.addEventListener("submit", function (event) {
      event.preventDefault();
    });
    var NAMES = { light: "Light", dark: "Dark", device: "Match this device" };
    var saved = null; // The choice the account holds, as far as we know.
    var saving = false; // True while a save request is in flight.
    var waiting = null; // The latest choice made during a save, if any.

    /** Returns the choice now on the page. */
    function current() {
      return root.getAttribute("data-theme") || "device";
    }
    /** Shows a choice on the page and in the radios. */
    function apply(value) {
      if (value === "light" || value === "dark") {
        root.setAttribute("data-theme", value);
      } else {
        root.removeAttribute("data-theme");
      }
      radios.forEach(function (radio) {
        radio.checked = radio.value === value;
      });
    }
    /** Writes the status line, with the family spinner while working. */
    function say(text, working) {
      status.textContent = "";
      if (working) {
        var spinner = document.createElement("span");
        spinner.className = "spinner";
        spinner.setAttribute("aria-hidden", "true");
        status.appendChild(spinner);
      }
      status.appendChild(document.createTextNode(text));
    }
    /**
     * Saves one choice, then, once it settles, sends the choice that was
     * made meanwhile (if it differs from what is now saved) or reports.
     */
    function save(value) {
      saving = true;
      say("Saving…", true);
      var body = new FormData(form);
      body.set("appearance", value);
      // redirect: "manual" so an ended session's redirect to sign-in is a
      // failure (an opaque redirect, not ok) instead of a followed 200; the
      // endpoint answers a real save with 204.
      fetch(form.getAttribute("action"), { method: "POST", body: body, credentials: "same-origin", redirect: "manual" })
        .then(function (response) {
          if (response.status !== 204) {
            throw new Error(String(response.status));
          }
          return true;
        })
        .catch(function () {
          return false;
        })
        .then(function (ok) {
          saving = false;
          if (ok) {
            saved = value;
          }
          var next = waiting;
          waiting = null;
          if (next !== null && next !== saved) {
            save(next);
          } else if (ok || next !== null) {
            say("Saved.");
          } else {
            // Nothing newer was chosen, so the page goes back to the
            // choice the account still holds.
            apply(saved);
            say("Couldn't save " + NAMES[value] + ", so " + NAMES[saved] + " is back. Try again.");
          }
        });
    }

    saved = current();
    apply(saved);
    radios.forEach(function (radio) {
      radio.addEventListener("change", function () {
        apply(radio.value);
        if (!form.getAttribute("action")) {
          return;
        }
        if (saving) {
          waiting = radio.value;
          return;
        }
        save(radio.value);
      });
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

  /**
   * A row of section links (family tabs) scrolls sideways on a narrow
   * screen. Scroll the row itself, never the page, so the current link is
   * in view: on the last section of a long row it would otherwise be off
   * the edge. Measured with client rectangles, so the row's positioning
   * does not matter. Checked again when the window changes size, and only
   * when the link is out of view, so a row the person scrolled by hand
   * stays where they left it.
   */
  function initTabRows() {
    var EDGE = 16; // px of room left beside the current link
    var rows = [];
    document.querySelectorAll(".tabs").forEach(function (row) {
      var current = row.querySelector('[aria-current="page"], [aria-selected="true"]');
      if (current) {
        rows.push([row, current]);
      }
    });
    /** Scrolls each row just enough to show its current link. */
    function reveal() {
      rows.forEach(function (pair) {
        var box = pair[0].getBoundingClientRect();
        var link = pair[1].getBoundingClientRect();
        if (link.right > box.right) {
          pair[0].scrollLeft += link.right - box.right + EDGE;
        } else if (link.left < box.left) {
          pair[0].scrollLeft -= box.left - link.left + EDGE;
        }
      });
    }
    if (rows.length) {
      reveal();
      window.addEventListener("resize", reveal);
    }
  }

  initNavDrawer();
  initAppearance();
  initInplaceForms();
  initTabRows();
})();
