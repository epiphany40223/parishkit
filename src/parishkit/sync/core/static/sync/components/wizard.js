/*
 * The first-run setup wizard's page behaviour (Sync UI spec, "First-run
 * setup wizard"; UI-R-040). Each step is its own server-rendered page;
 * this script adds what a page cannot do alone:
 *
 * - the primary reads "Continue to <next step>" while the step is
 *   unchanged and "Save and continue" once it has changes;
 * - Back, the step bar, the step list, a review's Change links and Leave
 *   setup never save, and ask in a dialog before discarding changes; the
 *   browser's own prompt covers reloading or closing the tab;
 * - a step that cannot open yet is unavailable, and shows its reason;
 * - while a save is in flight, every way off the step is unavailable and
 *   the primary is busy with "Saving…" (UI-R-023), so nothing is sent
 *   twice (UI-R-010);
 * - only the chosen provider's fields show, and a hidden field is not sent
 *   (UI-R-014);
 * - Show/Hide on a secret, which masks again on submit and on leaving the
 *   page (UI-R-017);
 * - Copy buttons for the redirect address and the key command;
 * - Continue on "Save the master key" is unavailable until its box is
 *   ticked;
 * - a refused step's error summary takes focus, and a field's mark clears
 *   when it is edited (UI-R-015); an out-of-date step's notice takes
 *   focus, and "See the saved version" asks before discarding (UI-R-004);
 * - the setup code form sends one request at a time: once pressed, its
 *   button is busy with "Checking…" and a second press sends nothing, so
 *   a double press cannot spend the single-use code twice (UI-R-010);
 * - the time zone starts as the browser's own until one is saved.
 *
 * It runs on DOMContentLoaded, after sync.js (both are deferred), so its
 * submit listener follows sync.js's, which refuses an unavailable submit
 * first; it shares sync.js's reasons through window.ParishKitSync. No
 * dependencies, no inline script (UI-S-001, UI-S-002).
 */
(function () {
  "use strict";

  /** Wires every setup page; the step's own parts only where present. */
  function init() {
    var sync = window.ParishKitSync;
    var icons = document.body.getAttribute("data-icons") || "";
    focusSummary();
    initEntry(sync);
    initMarks();
    initReveal(icons);
    initCopy(sync);
    var wizard = document.querySelector("[data-wizard]");
    var form = wizard && wizard.querySelector("[data-wizard-form]");
    if (!form || !sync) {
      return;
    }
    var showProvider = initProvider(form);
    initTimeZone(form);

    var next = form.querySelector("[data-next]");
    var dialog = document.querySelector("[data-discard-dialog]");
    var baseline = serialize(form, true);
    var saving = false;
    var leaving = false; // set once a discard or a submit lets the page go

    /**
     * True while the step's fields differ from what the server rendered,
     * and always on a refused step (data-unsaved): it shows the submitted
     * values, which were not saved.
     */
    function dirty() {
      return form.hasAttribute("data-unsaved") || serialize(form, false) !== baseline;
    }

    /** Shows "Save and continue" once the step has changes (UI-R-040). */
    function relabel() {
      var save = next.querySelector('[data-label="save"]');
      if (!save) {
        return;
      }
      var changed = dirty();
      next.querySelector('[data-label="continue"]').toggleAttribute("data-inactive", changed);
      save.toggleAttribute("data-inactive", !changed);
    }

    // "Save the master key": Continue waits for the tickbox.
    var keySaved = form.querySelector("[data-key-saved]");
    /** Continue is unavailable, with its reason, while the box is unticked.
     *  Without the box (another step, or no key that can be used) its reason is
     *  the server's own. */
    function gateOnKey() {
      if (!keySaved) {
        return;
      }
      if (keySaved.checked) {
        sync.removeReason(next, "prerequisite");
      } else {
        sync.addReason(next, "prerequisite");
      }
    }
    if (keySaved) {
      if (!next.hasAttribute("data-reason-prerequisite")) {
        next.setAttribute("data-reason-prerequisite", "Tick “" + keySaved.parentNode.textContent.trim() + "” to continue.");
      }
      keySaved.addEventListener("change", gateOnKey);
    }

    /**
     * Brings the step in line with its fields. They may have been changed
     * before this script ran, or be filled in after it by the browser, without
     * an event, as Back loads the page anew (#4510).
     */
    function restore() {
      showProvider();
      relabel();
      gateOnKey();
    }

    form.addEventListener("input", relabel);
    form.addEventListener("change", relabel);
    restore();
    window.addEventListener("pageshow", restore);

    // Saving: after sync.js's own listener (it refuses an unavailable
    // submit first), the primary is busy and every way off the step is
    // unavailable until the next page loads.
    document.addEventListener("submit", function (event) {
      if (event.target !== form || event.defaultPrevented) {
        return;
      }
      saving = true;
      leaving = true;
      maskSecrets();
      next.setAttribute("aria-busy", "true");
      next.setAttribute("data-reason-busy", "Saving…");
      sync.addReason(next, "busy");
      // Quiet (sync.js's ``quiet``): the primary says "Saving…" for them.
      // A link the server drew unavailable (a locked step) is left as it is.
      document.querySelectorAll("[data-step-link], [data-back], [data-leave]").forEach(function (link) {
        if (!link.hasAttribute("aria-disabled")) {
          sync.quiet(link, true);
          link.setAttribute("data-busy-lock", "");
        }
      });
    });

    // Back from the back/forward cache: the save is over; the page is as
    // it was before it was sent.
    window.addEventListener("pageshow", function (event) {
      if (!event.persisted || !saving) {
        return;
      }
      saving = false;
      leaving = false;
      next.removeAttribute("aria-busy");
      sync.removeReason(next, "busy");
      document.querySelectorAll("[data-busy-lock]").forEach(function (link) {
        sync.quiet(link, false);
        link.removeAttribute("data-busy-lock");
      });
    });

    // The ways off the step: refused while unavailable, asked about when
    // the step has changes.
    var DIALOG = {
      back: ["Discard your changes and go back?", "Discard and go back"],
      step: ["Discard your changes and leave this step?", "Discard and leave this step"],
      leave: ["Discard your changes and leave setup?", "Discard and leave"],
      saved: ["Discard your changes and see the saved version?", "Discard and see the saved version"]
    };
    var stepTitle = wizard.getAttribute("data-step-title");
    document.addEventListener("click", function (event) {
      var link = event.target.closest && event.target.closest("[data-step-link], [data-back], [data-leave]");
      if (!link) {
        return;
      }
      if (link.getAttribute("aria-disabled") === "true") {
        event.preventDefault();
        showTip(link);
        return;
      }
      if (!dirty() || !dialog || typeof dialog.showModal !== "function") {
        return;
      }
      event.preventDefault();
      var kind = link.hasAttribute("data-back") ? "back" :
        link.hasAttribute("data-leave") ? "leave" :
        link.hasAttribute("data-saved-version") ? "saved" : "step";
      dialog.querySelector("[data-discard-title]").textContent = DIALOG[kind][0];
      dialog.querySelector("[data-discard-body]").textContent = kind === "leave" ?
        "Your changes to " + stepTitle + " are not saved. Steps you already saved are kept." :
        "Your changes to " + stepTitle + " are not saved.";
      dialog.querySelector("[data-discard-go]").textContent = DIALOG[kind][1];
      dialog.pkHref = link.getAttribute("href");
      sync.openDialog(dialog, link);
    });
    if (dialog) {
      dialog.querySelector("[data-discard-stay]").addEventListener("click", function () {
        dialog.close();
      });
      dialog.querySelector("[data-discard-go]").addEventListener("click", function () {
        leaving = true;
        maskSecrets();
        window.location.assign(dialog.pkHref);
      });
      // Stay, Escape or the browser closing it: sync.js gives focus back
      // to the link (openDialog; its focus rule, returnFocus).
    }

    // Reloading or closing the tab with changes: the browser's own prompt.
    window.addEventListener("beforeunload", function (event) {
      if (!leaving && dirty()) {
        event.preventDefault();
        event.returnValue = "";
      }
    });
    initTips();
  }

  /* ---- The setup code form -------------------------------------------- */

  /**
   * One request at a time on the setup code form (UI-R-010, UI-R-023): the
   * code is single-use, so a double click or a repeated Enter must not
   * send it twice (the second request would find it already claimed and
   * leave this browser with "already entered" and no claim). Once sent, the
   * button is busy with "Checking…" and later presses are ignored until
   * the next page loads. Runs after sync.js's own submit listener; a page
   * restored from the back/forward cache is usable again.
   */
  function initEntry(sync) {
    var form = document.querySelector("form[data-setup-entry]");
    var button = form && form.querySelector("button[type=submit]");
    if (!button || !sync) {
      return;
    }
    document.addEventListener("submit", function (event) {
      if (event.target !== form) {
        return;
      }
      if (button.getAttribute("aria-busy") === "true") {
        event.preventDefault();
        return;
      }
      if (event.defaultPrevented) {
        return;
      }
      button.setAttribute("aria-busy", "true");
      button.setAttribute("data-reason-busy", "Checking…");
      sync.addReason(button, "busy");
    });
    window.addEventListener("pageshow", function (event) {
      if (event.persisted) {
        button.removeAttribute("aria-busy");
        sync.removeReason(button, "busy");
      }
    });
  }

  /* ---- Changes ------------------------------------------------------- */

  /**
   * The step's named fields as one string, to compare: with ``initial``,
   * the values the server rendered (defaults), not what the browser may
   * have restored. A disabled field (one hidden by UI-R-014) is left out,
   * as it is not sent.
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
        values.push(initial ? defaultOption(el) : el.value);
      } else {
        values.push(initial ? el.defaultValue : el.value);
      }
    });
    return JSON.stringify(values);
  }

  /** The value a select was rendered with. */
  function defaultOption(select) {
    var chosen = Array.prototype.filter.call(select.options, function (option) {
      return option.defaultSelected;
    })[0] || select.options[0];
    return chosen ? chosen.value : "";
  }

  /* ---- Errors (UI-R-015) ---------------------------------------------- */

  /**
   * A refused form's summary, or an out-of-date step's notice, takes focus
   * when the page loads.
   */
  function focusSummary() {
    var summary = document.querySelector("[data-error-summary]:not([hidden]), [data-stale-notice]");
    if (summary) {
      summary.focus();
    }
  }

  /**
   * Editing a marked field clears its mark and its error line, and greys
   * its summary entry out in place (its space is kept: UI-R-011).
   */
  function initMarks() {
    document.addEventListener("input", clear);
    document.addEventListener("change", clear);
    /** Clears the mark of the field (or radio group) just edited. */
    function clear(event) {
      var field = event.target;
      var group = field.closest && field.closest("fieldset");
      var marked = field.getAttribute("aria-invalid") === "true" ? field : null;
      if (!marked && field.type === "radio" && group) {
        marked = group;
      }
      if (!marked) {
        return;
      }
      field.removeAttribute("aria-invalid");
      var ids = (marked.getAttribute("aria-describedby") || "").split(" ");
      ids.forEach(function (id) {
        var error = document.getElementById(id);
        if (error && error.classList.contains("field-error")) {
          error.textContent = "";
        }
      });
      var entry = document.querySelector('[data-error-for="' + field.id + '"]');
      if (entry) {
        entry.parentNode.classList.add("is-cleared");
        entry.setAttribute("tabindex", "-1");
      }
    }
  }

  /* ---- The provider step (UI-R-014) ------------------------------------ */

  /**
   * Shows only the chosen provider's labels, help and fields, and its
   * redirect address. A field inside a hidden part is disabled, so its
   * value is not sent. Returns what does so again, on any step.
   */
  function initProvider(form) {
    var choices = form.querySelectorAll("[data-provider-choice]");
    var redirect = form.querySelector("#w-redirect");
    if (!choices.length) {
      return function () {};
    }
    /** Shows the chosen provider's parts and hides (and disables) the other's. */
    function apply() {
      var chosen = form.querySelector("[data-provider-choice]:checked");
      var kind = chosen ? chosen.value : "google";
      form.querySelectorAll("[data-provider]").forEach(function (el) {
        var shown = el.getAttribute("data-provider") === kind;
        el.hidden = !shown;
        el.querySelectorAll("input, select, textarea").forEach(function (field) {
          field.disabled = !shown;
        });
      });
      if (redirect) {
        redirect.value = redirect.getAttribute("data-redirect-" + kind) || redirect.value;
      }
    }
    choices.forEach(function (choice) {
      choice.addEventListener("change", apply);
    });
    apply();
    return apply;
  }

  /* ---- Time zone ------------------------------------------------------- */

  /**
   * Until a zone is saved, the select starts as this browser's zone when
   * it is one of the choices, and says so. That is the starting value, not
   * an edit, so it does not count as a change.
   */
  function initTimeZone(form) {
    var select = form.querySelector("[data-tz][data-unset]");
    if (!select || !window.Intl) {
      return;
    }
    var zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
    var option = Array.prototype.filter.call(select.options, function (o) {
      return o.value === zone;
    })[0];
    if (!option) {
      return;
    }
    Array.prototype.forEach.call(select.options, function (o) {
      o.defaultSelected = o === option;
    });
    select.value = zone;
    var note = form.querySelector("[data-tz-detected]");
    if (note) {
      note.textContent = "Filled in from this browser's time zone.";
    }
  }

  /* ---- Secrets (UI-R-017) ---------------------------------------------- */

  /** Show/Hide toggles a secret field; the icon and word follow. */
  function initReveal(icons) {
    document.querySelectorAll("[data-reveal]").forEach(function (button) {
      button.addEventListener("click", function () {
        reveal(button, button.getAttribute("aria-pressed") !== "true", icons);
      });
    });
    // Leaving the page masks every secret, so the back/forward cache
    // never brings one back shown.
    window.addEventListener("pagehide", maskSecrets);
  }

  /** Shows (``on``) or masks one secret field. */
  function reveal(button, on, icons) {
    var field = document.getElementById(button.getAttribute("data-reveal"));
    if (!field) {
      return;
    }
    field.type = on ? "text" : "password";
    button.setAttribute("aria-pressed", on ? "true" : "false");
    button.querySelector("[data-reveal-word]").textContent = on ? "Hide" : "Show";
    var use = button.querySelector("use");
    if (use) {
      use.setAttribute("href", (icons || document.body.getAttribute("data-icons") || "") + "#i-" + (on ? "eye-off" : "eye"));
    }
  }

  /** Masks every secret field again. */
  function maskSecrets() {
    document.querySelectorAll("[data-reveal]").forEach(function (button) {
      reveal(button, false);
    });
  }

  /* ---- Copy ------------------------------------------------------------ */

  /**
   * A Copy button copies its field's value (or its element's text) and
   * says so on its status line; where the browser refuses, the text is
   * selected so the person can copy it.
   */
  function initCopy(sync) {
    document.querySelectorAll("[data-copy]").forEach(function (button) {
      button.addEventListener("click", function () {
        var source = document.getElementById(button.getAttribute("data-copy"));
        var line = sync ? sync.statusLine(button) : null;
        var text = "value" in source && source.tagName === "INPUT" ? source.value : source.textContent;
        var write = navigator.clipboard && navigator.clipboard.writeText ?
          navigator.clipboard.writeText(text) : Promise.reject(new Error("no clipboard"));
        write.then(function () {
          say(sync, line, "Copied.", "ok");
        }, function () {
          selectText(source);
          say(sync, line, "Couldn't copy. The text is selected: copy it with your keyboard.", "warn");
        });
      });
    });
  }

  /**
   * Writes a status line through sync.js, its one writer (base.html loads
   * it before this script, so it is always there).
   */
  function say(sync, line, text, kind) {
    if (sync && line) {
      sync.say(line, text, kind);
    }
  }

  /** Selects a field's or an element's text. */
  function selectText(el) {
    if (el.select) {
      el.select();
      return;
    }
    var range = document.createRange();
    range.selectNodeContents(el);
    var selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
  }

  /* ---- Step bar tips ---------------------------------------------------- */

  /** A locked segment that was clicked shows its tip (its reason). */
  function showTip(link) {
    if (link.classList.contains("stepbar-seg")) {
      document.querySelectorAll(".stepbar-seg.is-tip").forEach(function (other) {
        other.classList.remove("is-tip");
      });
      link.classList.add("is-tip");
    }
  }

  /**
   * Escape hides a tip until the pointer or focus leaves its segment
   * (WCAG 1.4.13); leaving clears a clicked tip too.
   */
  function initTips() {
    document.querySelectorAll(".stepbar li").forEach(function (item) {
      function reset() {
        item.classList.remove("tip-dismissed");
        var seg = item.querySelector(".stepbar-seg");
        if (seg) {
          seg.classList.remove("is-tip");
        }
      }
      item.addEventListener("mouseleave", reset);
      item.addEventListener("focusout", reset);
    });
    document.addEventListener("keydown", function (event) {
      if (event.key !== "Escape") {
        return;
      }
      document.querySelectorAll(".stepbar li").forEach(function (item) {
        if (item.matches(":hover") || item.contains(document.activeElement)) {
          item.classList.add("tip-dismissed");
        }
      });
    });
  }

  document.addEventListener("DOMContentLoaded", init);
})();
