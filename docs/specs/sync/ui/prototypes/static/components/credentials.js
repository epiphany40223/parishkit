/*
 * Credentials page prototype behaviour (#2436).
 *
 * Masked secret fields with Show/Hide; Delete asks first in a dialog;
 * Reveal needs a fresh sign-in, then shows the value masked until Show;
 * Replace checks the new value and reports in place; a key file is chosen
 * as a file, and only its name and service account are shown. A saved
 * secret is never sent back to the page: only a revealed value ever
 * reaches it, and only from the (simulated) audited Reveal response, never
 * the markup.
 * Leaving the page masks and clears every secret field (UI-R-017).
 */
(function () {
  "use strict";

  var EYE = '<svg class="icon" aria-hidden="true"><use href="static/icons.svg#i-eye"/></svg>';
  var EYE_OFF = '<svg class="icon" aria-hidden="true"><use href="static/icons.svg#i-eye-off"/></svg>';
  // Synthetic stand-in for a revealed key; obviously not a real one.
  var FAKE_KEY = "ps-EXAMPLE-0000-0000-not-a-real-key";
  // Synthetic Google service account key file for the Replace illustration.
  var FAKE_KEY_FILE = {
    name: "sync-runner-key.json",
    body: JSON.stringify({
      type: "service_account",
      project_id: "example-sync",
      private_key: "-----BEGIN PRIVATE KEY-----\nnot-a-real-key\n-----END PRIVATE KEY-----\n",
      client_email: "sync-runner@example-sync.iam.gserviceaccount.com"
    })
  };

  /** True when an aria-disabled control should ignore a click. */
  function unavailable(button) {
    return button.getAttribute("aria-disabled") === "true";
  }

  /** Puts a button into or out of its in-flight state. */
  function busy(button, on, label) {
    if (on) {
      button.setAttribute("aria-busy", "true");
      button.setAttribute("aria-disabled", "true");
      button.innerHTML = '<span class="spinner" aria-hidden="true"></span>' + label;
    } else {
      button.removeAttribute("aria-busy");
      button.removeAttribute("aria-disabled");
      button.innerHTML = label;
    }
  }

  /** Sizes progress bars from aria-valuenow (CSP forbids inline styles). */
  function sizeBars() {
    document.querySelectorAll(".progress[aria-valuenow]").forEach(function (bar) {
      var max = Number(bar.getAttribute("aria-valuemax")) || 100;
      bar.firstElementChild.style.width = (Number(bar.getAttribute("aria-valuenow")) / max) * 100 + "%";
    });
  }

  /** Masks a secret field again and puts its Show/Hide toggle back to Show. */
  function mask(button) {
    document.getElementById(button.getAttribute("data-secret-toggle")).type = "password";
    button.setAttribute("aria-pressed", "false");
    button.innerHTML = EYE + "Show";
  }

  /** Show/Hide for masked fields: a toggle button, not a switch. */
  function initSecretToggles() {
    document.querySelectorAll("[data-secret-toggle]").forEach(function (button) {
      var input = document.getElementById(button.getAttribute("data-secret-toggle"));
      button.addEventListener("click", function () {
        var show = input.type === "password";
        input.type = show ? "text" : "password";
        button.setAttribute("aria-pressed", String(show));
        button.innerHTML = show ? EYE_OFF + "Hide" : EYE + "Show";
      });
    });
  }

  /**
   * Delete: the dialog names the slots that would lose their credential.
   * Once confirmed the request is in flight and can be neither repeated
   * nor cancelled (UI-R-010): a second click is ignored, and Cancel and
   * Escape are unavailable, with the reason on the dialog's status line.
   */
  function initDelete() {
    var dialog = document.getElementById("delete-dialog");
    var status = document.querySelector("[data-stored-status]");
    var opener = document.querySelector("[data-delete-open]");
    if (!dialog || !opener) {
      return;
    }
    var cancel = dialog.querySelector("[data-dialog-close]");
    var confirm = dialog.querySelector("[data-delete-confirm]");
    var dialogStatus = dialog.querySelector("[data-delete-status]");
    // The family dialog (parishkit.js): held open while the delete is out;
    // focus returns to Delete when it closes without deleting.
    var deleteDialog = window.ParishKit.dialog(dialog, {
      held: function () {
        return unavailable(confirm);
      }
    });
    opener.addEventListener("click", function () {
      if (!unavailable(opener)) {
        deleteDialog.open(opener);
      }
    });
    cancel.addEventListener("click", function () {
      if (!unavailable(cancel)) {
        dialog.close();
      }
    });
    confirm.addEventListener("click", function () {
      if (unavailable(confirm)) {
        return;
      }
      busy(confirm, true, "Delete credential");
      cancel.setAttribute("aria-disabled", "true");
      cancel.setAttribute("aria-describedby", dialogStatus.id);
      dialogStatus.textContent = "Deleting. A delete can't be cancelled once it has started.";
      window.setTimeout(function () {
        busy(confirm, false, "Delete credential");
        cancel.removeAttribute("aria-disabled");
        cancel.removeAttribute("aria-describedby");
        dialogStatus.textContent = "";
        if (dialog.open) {
          dialog.close();
        }
        var row = opener.closest("tr");
        if (!row) {
          return;
        }
        var wrap = row.closest(".table-wrap");
        row.remove();
        status.textContent = "Deleted Slack notifications. The slot slack now has no credential.";
        // The row and its button are gone; focus the table it was in.
        wrap.focus();
      }, 700);
    });
  }

  /**
   * Reveal: sign in again, then reveal; the value stays masked until Show.
   * The value is put into the field only when Reveal completes, standing in
   * for the audited reveal response. Returns a reset that puts the box back
   * to its sign-in step with no value, for when the person leaves the page.
   */
  function initReveal() {
    var box = document.querySelector("[data-reveal]");
    if (!box) {
      return function () {};
    }
    var status = box.querySelector("[data-reveal-status]");
    var signin = box.querySelector("[data-reveal-signin]");
    var go = box.querySelector("[data-reveal-go]");
    var value = box.querySelector("[data-reveal-value]");
    var labels = { signin: signin.innerHTML, go: go.innerHTML };
    var timer = null;
    /** Shows one step of the reveal box and hides the others. */
    function step(name) {
      box.querySelectorAll("[data-reveal-step]").forEach(function (part) {
        part.hidden = part.getAttribute("data-reveal-step") !== name;
      });
    }
    signin.addEventListener("click", function () {
      if (unavailable(signin)) {
        return;
      }
      // The portal sends the browser to the identity provider and back to
      // this page; the prototype only simulates the return.
      busy(signin, true, "Sign in again to reveal");
      status.textContent = "Opening sign-in…";
      timer = window.setTimeout(function () {
        status.textContent = "";
        step("ready");
        go.focus();
      }, 900);
    });
    go.addEventListener("click", function () {
      if (unavailable(go)) {
        return;
      }
      busy(go, true, "Reveal key");
      status.textContent = "Revealing…";
      timer = window.setTimeout(function () {
        status.textContent = "";
        value.value = FAKE_KEY;
        step("shown");
        box.querySelector("[data-secret-toggle]").focus();
      }, 700);
    });
    return function reset() {
      window.clearTimeout(timer);
      value.value = "";
      status.textContent = "";
      [[signin, labels.signin], [go, labels.go]].forEach(function (pair) {
        pair[0].removeAttribute("aria-busy");
        pair[0].removeAttribute("aria-disabled");
        pair[0].innerHTML = pair[1];
      });
      step("signin");
    };
  }

  /**
   * Key file fields (UI-R-017): a Google service account key is chosen as a
   * file, never pasted, so the private key is never on screen. Choosing one
   * reads it in the browser and names the file and its service account in
   * the field's reserved live area; a file that is not a service account
   * key is refused there instead, on the field's error line.
   */
  function initKeyFiles() {
    document.querySelectorAll("[data-key-file]").forEach(function (field) {
      var input = field.querySelector("[data-key-file-input]");
      input.addEventListener("change", function () {
        readKeyFile(field);
      });
    });
  }

  /** Shows the chosen key file's name and service account, or why it is refused. */
  function readKeyFile(field) {
    var input = field.querySelector("[data-key-file-input]");
    var status = field.querySelector("[data-key-file-status]");
    var error = field.querySelector("[data-key-file-error]");
    var file = input.files[0];
    status.textContent = "";
    error.textContent = "";
    input.removeAttribute("aria-invalid");
    if (!file) {
      return;
    }
    file.text().then(function (text) {
      var email = null;
      // A newer choice (or leaving the page) replaced this file meanwhile.
      if (input.files[0] !== file) {
        return;
      }
      try {
        var key = JSON.parse(text);
        if (key.type === "service_account" && key.private_key && key.client_email) {
          email = String(key.client_email);
        }
      } catch (ignore) {
        // Not JSON: refused below like any other wrong file.
      }
      if (email) {
        status.innerHTML = '<svg class="icon cred-ok" aria-hidden="true"><use href="static/icons.svg#i-ok"/></svg><span></span>';
        status.lastChild.textContent = file.name + ": service account " + email + ".";
      } else {
        input.setAttribute("aria-invalid", "true");
        error.innerHTML = '<svg class="icon" aria-hidden="true"><use href="static/icons.svg#i-error"/></svg><span></span>';
        error.lastChild.textContent = file.name + " isn't a service account key file.";
      }
    });
  }

  /** Empties every key file field and its status and error lines. */
  function clearKeyFiles() {
    document.querySelectorAll("[data-key-file]").forEach(function (field) {
      field.querySelector("[data-key-file-input]").value = "";
      readKeyFile(field);
    });
  }

  /**
   * Fills the States section's illustrations: the revealed field with a
   * fake key, and the key file field with a synthetic key file.
   */
  function fillDemo() {
    document.querySelectorAll("[data-reveal-demo]").forEach(function (input) {
      input.value = FAKE_KEY;
    });
    document.querySelectorAll("[data-key-file]").forEach(function (field) {
      var files = new DataTransfer();
      files.items.add(new File([FAKE_KEY_FILE.body], FAKE_KEY_FILE.name, { type: "application/json" }));
      field.querySelector("[data-key-file-input]").files = files.files;
      readKeyFile(field);
    });
  }

  /**
   * UI-R-017: leaving the page masks every secret field and clears what it
   * held, so a page restored from the back/forward cache shows no secret.
   */
  function initLeave(resetReveal) {
    window.addEventListener("pagehide", function () {
      document.querySelectorAll("[data-secret-toggle]").forEach(function (button) {
        mask(button);
        document.getElementById(button.getAttribute("data-secret-toggle")).value = "";
      });
      clearKeyFiles();
      resetReveal();
    });
    // Only the illustration comes back; a real revealed value never does.
    window.addEventListener("pageshow", function (event) {
      if (event.persisted) {
        fillDemo();
      }
    });
  }

  /**
   * Replace: an empty value is refused beside the field; else it is checked
   * and saved. While the request is out the field is read-only (UI-R-010),
   * with "Replacing…" on the form's status line as its reason, so nothing
   * typed meanwhile is wiped when the field is cleared on success.
   */
  function initReplace() {
    var form = document.querySelector("[data-replace]");
    if (!form) {
      return;
    }
    var input = form.querySelector("#new-key");
    var error = form.querySelector("#new-key-error");
    var save = form.querySelector("[data-replace-save]");
    var status = form.querySelector("[data-replace-status]");
    var described = input.getAttribute("aria-describedby");
    /** Makes the field read-only, described by the status line, or editable again. */
    function lockInput(on) {
      input.readOnly = on;
      if (on) {
        input.setAttribute("aria-disabled", "true");
        input.setAttribute("aria-describedby", described + " " + status.id);
      } else {
        input.removeAttribute("aria-disabled");
        input.setAttribute("aria-describedby", described);
      }
    }
    // UI-R-015: editing the field clears its mark; the error line stays
    // reserved, so emptying it does not move anything.
    input.addEventListener("input", function () {
      if (input.hasAttribute("aria-invalid")) {
        input.removeAttribute("aria-invalid");
        error.textContent = "";
      }
    });
    form.addEventListener("submit", function (event) {
      event.preventDefault();
      if (unavailable(save)) {
        return;
      }
      if (!input.value.trim()) {
        input.setAttribute("aria-invalid", "true");
        error.innerHTML = '<svg class="icon" aria-hidden="true"><use href="static/icons.svg#i-error"/></svg>Enter the new key. The saved key stays until you do.';
        input.focus();
        return;
      }
      // UI-R-017: the field masks again as soon as the form is submitted.
      mask(form.querySelector("[data-secret-toggle]"));
      input.removeAttribute("aria-invalid");
      error.textContent = "";
      busy(save, true, "Replace key");
      lockInput(true);
      status.textContent = "Replacing… Checking the new key with ParishSoft.";
      window.setTimeout(function () {
        busy(save, false, "Replace key");
        lockInput(false);
        input.value = "";
        mask(form.querySelector("[data-secret-toggle]"));
        status.innerHTML = '<svg class="icon cred-ok" aria-hidden="true"><use href="static/icons.svg#i-ok"/></svg>Replaced at 1:05 PM. New fingerprint SHA256:b29c…40fd. The next run uses it.';
        save.focus();
      }, 1200);
    });
  }

  sizeBars();
  initSecretToggles();
  initDelete();
  initLeave(initReveal());
  initReplace();
  initKeyFiles();
  fillDemo();
})();
