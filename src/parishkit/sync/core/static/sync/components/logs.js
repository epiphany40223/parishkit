/*
 * The Logs and Audit pages' behaviour (#2215; Sync UI spec, "Logs and
 * Audit"; prototype logs.html). The viewer region's forms (Apply filters,
 * Clear filters, Previous, Next, Rows per page) are GET forms that
 * sync.js's helper sends in place (submitInPlace, UI-R-010); this script
 * adds what the page needs beyond it:
 *
 * - the custom range is typed in the browser's zone and sent as ISO 8601
 *   with the browser's offset at that time; a sent value is shown in
 *   local time again, and sent unchanged unless its field is edited
 *   (UI-R-018); a typed time the clocks skipped, or an unfinished one, is
 *   refused at its field (UI-R-015);
 * - From and To are unavailable, with their reason, unless the range is
 *   custom; they stay in place, since hiding them would move the fields
 *   after them (UI-R-014, UI-R-011). Step loses its list as the run is
 *   edited, until that run is applied;
 * - More filters opens the band of less-used fields, and says how many of
 *   them are set; the band stays as the person left it over an answer
 *   (#2517);
 * - Clear filters is unavailable, with its reason, while what is shown
 *   and every field are at the defaults, re-checked on each edit
 *   (UI-R-013);
 * - a field's mark clears when it is edited (UI-R-015);
 * - after each swap, the address becomes the view's (history.replaceState),
 *   so a reload shows the same view; Rows per page applies on change
 *   (UI-R-016: the choice is the action) and keeps focus;
 * - a row's fields expand in place (aria-expanded, aria-controls);
 * - Newer records and the exports read through sync.js's read() (no queue,
 *   busy flag or abort logic of their own: the buttons' busy reason is
 *   sync.js's), with the one working indicator (UI-R-023). The exports
 *   stand in the page's heading, outside the region, and take the results'
 *   filters from it as they are pressed;
 * - one viewer request at a time: while one is out, every other viewer
 *   control, the exports included, is held (holdViewer), so answers never
 *   cross.
 *
 * Listeners are delegated to the viewer region (and the exports' group), so
 * a swapped-in viewer works like the first. No dependencies, no inline
 * script (UI-S-001, UI-S-002).
 */
(function () {
  "use strict";

  var sync = null;
  var view = null;
  // The exports' group, in the page's heading.
  var exports = null;
  // Whether More filters is open: a swapped-in viewer opens like the last.
  var bandOpen = false;
  // The id of the control to focus after the next swap, when the control
  // that acted was a field rather than a submit button (Rows per page).
  var refocus = "";
  var STOPPED = "Export failed: Sync stopped responding while preparing the file. Try again.";
  var SKIPPED = "That time doesn't exist here: the clocks went forward. Choose a time outside the change.";
  var UNFINISHED = "Finish the date and time, or clear it for no limit.";
  // A refusal of this script's own (checkTimes), which has no summary; the
  // server's refusals have one.
  var REFUSED = "The filters weren't applied: fix the problem marked above.";
  var BUSY = /(^|\s)busy(\s|$)/;
  var DAY_MS = 86400000;

  /** Wires the page, when it is a Logs or Audit page and sync.js is there. */
  function init() {
    sync = window.ParishKitSync;
    view = document.getElementById("logs-viewer");
    exports = document.getElementById("logs-page-actions");
    if (!sync || !view || !exports) {
      return;
    }
    prepare();
    // sync.js replaces the region's content (its swap): prepare the new
    // controls and write the view's address.
    new MutationObserver(afterSwap).observe(view, { childList: true });
    view.addEventListener("input", onEdit);
    view.addEventListener("change", onEdit);
    view.addEventListener("click", onClick);
    exports.addEventListener("click", onClick);
    // Before sync.js's listener (on the document): a skipped time stops
    // Apply here. After it: a request sync.js sent holds the viewer.
    view.addEventListener("submit", checkTimes);
    document.addEventListener("submit", onSent);
    // A read that ends without replacing the viewer (refused, unanswered,
    // lost when the page came back) asks for no focus any more: the next
    // swap is another request's, and must not send focus to a field the
    // person left long ago (``afterSwap``). sync.js's "parishkit:ended"
    // doesn't bubble (hence capture), and comes before a swap's observer
    // runs, so a read that swapped still has its focus to give.
    document.addEventListener("parishkit:ended", function (event) {
      if (view.contains(event.target) && !event.detail.swapped) {
        refocus = "";
      }
    }, true);
    // UI-R-013: a page shown again by Back re-checks what is available and
    // what More filters counts, as the browser may have put the fields'
    // values back without events: from the back/forward cache, or into a page
    // loaded anew, after this script ran (#4510). It does not redraw the time
    // fields: they hold what the person typed, which may differ from what
    // was last sent.
    window.addEventListener("pageshow", syncAvailability);
  }

  /** Brings the filter form in line with its values: local times,
   *  availability, and More filters open if it was, or if the server opened
   *  it (a field in it is in error). */
  function prepare() {
    view.querySelectorAll("[data-local-for]").forEach(showLocal);
    syncAvailability();
    openBand(bandOpen || !document.getElementById("lf-more").hidden);
  }

  /* ---- More filters (#2517) ---------------------------------------------- */

  /** Opens or closes the band, and remembers it for the next viewer. */
  function openBand(open) {
    bandOpen = open;
    document.getElementById("lf-more").hidden = !open;
    document.getElementById("lf-more-toggle").setAttribute("aria-expanded", String(open));
  }

  /** Opens the band when ``field`` is in it, so that it can take focus. */
  function reveal(field) {
    if (field && document.getElementById("lf-more").contains(field)) {
      openBand(true);
    }
  }

  /**
   * Says on More filters how many filters in the band are set, as the server
   * counts them (logbook.pages): each field with a value, and a custom range
   * as one. The words are for a screen reader, in the button's name.
   */
  function countBand() {
    var range = view.querySelector("[data-range]");
    var set = range.value === "custom" ? 1 : 0;
    view.querySelectorAll("[data-more-field]").forEach(function (field) {
      set += field.value.trim() ? 1 : 0;
    });
    view.querySelector("[data-more-count]").textContent = set ? String(set) : "";
    view.querySelector("[data-more-words]").textContent = set ? " (" + set + " set)" : "";
  }

  /** After a swap: prepare, write the address, and put focus back if asked. */
  function afterSwap() {
    prepare();
    var state = view.querySelector("[data-logs-state]");
    if (state) {
      var query = state.getAttribute("data-query");
      window.history.replaceState(window.history.state, "", window.location.pathname + (query ? "?" + query : ""));
    }
    if (refocus) {
      var target = document.getElementById(refocus);
      refocus = "";
      if (target && (document.activeElement === document.body || !document.activeElement)) {
        sync.refocus(target);
      }
    }
  }

  /* ---- The custom range (UI-R-018) --------------------------------------- */

  /** Two digits. */
  function pad(n) {
    return (n < 10 ? "0" : "") + n;
  }

  /**
   * Shows the sent value of a custom range's end (ISO 8601 with an offset,
   * or Z) in the visible datetime-local field, in the browser's zone, and
   * remembers both: while the field still shows that, the value is sent
   * as it came (sendLocal). The field drops its seconds, and its wall time
   * may be the second one of a fall-back hour, so rewriting it would move
   * a boundary the person never touched.
   */
  function showLocal(input) {
    var sent = document.getElementById(input.getAttribute("data-local-for"));
    var when = sent && sent.value ? new Date(sent.value) : null;
    input.pkShown = null;
    if (!when || isNaN(when.getTime())) {
      return;
    }
    input.value = when.getFullYear() + "-" + pad(when.getMonth() + 1) + "-" + pad(when.getDate()) +
      "T" + pad(when.getHours()) + ":" + pad(when.getMinutes());
    input.pkShown = { local: input.value, sent: sent.value };
  }

  /** The browser's offset from UTC, in minutes east, at the instant ``ms``. */
  function offsetAt(ms) {
    return -new Date(ms).getTimezoneOffset();
  }

  /**
   * The offset (minutes east of UTC) at which the browser's clocks read
   * ``local`` ("2026-11-28T13:05"), or null when they never do. Date's own
   * parsing can't say: it quietly moves a skipped time.
   *
   * A zone changes its offset at most once around one wall time, so the
   * candidates are the offsets a day before and a day after it; one is
   * right when the instant it gives really has that offset.
   *
   * - None right: the spring-forward gap (2026-03-08T02:30 in New York),
   *   a time the clocks skipped; null.
   * - Both right: the fall-back overlap (2026-11-01T01:30 in New York
   *   happens twice). The earlier instant is chosen, the offset from
   *   before the change, as ECMAScript's Date does; computing it here
   *   makes every engine choose the same.
   */
  function offsetFor(local) {
    var part = local.split(/[-T:]/).map(Number);
    var wall = Date.UTC(part[0], part[1] - 1, part[2], part[3], part[4], part[5] || 0);
    var found = null;
    [offsetAt(wall - DAY_MS), offsetAt(wall + DAY_MS)].forEach(function (offset) {
      // A larger offset east is an earlier instant for the same wall time.
      if (offsetAt(wall - offset * 60000) === offset && (found === null || offset > found)) {
        found = offset;
      }
    });
    return found;
  }

  /**
   * Writes a typed local time into its hidden, sent field: the
   * datetime-local value plus the browser's offset at that time
   * ("2026-11-28T13:05-05:00"), which the server reads (query.parse_time).
   * Returns false for a time the clocks skipped (offsetFor), which Apply
   * refuses (checkTimes); it is sent without an offset, which the server
   * would refuse too. A field still showing the value it came with
   * (showLocal) sends that value unchanged.
   */
  function sendLocal(input) {
    var sent = document.getElementById(input.getAttribute("data-local-for"));
    var local = input.value;
    if (input.pkShown && local === input.pkShown.local) {
      sent.value = input.pkShown.sent;
      return true;
    }
    if (!/^\d{4}-\d\d-\d\dT\d\d:\d\d/.test(local)) {
      sent.value = local; // empty, or refused by the server with a message
      return true;
    }
    var offset = offsetFor(local);
    if (offset === null) {
      sent.value = local;
      return false;
    }
    var sign = offset < 0 ? "-" : "+";
    offset = Math.abs(offset);
    sent.value = local + sign + pad(Math.floor(offset / 60)) + ":" + pad(offset % 60);
    return true;
  }

  /**
   * Apply with a custom range end that the clocks skipped, or that is typed
   * only in part (its value is then empty, which would pass for an open
   * end, so the browser's own badInput tells): nothing is sent (sync.js
   * never sees the submission); the field is marked with its message on its
   * reserved line (UI-R-015), the bar's line says why, and focus goes to
   * the first one marked, in More filters, which opens if it was closed.
   * Editing it clears the mark.
   */
  function checkTimes(event) {
    var range = view.querySelector("[data-range]");
    if (event.target.id !== "lf-form" || !range || range.value !== "custom") {
      return;
    }
    var refused = Array.prototype.filter.call(view.querySelectorAll("[data-local-for]"), function (input) {
      return !sendLocal(input) || input.validity.badInput;
    });
    if (!refused.length) {
      return;
    }
    event.preventDefault();
    event.stopPropagation();
    refused.forEach(function (input) {
      input.setAttribute("aria-invalid", "true");
      var error = document.getElementById(input.id + "-error");
      error.textContent = "";
      error.appendChild(errorIcon());
      error.appendChild(document.createTextNode(input.validity.badInput ? UNFINISHED : SKIPPED));
    });
    sync.say(document.getElementById("lf-status"), REFUSED, "error");
    reveal(refused[0]);
    refused[0].focus({ preventScroll: true });
  }

  /** The error icon a field's error line starts with (logs_field_error.html). */
  function errorIcon() {
    var svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("class", "icon");
    svg.setAttribute("aria-hidden", "true");
    var use = document.createElementNS("http://www.w3.org/2000/svg", "use");
    use.setAttribute("href", (document.body.getAttribute("data-icons") || "") + "#i-error");
    svg.appendChild(use);
    return svg;
  }

  /* ---- Conditional fields (UI-R-013, UI-R-014) --------------------------- */

  /**
   * Makes a field available or not, in place: unavailable is read-only
   * (still focusable) with sync.js's "prerequisite" reason, said on its
   * help line (its data-reason-line), which sync.js draws: the help's own
   * hint (From's and To's "For a custom range.", which is also why).
   */
  function setAvailable(input, available) {
    input.readOnly = !available;
    if (available) {
      sync.removeReason(input, "prerequisite");
    } else {
      sync.addReason(input, "prerequisite");
    }
  }

  /**
   * From and To apply only to a custom range: otherwise they are
   * unavailable and their sent fields disabled, so not sent. Step lists the
   * steps of the run that was applied: with another run typed, or none, it
   * has only "Any step", and its help says what to do.
   */
  function syncAvailability() {
    var range = view.querySelector("[data-range]");
    var custom = !!range && range.value === "custom";
    view.querySelectorAll("[data-local-for]").forEach(function (input) {
      setAvailable(input, custom);
      document.getElementById(input.getAttribute("data-local-for")).disabled = !custom;
    });
    var run = view.querySelector("[data-run]");
    var step = view.querySelector("[data-step]");
    if (run && step) {
      // Its list is that of the run that was applied.
      var typed = run.value.trim();
      if (typed !== step.getAttribute("data-step")) {
        step.length = 1;
        step.setAttribute("data-step", "");
        document.getElementById("lf-step-help").textContent = typed ? "Apply the run first." : "Enter a run first.";
      }
    }
    countBand();
    syncClear();
  }

  /**
   * Clear filters is unavailable, with its reason, while the results are
   * the defaults' (the server's data-at-defaults: no filter applied, none
   * in error) and every field still holds its default (data-default), as
   * in the prototype; any edit, or results from other filters, make it
   * available. Rows per page counts as applied: it applies on change.
   *
   * The reason is sync.js's "prerequisite" (its words the server's
   * data-reason-prerequisite), said on Clear's description beside the
   * filters' line (lf-clear-reason): Clear declares that line
   * (data-reason-line) only while the reason holds, so its own request,
   * which can only go while it is available, says its working words on
   * the filters' line (data-inplace-status) as Apply's do.
   */
  function syncClear() {
    var clear = document.getElementById("lf-clear");
    if (!clear) {
      return;
    }
    var atDefaults = clear.hasAttribute("data-at-defaults") &&
      Array.prototype.every.call(view.querySelectorAll("[data-default]"), function (field) {
        return field.value === field.getAttribute("data-default");
      });
    if (atDefaults) {
      clear.setAttribute("data-reason-line", "lf-clear-reason");
      sync.addReason(clear, "prerequisite");
    } else if (clear.hasAttribute("data-reason-line")) {
      sync.removeReason(clear, "prerequisite"); // drawn on its line, then
      clear.removeAttribute("data-reason-line");
    }
  }

  /* ---- Edits ------------------------------------------------------------ */

  /**
   * UI-R-015: editing a marked field clears its mark and its error line;
   * its summary entry, then the whole summary once empty, goes but keeps
   * its space (UI-R-011).
   */
  function clearMark(field) {
    if (field.getAttribute("aria-invalid") !== "true") {
      return;
    }
    field.removeAttribute("aria-invalid");
    var error = document.getElementById(field.id + "-error");
    if (error) {
      error.textContent = "";
    }
    var entry = view.querySelector('[data-error-for="' + field.id + '"]');
    if (entry) {
      entry.parentNode.classList.add("is-cleared");
      entry.setAttribute("tabindex", "-1");
    }
    var summary = view.querySelector(".error-summary");
    if (summary && !summary.querySelector("li:not(.is-cleared)")) {
      summary.classList.add("is-cleared");
    }
  }

  /** An edit: its mark clears, the conditional fields follow (a custom range
   *  opens More filters, where its ends are), Rows per page applies. */
  function onEdit(event) {
    var field = event.target;
    clearMark(field);
    if (field.hasAttribute("data-local-for")) {
      // Once edited, the field no longer stands for the time the page came
      // with, even if typed back to the same wall time: typed-time rules
      // apply from here (sendLocal).
      field.pkShown = null;
      sendLocal(field);
    }
    syncAvailability();
    if (field.hasAttribute("data-range") && field.value === "custom") {
      openBand(true);
    }
    if (field.id === "logs-size" && event.type === "change") {
      refocus = field.id;
      field.form.requestSubmit();
    }
  }

  /* ---- One viewer request at a time (UI-R-010, UI-R-013) ----------------- */

  /**
   * Holds the viewer while one of its requests is out, and returns what
   * lets it go. Apply, Clear, Previous, Next, Rows per page and Show the
   * first page each replace the whole viewer, and Newer records adds rows
   * to it: if two were out, the older answer could land last and undo the
   * newer one, address and all. So while one is out, nothing else in the
   * viewer starts, as Settings holds a section while its save is out:
   *
   * - sync.js's counted hold (ParishKitSync.hold) makes the fields
   *   read-only or inert and the buttons inert, all but ``acting``, which
   *   keeps its busy reason, spinner and working words (UI-R-023); those
   *   words, "Loading records…", are why the rest waits. The exports, in
   *   the page's heading, are held with it: an export sends the filters of
   *   the results, which the answer may replace;
   * - every other viewer form gets sync.js's "held" reason, so sync.js
   *   refuses it however it is submitted (Enter in a field, Rows per
   *   page's requestSubmit).
   *
   * Letting go undoes exactly this hold; a viewer swapped in meanwhile
   * starts fresh. Focus the hold took (an inert Rows per page) is sync.js's
   * to give back (its focus rule; Sync UI spec, "Focus taken away"),
   * never this script's.
   */
  function holdViewer(acting, form) {
    var forms = Array.prototype.filter.call(view.querySelectorAll("form"), function (other) {
      return other !== form;
    });
    forms.forEach(function (other) {
      sync.addReason(other, "held");
    });
    var held = [view, exports].map(function (part) {
      return sync.hold(part, acting, { buttons: true });
    });
    return function () {
      forms.forEach(function (other) {
        sync.removeReason(other, "held");
      });
      held.forEach(sync.release);
    };
  }

  /**
   * After sync.js's submit listener: when it sent a viewer form (the form
   * is now busy, and was not already), the viewer is held until the
   * form's busy reason goes, which sync.js removes once the answer is
   * shown, swapped or not. A press refused by sync.js changes nothing.
   */
  function onSent(event) {
    var form = event.target;
    if (!view.contains(form) || !BUSY.test(form.getAttribute("data-unavailable") || "") || form.pkSent) {
      return;
    }
    form.pkSent = true;
    var release = holdViewer(event.submitter || null, form);
    var observer = new MutationObserver(function () {
      if (!BUSY.test(form.getAttribute("data-unavailable") || "")) {
        observer.disconnect();
        form.pkSent = false;
        release();
      }
    });
    observer.observe(form, { attributes: true, attributeFilter: ["data-unavailable"] });
  }

  /* ---- Clicks: a row's fields, Newer records, the exports ---------------- */

  /** Routes a click to its control. A summary's link to a field in a closed
   *  More filters opens it first; the link then goes there itself. */
  function onClick(event) {
    var entry = event.target.closest && event.target.closest("[data-error-for]");
    if (entry) {
      reveal(document.getElementById(entry.getAttribute("data-error-for")));
      return;
    }
    var button = event.target.closest && event.target.closest("button");
    if (!button || button.getAttribute("aria-disabled") === "true") {
      return;
    }
    if (button.id === "logs-first") {
      // Its answer replaces the whole viewer, the button with it: focus
      // goes back to Newer records once the first page is in.
      refocus = "logs-newer";
    } else if (button.id === "lf-more-toggle") {
      openBand(!bandOpen);
    } else if (button.hasAttribute("data-logs-toggle")) {
      toggle(button);
    } else if (button.id === "logs-newer") {
      showNewer(button);
    } else if (button.hasAttribute("data-export-url")) {
      exportFile(button);
    }
  }

  /** Expands or collapses a row's fields in place. */
  function toggle(button) {
    var open = button.getAttribute("aria-expanded") !== "true";
    var label = button.getAttribute("aria-label").replace(/^(Show|Hide)/, open ? "Hide" : "Show");
    document.getElementById(button.getAttribute("aria-controls")).hidden = !open;
    button.setAttribute("aria-expanded", String(open));
    button.setAttribute("aria-label", label);
    button.setAttribute("title", label);
    var use = button.querySelector("use");
    use.setAttribute("href", use.getAttribute("href").replace(/#i-.*$/, open ? "#i-chevron-down" : "#i-chevron-right"));
  }

  /**
   * A button's working state while its read is out: sync.js's busy reason
   * (aria-disabled, its data-reason-busy words with the spinner on its
   * status line) plus aria-busy and the spinner on the button (UI-R-023).
   */
  function working(button, on) {
    if (on) {
      sync.addReason(button, "busy");
      button.setAttribute("aria-busy", "true");
      var spinner = document.createElement("span");
      spinner.className = "spinner";
      spinner.setAttribute("aria-hidden", "true");
      button.insertBefore(spinner, button.firstChild);
      return;
    }
    sync.removeReason(button, "busy");
    button.removeAttribute("aria-busy");
    var shown = button.querySelector(".spinner");
    if (shown) {
      shown.remove();
    }
  }

  /** "1 record", "3,214 records". */
  function countWords(count, noun) {
    return count.toLocaleString("en-US") + " " + noun + (count === 1 ? "" : "s");
  }

  /** The refusal's words in a JSON answer, or ``fallback``. */
  function refusal(text, fallback) {
    try {
      return JSON.parse(text).message || fallback;
    } catch (error) {
      return fallback;
    }
  }

  /**
   * Newer records: reads the rows after the newest one shown (the page's
   * own region, logbook.pages.newer) and adds them at the top, then
   * updates the counts. More than one answer holds: says so and offers
   * the first page, read again in place. The viewer is held while the
   * read is out (holdViewer), so no swap replaces the rows under it; an
   * answer that still finds them gone is dropped.
   */
  function showNewer(button) {
    var line = document.getElementById("logs-newer-status");
    var table = view.querySelector(".logs-table");
    working(button, true);
    var release = holdViewer(button, null);
    /** Ends the working state and the hold. */
    function finish() {
      working(button, false);
      release();
    }
    sync.read(button.getAttribute("data-newer-url") + "&after=" + button.getAttribute("data-newest"), "logs-newer")
      .then(function (response) {
        if (!response) {
          finish();
          sync.say(line, "Not shown: " + sync.endedWords(), "error");
          return;
        }
        return response.text().then(function (text) {
          finish();
          if (!table.isConnected) {
            return;
          }
          if (!response.ok || response.headers.get("X-ParishKit-Region") !== "logs-newer") {
            sync.say(line, refusal(text, "Sync couldn't read the newer records. Reload the page."), "error");
            return;
          }
          addRows(button, table, line, text);
        });
      })
      .catch(function () {
        finish();
        sync.say(line, "Sync stopped responding. Try again in a moment.", "error");
      });
  }

  /** Adds Newer records' answer (``text``) to the table and says what changed. */
  function addRows(button, table, line, text) {
    var holder = document.createElement("template");
    holder.innerHTML = text;
    var answer = holder.content.querySelector("table");
    var offered = document.getElementById("logs-first");
    if (offered) {
      offered.remove();
    }
    if (answer.hasAttribute("data-more")) {
      sync.say(line, "There are too many newer records to add here.", "warn");
      // Beside the live line, not in it: the line's words change while
      // the first page loads (sync.js's say empties it), and the button
      // must stay, focused, to retry after a refusal (UI-R-010).
      var first = document.createElement("button");
      first.type = "submit";
      first.className = "btn btn-sm";
      first.id = "logs-first";
      first.setAttribute("form", "lf-first-form");
      // Its line; sync.js describes it by the line while it is busy.
      first.setAttribute("data-inplace-status", "logs-newer-status");
      first.textContent = "Show the first page";
      line.insertAdjacentElement("afterend", first);
      return;
    }
    var rows = answer.tBodies[0];
    var added = rows.querySelectorAll("tr:not(.logs-detail)").length;
    button.setAttribute("data-newest", answer.getAttribute("data-last"));
    if (!added) {
      sync.say(line, "No newer records.", "ok");
      return;
    }
    var body = table.tBodies[0];
    var empty = body.querySelector("td.empty");
    if (empty) {
      empty.parentNode.remove();
    }
    var fragment = document.createDocumentFragment();
    while (rows.firstChild) {
      fragment.appendChild(rows.firstChild);
    }
    body.insertBefore(fragment, body.firstChild);
    sync.enhance(body);
    recount(added);
    sync.say(line, countWords(added, "newer record") + " added at the top.", "ok");
  }

  /** Updates the counts above the table and in the pager after ``added``
   *  new rows (on the first page, where Newer records works). */
  function recount(added) {
    var state = view.querySelector("[data-logs-state]");
    var count = Number(state.getAttribute("data-count")) + added;
    var end = Number(state.getAttribute("data-end")) + added;
    state.setAttribute("data-count", count);
    state.setAttribute("data-end", end);
    var rows = "1–" + end.toLocaleString("en-US");
    var counted = view.querySelector("[data-results-count]");
    counted.textContent = countWords(count, counted.getAttribute("data-noun"));
    view.querySelector("[data-results-showing]").textContent = "showing " + rows;
    view.querySelector("[data-count-line]").textContent = "Showing " + rows + " of " + countWords(count, "record");
  }

  /**
   * Exports the results' records, whatever the bar says meanwhile: the
   * filters are those the viewer now shown was made with (data-filters).
   * In place: the button works while a check (the export's check=1
   * preflight: the filters, the filename and the count, nothing audited) is
   * out, and the viewer and the other export wait (holdViewer). Then the
   * browser downloads the file itself (never fetched into memory here), and
   * the status line says it is ready; a refusal or no answer says why.
   */
  function exportFile(button) {
    var line = document.getElementById("logs-export-status");
    var url = button.getAttribute("data-export-url") + "?" +
      view.querySelector("[data-logs-state]").getAttribute("data-filters");
    exports.classList.add("is-used"); // on a phone its line opens (logs.css)
    working(button, true);
    var release = holdViewer(button, null);
    /** Ends the working state and the hold, and shows ``words``. */
    function done(words, kind) {
      working(button, false);
      release();
      sync.say(line, words, kind);
    }
    sync.read(url + "&check=1")
      .then(function (response) {
        if (!response) {
          done("Export failed: " + sync.endedWords("Sign in again, then try again."), "error");
          return;
        }
        return response.text().then(function (text) {
          var data = null;
          try {
            data = JSON.parse(text);
          } catch (error) {
            data = null;
          }
          if (!response.ok || !data || typeof data.filename !== "string") {
            done("Export failed: " + refusal(text, "Sync couldn't prepare the file. Try again."), "error");
            return;
          }
          download(url);
          done("Export ready: " + data.filename + ", " + countWords(data.records, "record") +
            ". Recorded in Audit." + (data.note ? " " + data.note : ""), "ok");
        });
      })
      .catch(function () {
        done(STOPPED, "error");
      });
  }

  /** Has the browser download ``url`` itself, as a link would. */
  function download(url) {
    var link = document.createElement("a");
    link.href = url;
    link.setAttribute("download", "");
    link.hidden = true;
    document.body.appendChild(link);
    link.click();
    link.remove();
  }

  document.addEventListener("DOMContentLoaded", init);
})();
