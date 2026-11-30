/*
 * Sync page shell and Dashboard behaviour (#2436), prototype.
 *
 * - Cancel on a live run: asks first in a native dialog that stays open
 *   while the cancel request is out, then shows the working state in place
 *   on the same row. A refusal stays in the dialog, on its reserved status
 *   line. The real page posts the cancel and lets the next live refresh
 *   show the outcome.
 * - Prototype only: "?cancel=refused" makes the first cancel request fail.
 * - Prototype only: "#menu-open" in the address opens the drawer on load,
 *   so a headless screenshot can show it.
 */
(function () {
  "use strict";

  /** Prototype only: "#menu-open" opens the drawer on load for screenshots. */
  function initScrim() {
    var toggle = document.querySelector("[data-nav-toggle]");
    if (toggle && window.location.hash === "#menu-open") {
      toggle.click();
    }
  }

  /**
   * Wires every [data-cancel-run] button to the confirmation dialog it
   * names. Confirming keeps the dialog open while the request is out: the
   * confirm button is busy, the keep button and Escape are unavailable,
   * and the reason is on the dialog's status line. A refusal is reported
   * there and both buttons work again. On success the dialog closes, focus
   * returns to the row's button, and the row shows "Cancelling", keeping
   * the button's hidden context and updating its title to match.
   */
  function initCancel() {
    var refuseNext = /[?&]cancel=refused(&|$)/.test(window.location.search);
    document.querySelectorAll("[data-cancel-run]").forEach(function (button) {
      var dialog = document.getElementById(button.getAttribute("data-cancel-run"));
      var status = document.getElementById(button.getAttribute("data-status"));
      if (!dialog || !status) {
        return;
      }
      var keep = dialog.querySelector("[data-dialog-keep]");
      var confirm = dialog.querySelector("[data-dialog-confirm]");
      var dialogStatus = dialog.querySelector("[data-dialog-status]");
      var confirmLabel = confirm.textContent;

      /** Sets the dialog's buttons waiting for Sync, or ready again. */
      function setWaiting(waiting) {
        if (waiting) {
          confirm.setAttribute("aria-busy", "true");
          confirm.setAttribute("aria-disabled", "true");
          confirm.innerHTML = '<span class="spinner" aria-hidden="true"></span>' + confirmLabel;
          keep.setAttribute("aria-disabled", "true");
          keep.setAttribute("aria-describedby", dialogStatus.id);
          dialogStatus.classList.remove("is-error");
          dialogStatus.textContent = "Waiting for Sync. A sent cancel can't be taken back.";
        } else {
          confirm.removeAttribute("aria-busy");
          confirm.removeAttribute("aria-disabled");
          confirm.textContent = confirmLabel;
          keep.removeAttribute("aria-disabled");
          keep.removeAttribute("aria-describedby");
        }
      }

      button.addEventListener("click", function () {
        if (button.getAttribute("aria-disabled") !== "true") {
          dialogStatus.classList.remove("is-error");
          dialogStatus.textContent = "";
          dialog.showModal();
        }
      });
      keep.addEventListener("click", function () {
        if (keep.getAttribute("aria-disabled") !== "true") {
          dialog.close();
        }
      });
      // Escape fires "cancel"; while the request is out the dialog stays open.
      dialog.addEventListener("cancel", function (event) {
        if (confirm.getAttribute("aria-disabled") === "true") {
          event.preventDefault();
        }
      });
      // Stop the key too: Chrome ignores a cancelled "cancel" on a second
      // Escape with no click in between.
      dialog.addEventListener("keydown", function (event) {
        if (event.key === "Escape" && confirm.getAttribute("aria-disabled") === "true") {
          event.preventDefault();
        }
      });
      // Safari does not focus a clicked button, so put focus back here.
      dialog.addEventListener("close", function () {
        button.focus();
      });
      confirm.addEventListener("click", function () {
        if (confirm.getAttribute("aria-disabled") === "true") {
          return;
        }
        setWaiting(true);
        window.setTimeout(function () {
          setWaiting(false);
          if (refuseNext) {
            refuseNext = false;
            dialogStatus.classList.add("is-error");
            dialogStatus.innerHTML = '<svg class="icon" aria-hidden="true"><use href="static/icons.svg#i-error"/></svg>' +
              "Not cancelled: Sync didn't answer. Try again.";
            confirm.focus();
            return;
          }
          dialogStatus.textContent = "";
          dialog.close();
          button.setAttribute("aria-disabled", "true");
          button.setAttribute("aria-busy", "true");
          // Keep the row's context ("the Ministry rosters run") in the
          // name and the title, so each row's button stays distinct.
          var what = button.querySelector(".visually-hidden").textContent;
          button.innerHTML = '<span class="spinner" aria-hidden="true"></span>Cancelling' +
            '<span class="visually-hidden"></span>';
          button.lastChild.textContent = what;
          button.title = "Cancelling" + what;
          status.textContent = "Stopping the run…";
        }, 800);
      });
    });
  }

  initScrim();
  initCancel();
})();
