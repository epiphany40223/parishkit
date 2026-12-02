/*
 * Logs and Audit viewer prototype behaviour (#2436; results first, #2517).
 *
 * Logs and Audit share one filter bar, each [data-logs-filters] form wired
 * the same way: Search, Time range and Level (Audit: Actor) in one row,
 * the rest under More filters, whose button counts the ones set. Choosing
 * Custom range opens More filters, where From and To stay in place,
 * read-only and unavailable with their reason, until the range is custom;
 * Step stays focusable but unavailable until a run is entered. Filters
 * apply only on Apply filters (or Enter); Clear filters is unavailable,
 * with its reason, while every filter is at its default. The bar's one
 * reserved line carries Search's error or the result count (announced),
 * then Clear's reason (unannounced; it is Clear's description). A refused
 * Apply's summary goes under that line, above the results. Search help is
 * a toggletip. Rows expand in place, and exports run in place with the
 * spinner on the button that started them.
 */
(function () {
  "use strict";

  var ICON = function (name) {
    return '<svg class="icon" aria-hidden="true"><use href="static/icons.svg#' + name + '"/></svg>';
  };

  /*
   * One viewer request is out at a time (Apply, Clear, Newer records and
   * the exports): the rest of the viewer is held until it is answered, so
   * an older answer never undoes a newer one (UI-R-010). The prototype
   * shows both viewers on one page, so they share the flag.
   */
  var viewer = { busy: false, held: [] };
  var VIEWER_CONTROLS = "[data-apply], [data-clear], [data-newer], [data-export]";

  /**
   * Starts a viewer request: every other viewer control is unavailable
   * (UI-R-013), described by the line that says what is being waited for,
   * and keeps its look until released, so nothing pressed meanwhile is
   * silently ignored.
   */
  function hold(trigger, line) {
    viewer.busy = true;
    viewer.held = [];
    document.querySelectorAll(VIEWER_CONTROLS).forEach(function (control) {
      if (control === trigger) {
        return;
      }
      viewer.held.push([control, control.getAttribute("aria-disabled"), control.getAttribute("aria-describedby")]);
      control.setAttribute("aria-disabled", "true");
      control.setAttribute("aria-describedby", line.id);
    });
  }

  /** Ends the viewer request: each held control gets its own state back. */
  function release() {
    viewer.held.forEach(function (entry) {
      ["aria-disabled", "aria-describedby"].forEach(function (name, i) {
        if (entry[i + 1] === null) {
          entry[0].removeAttribute(name);
        } else {
          entry[0].setAttribute(name, entry[i + 1]);
        }
      });
    });
    viewer.held = [];
    viewer.busy = false;
  }

  /** Says whether a filter field is at its default (text trimmed, as sent). */
  function atDefault(field) {
    return field.value.trim() === field.getAttribute("data-default");
  }

  /**
   * Wires one filter form: conditional fields, Clear availability, Apply.
   * Run and Step are optional (Audit has neither); the search field is the
   * form's own [data-search], and its result count is the form's
   * data-result, if any.
   */
  function initFilters(form) {
    var range = form.querySelector("[data-range]");
    // From and To, under More filters: in place, unavailable unless the
    // range is custom.
    var customFields = form.querySelectorAll("[data-custom-field]");
    var from = customFields[0];
    var to = customFields[1];
    var moreToggle = form.querySelector("[data-more-toggle]");
    var more = moreToggle ? document.getElementById(moreToggle.getAttribute("aria-controls")) : null;
    var moreCount = form.querySelector("[data-more-count]");
    var moreCountWords = form.querySelector("[data-more-count-words]");
    var moreFields = form.querySelectorAll("[data-more-field]");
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
    // Apply's label, with its hidden " filters", put back after working.
    var applyLabel = apply.innerHTML;
    // Summary entries still showing, as [field, list item] pairs.
    var shown = [];

    /**
     * From and To stay in place (moving them would move the fields after
     * them, UI-R-014): read-only and unavailable, with their reason as their
     * help line, unless the range is custom. Leaving Custom range clears
     * their marks, since they are no longer sent or checked.
     */
    function syncRange() {
      var isCustom = range.value === "custom";
      customFields.forEach(function (input) {
        input.readOnly = !isCustom;
        if (isCustom) {
          input.removeAttribute("aria-disabled");
        } else {
          input.setAttribute("aria-disabled", "true");
        }
      });
      form.querySelectorAll("[data-custom-help]").forEach(function (help) {
        help.textContent = !isCustom ? "Choose Custom range in Time range first." :
          help.hasAttribute("data-end") ? "In your time zone. Leave it empty for up to now." :
          "In your time zone. Leave it empty for no start.";
      });
      if (!isCustom) {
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
    /** Opens or closes More filters; the button says which. */
    function setMore(open) {
      if (!moreToggle) {
        return;
      }
      more.hidden = !open;
      moreToggle.setAttribute("aria-expanded", String(open));
    }
    /**
     * More filters says how many of its fields are set, so a closed panel
     * never hides a filter that is narrowing the results.
     */
    function syncMoreCount() {
      if (!moreCount) {
        return;
      }
      var set = Array.prototype.filter.call(moreFields, function (field) {
        return !atDefault(field);
      }).length;
      if (range.value === "custom") {
        set += 1;
      }
      // The pill is hidden from screen readers; the hidden words carry the
      // count with its own separator, so the name reads "More filters, 2 set".
      moreCount.textContent = set ? String(set) : "";
      moreCountWords.textContent = set ? ", " + set + " set" : "";
    }
    /** True while Step is unavailable (aria-disabled, so still focusable). */
    function stepLocked() {
      return !!step && step.getAttribute("aria-disabled") === "true";
    }
    /** Clear filters is unavailable, with its reason, at the defaults. */
    function syncClear() {
      var atDefaults = Array.prototype.every.call(defaults, atDefault);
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
     * (otherwise they are unavailable and not sent, UI-R-014). Either end
     * may be left out, for a range open at that end (the logging spec's
     * filters); when both are given, From can't be after To. A part-typed
     * date reads as empty (value ""), so it is caught by validity.badInput
     * rather than taken as an open end (the form is novalidate). Marks each
     * failing field; returns summary entries.
     */
    function validateCustom() {
      var bad = [];
      var custom = range.value === "custom";
      [[from, "From"], [to, "To"]].forEach(function (pair) {
        var partial = custom && pair[0].validity.badInput;
        setError(pair[0], partial ? "Finish the date and time, or clear it for no limit." : "");
        if (partial) {
          bad.push([pair[0], pair[1] + ": finish the date and time"]);
        }
      });
      // datetime-local values are ISO strings, so they compare as text.
      var ordered = !custom || from.value === "" || to.value === "" || from.value <= to.value;
      if (!ordered) {
        setError(to, "Choose a time on or after From.");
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
     * Puts an error summary under the bar's reserved line, above the
     * results, linking each bad field: arriving there, after the control
     * that was used, it moves no filter or button (UI-R-011). A bad field
     * under More filters opens it, so the link has somewhere to go. When
     * nothing is wrong any more, an earlier summary is only hidden
     * (.is-cleared), keeping its box, so the results never jump up.
     * A refusal also empties the result count, so the line holds Search's
     * error rather than both.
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
      box.innerHTML = ICON("i-error") + '<div class="notice-body"><p class="notice-title">The filters weren\'t applied</p><ul class="logs-summary-list"></ul>' +
        "<p>The results below are from the last filters that worked.</p></div>";
      bad.forEach(function (item) {
        var li = document.createElement("li");
        li.appendChild(window.ParishKit.errorLink(item[0], item[1]));
        box.querySelector("ul").appendChild(li);
        shown.push([item[0], li]);
      });
      status.textContent = "";
      form.querySelector(".logs-bar-status").after(box);
      if (bad.some(function (item) { return more && more.contains(item[0]); })) {
        setMore(true);
      }
      window.ParishKit.showErrorSummary(box);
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
      if (viewer.busy) {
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
      hold(apply, status);
      apply.setAttribute("aria-busy", "true");
      apply.setAttribute("aria-disabled", "true");
      apply.innerHTML = '<span class="spinner" aria-hidden="true"></span>' + applyLabel;
      status.textContent = "Loading records…";
      window.setTimeout(function () {
        apply.removeAttribute("aria-busy");
        apply.removeAttribute("aria-disabled");
        apply.innerHTML = applyLabel;
        release();
        syncClear();
        status.textContent = result;
        // New results: an earlier Newer records line no longer describes them.
        document.querySelectorAll("[data-newer-status]").forEach(function (line) {
          line.textContent = "";
        });
        // The results are replaced, so a summary kept (cleared) while the
        // fields were being fixed goes now: nothing under the pointer moves,
        // and the results come back up under the bar.
        var cleared = form.querySelector(".error-summary.is-cleared");
        if (cleared) {
          cleared.remove();
        }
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

    range.addEventListener("change", function () {
      syncRange();
      // Custom range needs From and To, which live under More filters.
      if (range.value === "custom") {
        setMore(true);
      }
    });
    if (moreToggle) {
      moreToggle.addEventListener("click", function () {
        setMore(moreToggle.getAttribute("aria-expanded") !== "true");
      });
    }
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
      syncMoreCount();
    });
    form.addEventListener("change", function (event) {
      clearMark(event.target);
      syncClear();
      syncMoreCount();
    });
    form.addEventListener("submit", function (event) {
      event.preventDefault();
      if (apply.getAttribute("aria-disabled") !== "true") {
        var active = document.activeElement;
        applyFilters(form.contains(active) ? active : apply);
      }
    });
    clear.addEventListener("click", function () {
      if (clear.getAttribute("aria-disabled") === "true" || viewer.busy) {
        return;
      }
      defaults.forEach(function (field) {
        field.value = field.getAttribute("data-default");
      });
      syncRange();
      syncStep();
      syncClear();
      syncMoreCount();
      clear.focus();
      applyFilters(clear);
    });
    syncRange();
    syncStep();
    syncClear();
    syncMoreCount();
    // UI-R-013: a page shown again from the back/forward cache re-checks
    // its conditional fields and availability, as the browser may have
    // restored field values without firing input events.
    window.addEventListener("pageshow", function (event) {
      if (event.persisted) {
        syncRange();
        syncStep();
        syncClear();
        syncMoreCount();
      }
    });
  }

  /**
   * Search help as a toggletip: the button shows or hides a note that
   * floats over the page, so nothing moves (UI-R-011). The note is also
   * the search field's description, so a screen reader hears it without
   * opening it. Escape, or a click outside, closes it.
   */
  function initTips() {
    document.querySelectorAll("[data-tip-toggle]").forEach(function (button) {
      var tip = document.getElementById(button.getAttribute("aria-controls"));
      // Opening the note says it aloud: its words go into a polite live
      // region, emptied on close. The note itself stays the field's
      // description, heard on the field without opening it.
      var said = document.createElement("span");
      said.className = "visually-hidden";
      said.setAttribute("role", "status");
      button.after(said);
      /** Shows or hides the note, and says it when it opens. */
      function set(open) {
        tip.hidden = !open;
        button.setAttribute("aria-expanded", String(open));
        said.textContent = open ? tip.textContent : "";
        // Only long enough to be announced: the note on screen stays the
        // one copy a screen reader meets when reading on.
        if (open) {
          window.setTimeout(function () {
            said.textContent = "";
          }, 1500);
        }
      }
      button.addEventListener("click", function () {
        set(tip.hidden);
      });
      // Escape closes an open note. Focus goes back to the button only when
      // it was on the button or in the note; anywhere else it stays put.
      document.addEventListener("keydown", function (event) {
        if (event.key === "Escape" && !tip.hidden) {
          var here = document.activeElement === button || tip.contains(document.activeElement);
          set(false);
          if (here) {
            button.focus();
          }
        }
      });
      // Moving focus on (Tab) closes the note, so it never lingers over
      // the controls the person is now using.
      // A click lands on no focusable element (relatedTarget null); the
      // document click handler below decides those, so a click on the
      // note's own text keeps it open.
      button.addEventListener("focusout", function (event) {
        if (!tip.hidden && event.relatedTarget && !tip.contains(event.relatedTarget)) {
          set(false);
        }
      });
      document.addEventListener("click", function (event) {
        if (!tip.hidden && !button.contains(event.target) && !tip.contains(event.target)) {
          set(false);
        }
      });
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

  /**
   * Export in place: spinner on the button, words on its viewer's export
   * line (Logs' or Audit's, the button's own description). The rest of the
   * viewer, the other export included, is held meanwhile.
   */
  function initExport() {
    document.querySelectorAll("[data-export]").forEach(function (button) {
      var status = document.getElementById(button.getAttribute("aria-describedby"));
      var records = button.getAttribute("data-export-records") || "3,214";
      button.addEventListener("click", function () {
        if (button.getAttribute("aria-disabled") === "true" || viewer.busy) {
          return;
        }
        var label = button.innerHTML;
        hold(button, status);
        button.setAttribute("aria-disabled", "true");
        button.setAttribute("aria-busy", "true");
        button.innerHTML = '<span class="spinner" aria-hidden="true"></span>' + button.textContent;
        status.className = "status-line";
        status.textContent = "Preparing export…";
        window.setTimeout(function () {
          button.removeAttribute("aria-disabled");
          button.removeAttribute("aria-busy");
          button.innerHTML = label;
          release();
          status.innerHTML = '<svg class="icon logs-ok" aria-hidden="true"><use href="static/icons.svg#i-ok"/></svg><span></span>';
          status.lastChild.textContent = "Export ready: " + button.getAttribute("data-export") +
            ", " + records + " records. Recorded in Audit.";
          button.focus();
        }, 1500);
      });
    });
  }

  /**
   * Show newer records reads once, in place: its icon becomes the spinner
   * (so the button keeps its width), then its own line says what came.
   * Held, like the rest of the viewer, while another request is out.
   */
  function initNewer() {
    document.querySelectorAll("[data-newer]").forEach(function (button) {
      var line = document.getElementById(button.getAttribute("aria-describedby"));
      var label = button.innerHTML;
      button.addEventListener("click", function () {
        if (button.getAttribute("aria-disabled") === "true" || viewer.busy) {
          return;
        }
        hold(button, line);
        button.setAttribute("aria-busy", "true");
        button.innerHTML = label.replace(/<svg[\s\S]*?<\/svg>/, '<span class="spinner" aria-hidden="true"></span>');
        line.textContent = "Checking for newer records…";
        window.setTimeout(function () {
          button.removeAttribute("aria-busy");
          button.innerHTML = label;
          release();
          line.textContent = "3 newer records added at the top.";
          // The counts follow: three more records, and the shown range.
          var count = document.querySelector("[data-count-line] strong");
          count.textContent = (Number(count.textContent.replace(/\D/g, "")) + 3).toLocaleString("en-US") + " records";
        }, 900);
      });
    });
  }

  document.querySelectorAll("[data-logs-filters]").forEach(initFilters);
  initNewer();
  initTips();
  initRowToggles();
  initExport();
})();
