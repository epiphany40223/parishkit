/*
 * ParishKit Sync page behaviour shared by every page (#2436).
 *
 * Prototype version: the navigation drawer below 60rem and the
 * Appearance (colour scheme) switch. The in-place update helper and the
 * picker are specified in docs/specs/sync/ui/spec.md and prototyped in
 * their own files.
 */
(function () {
  "use strict";

  /** Opens and closes the sidebar drawer on narrow screens. */
  function initNavDrawer() {
    var shell = document.querySelector(".shell");
    var toggle = document.querySelector("[data-nav-toggle]");
    if (!shell || !toggle) {
      return;
    }
    function setOpen(open) {
      if (open) {
        shell.setAttribute("data-nav-open", "");
      } else {
        shell.removeAttribute("data-nav-open");
      }
      toggle.setAttribute("aria-expanded", open ? "true" : "false");
    }
    toggle.addEventListener("click", function () {
      setOpen(!shell.hasAttribute("data-nav-open"));
    });
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && shell.hasAttribute("data-nav-open")) {
        setOpen(false);
        toggle.focus();
      }
    });
  }

  /**
   * Wires the Appearance radio group: Light, Dark or Device. The choice is
   * applied at once, saved in this browser only, and mirrored to other
   * open tabs through the storage event.
   */
  function initAppearance() {
    var root = document.documentElement;
    var radios = document.querySelectorAll('input[name="appearance"]');
    function current() {
      return root.getAttribute("data-theme") || "device";
    }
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
    apply(current());
    radios.forEach(function (radio) {
      radio.addEventListener("change", function () {
        apply(radio.value);
        try {
          if (radio.value === "device") {
            window.localStorage.removeItem("sync-theme");
          } else {
            window.localStorage.setItem("sync-theme", radio.value);
          }
        } catch (e) {
          /* Storage blocked: the choice lasts for this page only. */
        }
      });
    });
    window.addEventListener("storage", function (event) {
      if (event.key === "sync-theme") {
        apply(event.newValue || "device");
      }
    });
  }

  initNavDrawer();
  initAppearance();
})();
