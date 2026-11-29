/*
 * Logs and Audit viewer prototype behaviour (#2436).
 *
 * Every [data-logs-filters] form (Logs and Audit) is wired the same way.
 * Filters apply only on Apply filters (or Enter); Clear filters is
 * unavailable, with its reason, while every filter is at its default.
 * Custom from/to fields appear only for a custom range, and Step only
 * becomes available once a run is entered (until then it stays focusable,
 * aria-disabled, with its reason as its description). The result count
 * goes on the shared live line; Clear's reason sits beside it, unannounced,
 * as Clear's description. Rows expand in place, and
 * exports run in place with the spinner on the button that started them.
 */
(function () {
  "use strict";

  var ICON = function (name) {
    return '<svg class="icon" aria-hidden="true"><use href="static/icons.svg#' + name + '"/></svg>';
  };

  /**
   * Wires one filter form: conditional fields, Clear availability, Apply.
   * Run and Step are optional (Audit has neither); the search field is the
   * form's own [data-search], and its result count is the form's
   * data-result, if any.
   */
  function initFilters(form) {
    var range = form.querySelector("[data-range]");
    var custom = form.querySelectorAll("[data-custom] input");
    var from = custom[0];
    var to = custom[1];
    var run = form.querySelector("[data-run]");
    var step = form.querySelector("[data-step]");
    var stepHelp = form.querySelector("[data-step-help]");
    var clear = form.querySelector("[data-clear]");
    var apply = form.querySelector("[data-apply]");
    var status = form.querySelector("[data-filter-status]");
    var clearReason = form.querySelector("[data-clear-reason]");
    var defaults = form.querySelectorAll("[data-default]");
    var search = form.querySelector("[data-search]");
    var result = form.getAttribute("data-result") || "Showing 1–50 of 3,214 records.";
    var busy = false;
    // Summary entries still showing, as [field, list item] pairs.
    var shown = [];

    /**
     * Shows the custom from/to fields only for a custom range. Hiding them
     * also clears their marks, since a hidden field is not checked.
     */
    function syncRange() {
      form.querySelectorAll("[data-custom]").forEach(function (field) {
        field.hidden = range.value !== "custom";
      });
      if (range.value !== "custom") {
        clearMark(from);
        clearMark(to);
      }
    }
    /** Step needs a run: unavailable, with its reason, until one is entered. */
    function syncStep() {
      if (!run) {
        return;
      }
      var hasRun = /^\d+$/.test(run.value.trim());
      if (hasRun) {
        step.removeAttribute("aria-disabled");
      } else {
        step.setAttribute("aria-disabled", "true");
        step.value = "";
      }
      stepHelp.textContent = hasRun ? "Steps of run " + run.value.trim() + "." : "Enter a run to choose one of its steps.";
    }
    /** True while Step is unavailable (aria-disabled, so still focusable). */
    function stepLocked() {
      return !!step && step.getAttribute("aria-disabled") === "true";
    }
    /** Clear filters is unavailable, with its reason, at the defaults. */
    function syncClear() {
      var atDefaults = Array.prototype.every.call(defaults, function (field) {
        return field.value === field.getAttribute("data-default");
      });
      if (atDefaults) {
        clear.setAttribute("aria-disabled", "true");
      } else {
        clear.removeAttribute("aria-disabled");
      }
      // The reason is Clear's description, not the shared result line, so
      // it never overwrites (or re-announces over) a result count.
      clearReason.textContent = atDefaults ? "Filters are at their defaults." : "";
    }
    /**
     * Shows or clears one field's error on its reserved line. The line
     * keeps the tallest height it has had (UI-R-011): a shorter message,
     * or none, never pulls the fields below up under the pointer. The
     * height clearMark kept is never dropped.
     */
    function setError(input, message) {
      var line = document.getElementById(input.id + "-error");
      if (line.textContent) {
        line.style.minHeight = line.getBoundingClientRect().height + "px";
      }
      if (message) {
        input.setAttribute("aria-invalid", "true");
        line.innerHTML = ICON("i-error") + "<span></span>";
        line.lastChild.textContent = message;
      } else {
        input.removeAttribute("aria-invalid");
        line.textContent = "";
      }
    }
    /**
     * Checks the custom From/To fields, only while the range is custom
     * (hidden fields are not sent, UI-R-014): both are needed, and From
     * can't be after To. Marks each failing field; returns summary entries.
     */
    function validateCustom() {
      var bad = [];
      var custom = range.value === "custom";
      var fromOk = !custom || from.value !== "";
      var toOk = !custom || to.value !== "";
      // datetime-local values are ISO strings, so they compare as text.
      var ordered = !custom || !fromOk || !toOk || from.value <= to.value;
      setError(from, fromOk ? "" : "Enter the date and time the range starts.");
      setError(to, !toOk ? "Enter the date and time the range ends." : ordered ? "" : "Choose a time on or after From.");
      if (!fromOk) {
        bad.push([from, "From: enter a date and time"]);
      }
      if (!toOk) {
        bad.push([to, "To: enter a date and time"]);
      } else if (!ordered) {
        bad.push([to, "To: choose a time on or after From"]);
      }
      return bad;
    }
    /** Returns the fields that fail validation, after marking each. */
    function validate() {
      var bad = validateCustom();
      var quotes = (search.value.match(/"/g) || []).length;
      setError(search, quotes % 2 ? "A quote is not closed. Add the closing \" or remove the opening one." : "");
      if (quotes % 2) {
        bad.push([search, "Search: a quote is not closed"]);
      }
      if (run) {
        var runOk = run.value.trim() === "" || /^\d+$/.test(run.value.trim());
        setError(run, runOk ? "" : "Enter a run number, like 1482.");
        if (!runOk) {
          bad.push([run, "Run: enter a run number"]);
        }
      }
      return bad;
    }
    /**
     * Puts an error summary at the top of the form, linking each bad field.
     * When nothing is wrong any more, an earlier summary is only hidden
     * (.is-cleared), keeping its box, so Apply and Clear below it never
     * jump up under the pointer (UI-R-011).
     */
    function summarize(bad) {
      var old = form.querySelector(".error-summary");
      shown = [];
      if (!bad.length) {
        if (old) {
          old.classList.add("is-cleared");
        }
        return;
      }
      if (old) {
        old.remove();
      }
      var box = document.createElement("div");
      box.className = "notice notice-danger error-summary";
      box.setAttribute("tabindex", "-1");
      box.innerHTML = ICON("i-error") + '<div class="notice-body"><p class="notice-title">The filters weren\'t applied</p><ul class="logs-summary-list"></ul></div>';
      bad.forEach(function (item) {
        var li = document.createElement("li");
        var a = document.createElement("a");
        a.href = "#" + item[0].id;
        a.textContent = item[1];
        li.appendChild(a);
        box.querySelector("ul").appendChild(li);
        shown.push([item[0], li]);
      });
      form.querySelector(".panel-body").prepend(box);
      box.focus();
    }
    /**
     * UI-R-015: editing a marked field clears its mark, its error line and
     * its summary entry. Nothing collapses (UI-R-011): the error line keeps
     * its height, and the entry, then the whole summary once empty, only
     * turn invisible, so the fields below never move under the pointer.
     * The CSSOM min-height is allowed under the page's CSP.
     */
    function clearMark(input) {
      if (!input || input.getAttribute("aria-invalid") !== "true") {
        return;
      }
      var line = document.getElementById(input.id + "-error");
      input.removeAttribute("aria-invalid");
      if (line) {
        line.style.minHeight = line.getBoundingClientRect().height + "px";
        line.textContent = "";
      }
      shown = shown.filter(function (entry) {
        if (entry[0] !== input) {
          return true;
        }
        entry[1].classList.add("is-cleared");
        return false;
      });
      var box = form.querySelector(".error-summary");
      if (box && !shown.length) {
        box.classList.add("is-cleared");
      }
    }
    /**
     * Applies the filters in place: busy button, then the result count on
     * the live line. One request at a time. Focus goes back to the control
     * that triggered it (Apply, Clear or the field where Enter was pressed)
     * unless the person has moved on to another control meanwhile.
     */
    function applyFilters(trigger) {
      if (busy) {
        return;
      }
      var bad = validate();
      // List the problems in the order the fields appear on the page.
      bad.sort(function (a, b) {
        return a[0].compareDocumentPosition(b[0]) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1;
      });
      summarize(bad);
      if (bad.length) {
        return;
      }
      busy = true;
      apply.setAttribute("aria-busy", "true");
      apply.setAttribute("aria-disabled", "true");
      apply.innerHTML = '<span class="spinner" aria-hidden="true"></span>Apply filters';
      status.textContent = "Loading records…";
      window.setTimeout(function () {
        apply.removeAttribute("aria-busy");
        apply.removeAttribute("aria-disabled");
        apply.textContent = "Apply filters";
        busy = false;
        syncClear();
        status.textContent = result;
        var active = document.activeElement;
        if (!active || active === document.body || active === trigger) {
          trigger.focus();
        }
      }, 700);
    }

    /** While Step is unavailable, puts back any change that got through. */
    function revertStep() {
      if (stepLocked()) {
        step.value = "";
      }
    }

    range.addEventListener("change", syncRange);
    if (run && step) {
      run.addEventListener("input", syncStep);
      // Step stays focusable while unavailable (UI-R-013), so it must
      // refuse to open or change: no pointer open, only Tab moves on, and a
      // change that slips through is reverted before the form's own
      // listeners run.
      step.addEventListener("mousedown", function (event) {
        if (stepLocked()) {
          event.preventDefault();
          step.focus();
        }
      });
      step.addEventListener("keydown", function (event) {
        if (stepLocked() && event.key !== "Tab") {
          event.preventDefault();
        }
      });
      step.addEventListener("input", revertStep);
      step.addEventListener("change", revertStep);
    }
    form.addEventListener("input", function (event) {
      clearMark(event.target);
      syncClear();
    });
    form.addEventListener("change", function (event) {
      clearMark(event.target);
      syncClear();
    });
    form.addEventListener("submit", function (event) {
      event.preventDefault();
      if (apply.getAttribute("aria-disabled") !== "true") {
        var active = document.activeElement;
        applyFilters(form.contains(active) ? active : apply);
      }
    });
    clear.addEventListener("click", function () {
      if (clear.getAttribute("aria-disabled") === "true" || busy) {
        return;
      }
      defaults.forEach(function (field) {
        field.value = field.getAttribute("data-default");
      });
      syncRange();
      syncStep();
      syncClear();
      clear.focus();
      applyFilters(clear);
    });
    syncRange();
    syncStep();
    syncClear();
    // UI-R-013: a page shown again from the back/forward cache re-checks
    // its conditional fields and availability, as the browser may have
    // restored field values without firing input events.
    window.addEventListener("pageshow", function (event) {
      if (event.persisted) {
        syncRange();
        syncStep();
        syncClear();
      }
    });
  }

  /** Expands and collapses a row's fields in place. */
  function initRowToggles() {
    document.querySelectorAll(".logs-toggle-col button[aria-controls]").forEach(function (button) {
      button.addEventListener("click", function () {
        var open = button.getAttribute("aria-expanded") !== "true";
        var label = button.getAttribute("aria-label").replace(/^(Show|Hide)/, open ? "Hide" : "Show");
        document.getElementById(button.getAttribute("aria-controls")).hidden = !open;
        button.setAttribute("aria-expanded", String(open));
        button.setAttribute("aria-label", label);
        button.setAttribute("title", label);
        button.innerHTML = ICON(open ? "i-chevron-down" : "i-chevron-right");
      });
    });
  }

  /** Export in place: spinner on the button, words on the status line. */
  function initExport() {
    var status = document.querySelector("[data-export-status]");
    var buttons = document.querySelectorAll("[data-export]");
    buttons.forEach(function (button) {
      button.addEventListener("click", function () {
        if (button.getAttribute("aria-disabled") === "true") {
          return;
        }
        var label = button.innerHTML;
        buttons.forEach(function (b) {
          b.setAttribute("aria-disabled", "true");
        });
        button.setAttribute("aria-busy", "true");
        button.innerHTML = '<span class="spinner" aria-hidden="true"></span>' + button.textContent;
        status.className = "status-line";
        status.textContent = "Preparing export…";
        window.setTimeout(function () {
          buttons.forEach(function (b) {
            b.removeAttribute("aria-disabled");
          });
          button.removeAttribute("aria-busy");
          button.innerHTML = label;
          status.innerHTML = '<svg class="icon logs-ok" aria-hidden="true"><use href="static/icons.svg#i-ok"/></svg><span></span>';
          status.lastChild.textContent = "Export ready: " + button.getAttribute("data-export") +
            ", 3,214 records. Your browser is saving it. The export is recorded in Audit.";
          button.focus();
        }, 1500);
      });
    });
  }

  document.querySelectorAll("[data-logs-filters]").forEach(initFilters);
  initRowToggles();
  initExport();
})();
