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
   * the signed-in administrator's preference: it applies at once, then is
   * saved to the account in place (the form's action, CSRF token included),
   * so it follows them to every computer. A failed save puts the previous
   * choice back and says why on the group's status line. Without a form
   * action (the static prototype) the choice lasts for this page only.
   */
  function initAppearance() {
    var root = document.documentElement;
    var form = document.querySelector("[data-appearance]");
    if (!form) {
      return;
    }
    var radios = form.querySelectorAll('input[name="appearance"]');
    var status = form.querySelector("[data-appearance-status]");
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
        var previous = current();
        apply(radio.value);
        var action = form.getAttribute("action");
        if (!action) {
          return;
        }
        status.textContent = "";
        fetch(action, { method: "POST", body: new FormData(form), credentials: "same-origin" })
          .then(function (response) {
            if (!response.ok) {
              throw new Error(String(response.status));
            }
            status.textContent = "Saved.";
          })
          .catch(function () {
            apply(previous);
            status.textContent = "Couldn't save your appearance. Try again.";
          });
      });
    });
  }

  initNavDrawer();
  initAppearance();
})();
