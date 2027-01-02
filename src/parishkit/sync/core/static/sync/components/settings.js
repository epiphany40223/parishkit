/*
 * The Settings pages' behaviour (core spec "Settings"; Sync UI spec,
 * "Settings", "Configuration form" and "Collection table"). One script for
 * every section's page (#2517): each part runs where its controls are. A
 * section saves in place through sync.js's helper (UI-R-010); this script
 * adds what the pages need beyond it:
 *
 * - Save is unavailable with "No changes to save" until its section has
 *   changes, and Add administrator until an address is typed (UI-R-013);
 *   a button that uses what is saved (Send a test message,
 *   data-needs-saved) is unavailable while its page has changes;
 *   before a provider save, the status line says whether it signs everyone
 *   out;
 * - only the chosen provider's fields show, and a hidden field is not sent
 *   (UI-R-014);
 * - the client secret's help asks for a new one once the fields name
 *   another app than the saved one, whose secret would not fit;
 * - Show/Hide on the client secret, which masks again on submit and on
 *   leaving the page (UI-R-017), and Copy for the redirect address;
 * - a choice that is unavailable can be reached, so that its reason is
 *   read, but not made (UI-R-013);
 * - a field's mark clears when it is edited (UI-R-015);
 * - the administrators' row actions ask first in their native <dialog>
 *   (UI-R-032), which stays open while its request is out and shows a
 *   refusal on its own line; once the list is swapped in, the dialog's
 *   outcome moves to the line under the section and focus returns to the
 *   row's button (or the table, when the row is gone);
 * - the address typed in Add rides along with Remove and Unlink account
 *   (their dialogs' data-draft inputs), whose answers swap the section,
 *   so the server shows it again instead of erasing it;
 * - a section is read-only while its save is out, since the answer
 *   replaces it (UI-R-010);
 * - the browser's own prompt before leaving with unsaved changes.
 *
 * Every listener is delegated, so the controls of a swapped-in section
 * work like the first ones. It runs on DOMContentLoaded, after sync.js
 * (both are deferred), so its submit listener follows sync.js's, which
 * refuses an unavailable submit first; it shares sync.js's reasons through
 * window.ParishKitSync. No dependencies, no inline script (UI-S-001,
 * UI-S-002).
 */
(function () {
  "use strict";

  var sync = null;
  var BUSY = /(^|\s)busy(\s|$)/;

  /** Wires the page, when it is a Settings page and sync.js is there. */
  function init() {
    sync = window.ParishKitSync;
    if (!sync || !document.querySelector(".settings")) {
      return;
    }
    restore();
    document.addEventListener("input", onEdit);
    document.addEventListener("change", onEdit);
    document.addEventListener("click", onClick);
    document.addEventListener("submit", onSubmit);
    // Every time the page shows, not only from the back/forward cache: on
    // Back to a page loaded anew, Chromium refills the fields after this
    // script first ran, without an event, and always before pageshow.
    window.addEventListener("pageshow", restore);
    window.addEventListener("pagehide", maskSecrets);
    window.addEventListener("beforeunload", function (event) {
      var forms = document.querySelectorAll("form[data-settings-form]");
      if (Array.prototype.some.call(forms, changed)) {
        event.preventDefault();
        event.returnValue = "";
      }
    });
  }

  /**
   * Brings the page in line with its fields' values, which the browser may
   * have restored without firing any event (Firefox keeps a radio's
   * checkedness on reload and on returning to the page): the chosen
   * provider's fields show, the draft rides along, and each Save follows.
   * The provider's fields come first, since a disabled field is not part
   * of what Save compares.
   */
  function restore() {
    document.querySelectorAll("form[data-settings-form]").forEach(function (form) {
      if (form.querySelector("[data-provider-choice]")) {
        applyProvider(form);
        applySecretHelp(form);
      }
    });
    keepDraft();
    document.querySelectorAll("form[data-settings-form]").forEach(function (form) {
      gate(form, false);
    });
  }

  /* ---- Changes and Save (UI-R-013) ------------------------------------- */

  /**
   * The form's named fields as one string: with ``initial``, the values the
   * server rendered, else the current ones. Hidden inputs (the token, the
   * version) and disabled fields (not sent, UI-R-014) are left out.
   */
  function serialize(form, initial) {
    var values = [];
    form.querySelectorAll("input[name], select[name], textarea[name]").forEach(function (el) {
      if (el.type === "hidden" || el.disabled) {
        return;
      }
      if (el.type === "checkbox" || el.type === "radio") {
        values.push(initial ? el.defaultChecked : el.checked);
      } else if (el.tagName === "SELECT") {
        var chosen = Array.prototype.filter.call(el.options, function (option) {
          return option.defaultSelected;
        })[0] || el.options[0];
        values.push(initial ? (chosen ? chosen.value : "") : el.value);
      } else {
        values.push(initial ? el.defaultValue : el.value);
      }
    });
    return JSON.stringify(values);
  }

  /**
   * Whether a form has something to save: a typed value for a form that
   * needs one (Add administrator); otherwise a refused form (it shows what
   * was submitted, not what is saved) or any field that differs from what
   * the server rendered.
   */
  function changed(form) {
    if (form.hasAttribute("data-needs-value")) {
      return Array.prototype.some.call(form.querySelectorAll("input[type=text]"), function (input) {
        return input.value.trim() !== "";
      });
    }
    return form.hasAttribute("data-refused") || serialize(form, false) !== serialize(form, true);
  }

  /**
   * Makes the form's submit button available exactly while it has changes,
   * and the provider form's hint follows them; ``edited``: called for the
   * person's edit (see the hint below). An out-of-date form keeps its own
   * reason until the page is reloaded.
   */
  function gate(form, edited) {
    var save = form.querySelector("button[type=submit][data-reason-prerequisite]");
    if (!save || form.hasAttribute("data-stale")) {
      return;
    }
    document.querySelectorAll("button[data-needs-saved]").forEach(function (button) {
      if (changed(form)) {
        sync.addReason(button, "prerequisite");
      } else {
        sync.removeReason(button, "prerequisite");
      }
    });
    var line = form.hasAttribute("data-saved-kind") ? document.getElementById("provider-status") : null;
    if (!changed(form)) {
      sync.addReason(save, "prerequisite");
      if (line) {
        sync.hint(line, ""); // nothing to save: nothing to say about saving
      }
      return;
    }
    sync.removeReason(save, "prerequisite");
    if (line) {
      // A hint, not an outcome (sync.js's ``hint``): it shows while the
      // line has nothing else to say, so bringing the page in line with
      // its fields (``restore``, on pageshow too) never replaces an
      // outcome, such as a save that didn't finish while the page was
      // away. While Save is unavailable for another reason (its request
      // out, maintenance), that reason's words take the line and the hint
      // waits, never sharing it (Sync UI spec, "Status lines"; UI-R-013).
      // An edit is the person's next step: the last outcome goes, as
      // before, and the hint shows.
      sync.hint(line, signsOut(form) ?
        "Saving signs every administrator out, you included." :
        "Saving keeps everyone signed in.", signsOut(form) ? "warn" : "");
      if (edited && !save.hasAttribute("data-unavailable")) {
        sync.say(line, "");
      }
    }
  }

  /** Whether the provider form's kind, client ID or tenant differs from the saved one. */
  function signsOut(form) {
    var kind = form.querySelector("[data-provider-choice]:checked");
    var tenant = form.querySelector("[name=tenant_id]");
    var now = [
      kind ? kind.value : "",
      form.querySelector("[name=client_id]").value.trim(),
      tenant && !tenant.disabled ? tenant.value.trim().toLowerCase() : ""
    ];
    var saved = [
      form.getAttribute("data-saved-kind"),
      form.getAttribute("data-saved-client"),
      (form.getAttribute("data-saved-tenant") || "").toLowerCase()
    ];
    return saved[0] !== "" && now.join("\n") !== saved.join("\n");
  }

  /** An edit: the provider's fields follow its choice, a mark clears, Save follows. */
  function onEdit(event) {
    var field = event.target;
    var form = field.form;
    if (!form) {
      return;
    }
    if (field.hasAttribute("data-provider-choice")) {
      applyProvider(form);
    }
    if (form.hasAttribute("data-saved-kind")) {
      applySecretHelp(form);
    }
    clearMark(field);
    if (field.id === "s-admin-address") {
      keepDraft();
    }
    if (form.hasAttribute("data-settings-form")) {
      gate(form, true);
    }
  }

  /**
   * Copies the address typed in Add into every row action's dialog form.
   * Kept current on each edit, not at submit, so it is in place whichever
   * submit listener (this one or sync.js's) reads the form first.
   */
  function keepDraft() {
    var field = document.getElementById("s-admin-address");
    document.querySelectorAll("input[data-draft]").forEach(function (input) {
      input.value = field ? field.value : "";
    });
  }

  /* ---- The provider's own fields (UI-R-014) ---------------------------- */

  /**
   * Shows the chosen provider's labels, help and fields and hides (and
   * disables, so it is not sent) the other's; the redirect address follows.
   */
  function applyProvider(form) {
    var chosen = form.querySelector("[data-provider-choice]:checked");
    var kind = chosen ? chosen.value : "google";
    form.querySelectorAll("[data-provider]").forEach(function (el) {
      var shown = el.getAttribute("data-provider") === kind;
      el.hidden = !shown;
      el.querySelectorAll("input, select, textarea").forEach(function (input) {
        input.disabled = !shown;
      });
    });
    var redirect = form.querySelector("[data-redirect-" + kind + "]");
    if (redirect) {
      redirect.value = redirect.getAttribute("data-redirect-" + kind);
    }
  }

  /**
   * A saved secret belongs to one app: while the fields name another than
   * the saved one (the change that signs everyone out), the secret's help
   * asks for the new app's, as the server will. With no secret saved there
   * is one wording, and nothing to choose.
   */
  function applySecretHelp(form) {
    var other = signsOut(form);
    var helps = form.querySelectorAll("[data-secret-help]");
    helps.forEach(function (words) {
      words.hidden = (words.getAttribute("data-secret-help") === "new") !== other;
    });
    if (helps.length) {
      form.querySelector("[name=client_secret]").placeholder = other ? "" : "Saved";
    }
  }

  /* ---- Marks (UI-R-015) ------------------------------------------------- */

  /**
   * Editing a marked field (or a radio of a marked group) clears its mark
   * and its error line, and its summary entry goes but keeps its space
   * (UI-R-011).
   */
  function clearMark(field) {
    var group = field.type === "radio" ? field.closest("fieldset") : null;
    var marked = group || (field.getAttribute("aria-invalid") === "true" ? field : null);
    if (!marked) {
      return;
    }
    var choices = group ? group.querySelectorAll("input[type=radio]") : [field];
    choices.forEach(function (each) {
      each.removeAttribute("aria-invalid");
    });
    (marked.getAttribute("aria-describedby") || "").split(" ").forEach(function (id) {
      var error = document.getElementById(id);
      if (error && error.classList.contains("field-error")) {
        error.textContent = "";
      }
    });
    var entry = document.querySelector('[data-error-for="' + choices[0].id + '"]');
    if (entry) {
      entry.parentNode.classList.add("is-cleared");
      entry.setAttribute("tabindex", "-1");
    }
  }

  /* ---- Buttons: Show/Hide, Copy, a dialog's Cancel ---------------------- */

  /**
   * Routes a click to Show/Hide, Copy or a dialog's Cancel, and refuses one
   * on an unavailable choice. An arrow key on a group of choices is a click
   * too, and a refused one leaves the choice as it was and the focus where
   * the key went.
   */
  function onClick(event) {
    if (event.target.type === "radio" && event.target.getAttribute("aria-disabled") === "true") {
      event.preventDefault();
      return;
    }
    var button = event.target.closest && event.target.closest("button");
    if (!button) {
      return;
    }
    if (button.hasAttribute("data-reveal")) {
      reveal(button, button.getAttribute("aria-pressed") !== "true");
    } else if (button.hasAttribute("data-copy")) {
      copy(button);
    }
  }

  /** Shows (``on``) or masks one secret field; the icon and word follow. */
  function reveal(button, on) {
    var field = document.getElementById(button.getAttribute("data-reveal"));
    if (!field) {
      return;
    }
    field.type = on ? "text" : "password";
    button.setAttribute("aria-pressed", on ? "true" : "false");
    button.querySelector("[data-reveal-word]").textContent = on ? "Hide" : "Show";
    var use = button.querySelector("use");
    if (use) {
      use.setAttribute("href", (document.body.getAttribute("data-icons") || "") + "#i-" + (on ? "eye-off" : "eye"));
    }
  }

  /** Masks every secret field again. */
  function maskSecrets() {
    document.querySelectorAll("[data-reveal]").forEach(function (button) {
      reveal(button, false);
    });
  }

  /**
   * Copies the field's value and says so on the button's status line;
   * where the browser refuses, the text is selected for the keyboard.
   */
  function copy(button) {
    var source = document.getElementById(button.getAttribute("data-copy"));
    var line = sync.statusLine(button);
    var write = navigator.clipboard && navigator.clipboard.writeText ?
      navigator.clipboard.writeText(source.value) : Promise.reject(new Error("no clipboard"));
    write.then(function () {
      sync.say(line, "Copied.", "ok");
    }, function () {
      source.select();
      sync.say(line, "Couldn't copy. The text is selected: copy it with your keyboard.", "warn");
    });
  }

  /* ---- Row actions and their dialogs (UI-R-032) ------------------------- */

  /** Whether the dialog's request is out (sync.js marks its form busy). */
  function busy(dialog) {
    var form = dialog && dialog.querySelector("form");
    return !!form && sending(form);
  }

  /**
   * A row action's form opens its dialog instead of submitting (sync.js has
   * already refused it if it is unavailable). A dialog's own form has just
   * been sent by sync.js: its Cancel waits, and the answer is followed.
   */
  function onSubmit(event) {
    var form = event.target;
    maskSecrets();
    if (form.hasAttribute("data-confirm")) {
      if (event.defaultPrevented) {
        return;
      }
      event.preventDefault();
      var dialog = document.getElementById(form.getAttribute("data-confirm"));
      dialog.pkOpener = event.submitter ? event.submitter.id : "";
      // Cancel or Escape: sync.js gives focus back to the row's button
      // (UI-R-032's dialogs) by its focus rule (returnFocus), however often
      // the dialog was closed and opened again meanwhile (a second Escape
      // while its request is out). Closing also resets the dialog's form,
      // so the address typed in Add is copied in again as it opens.
      keepDraft();
      sync.openDialog(dialog, event.submitter || null);
      return;
    }
    if (!sent(form)) {
      return;
    }
    var open = form.closest("dialog");
    if (open) {
      follow(open, form, event.submitter);
    } else {
      hold(form, event.submitter);
    }
  }

  /** Whether the form's request is out (sync.js marks the form busy). */
  function sending(form) {
    return BUSY.test(form.getAttribute("data-unavailable") || "");
  }

  /**
   * Whether this submit sent a request: sync.js's listener (which runs
   * first) has just made the form busy, and it was not already busy with
   * an earlier one. A second press while a request is out is refused by
   * sync.js but still fires "submit"; it must not be followed or held a
   * second time. The mark goes when the form's busy reason does.
   */
  function sent(form) {
    if (!sending(form) || form.pkSent) {
      return false;
    }
    form.pkSent = true;
    var observer = new MutationObserver(function () {
      if (!sending(form)) {
        observer.disconnect();
        form.pkSent = false;
      }
    });
    observer.observe(form, { attributes: true, attributeFilter: ["data-unavailable"] });
    return true;
  }

  /**
   * Keeps a section read-only while its save is out (UI-R-010: one request
   * at a time). The answer replaces the whole section, so an edit made
   * meanwhile would be lost without a word. Text fields become read-only
   * (focus stays where it is, and a screen reader says why typing does
   * nothing); the section's other controls (choices with their labels,
   * Copy, Show, the row actions) are inert; sync.js's hold does this for
   * every page. The submitter keeps its spinner and working words
   * (UI-R-023). When the request ends without a swap (a refusal sync.js
   * shows on the line, such as an update starting), exactly what was
   * changed here is undone; a swapped-in section starts fresh.
   */
  function hold(form, submitter) {
    var region = document.getElementById(form.getAttribute("data-inplace-region"));
    if (!region) {
      return;
    }
    // sync.js's one hold for every page: it also makes a held choice's
    // label inert, since a click there would still change the choice.
    var held = sync.hold(region, submitter, { buttons: true, skipDialogs: true });
    var observer = new MutationObserver(function () {
      if (!sending(form)) {
        observer.disconnect();
        sync.release(held);
      }
    });
    observer.observe(form, { attributes: true, attributeFilter: ["data-unavailable"] });
  }

  /**
   * Follows a dialog's request until it is answered. One observer sees both
   * the form's busy reason going and the region being swapped, in the order
   * sync.js does them, so the two outcomes are told apart:
   *
   * - swapped: the list (with its dialogs) was replaced, so the open
   *   dialog went with it; the outcome sync.js wrote on the dialog's line
   *   moves to the section's line, and focus goes to the row's button, or
   *   the table when the row is gone (an error summary sync.js focused
   *   keeps the focus);
   * - not swapped (a refusal sync.js showed on the dialog's line, such as
   *   an update starting): the dialog stays open.
   *
   * Its Cancel (data-dialog-close) is sync.js's: unavailable while the
   * request is out, with the request's working words on the dialog's
   * line, and Escape does nothing meanwhile (submitInPlace, initDialogs).
   */
  function follow(dialog, form, submitter) {
    var oldLine = submitter ? sync.statusLine(submitter) : null;
    var lineId = oldLine ? oldLine.id : "";
    var region = document.getElementById(form.getAttribute("data-inplace-region"));
    var observer = new MutationObserver(function (records) {
      var swapped = records.some(function (record) {
        return record.type === "childList";
      });
      if (swapped) {
        observer.disconnect();
        if (dialog.open) {
          dialog.close();
        }
        moveOutcome(document.getElementById(lineId) || oldLine);
        if (!region.contains(document.activeElement) || document.activeElement === document.body) {
          // Unlink's button goes with the link: then the row's Remove.
          var opener = document.getElementById(dialog.pkOpener) ||
            document.getElementById(dialog.pkOpener.replace(/^unlink-/, "remove-"));
          sync.refocus(opener || document.getElementById("admins-table"));
        }
      } else if (!busy(dialog)) {
        observer.disconnect();
      }
    });
    observer.observe(region, { childList: true });
    observer.observe(form, { attributes: true, attributeFilter: ["data-unavailable"] });
  }

  /** Moves a dialog line's outcome (its words and kind) to the section's line. */
  function moveOutcome(line) {
    var target = document.getElementById("admins-result");
    // An empty line has no outcome to move, and must not clear the one
    // already there.
    if (!line || !target || !sync.outcome(line).text) {
      return;
    }
    sync.moveOutcome(line, target);
  }

  document.addEventListener("DOMContentLoaded", init);
})();
