/*
 * Entity picker behaviour (#2436), prototype version.
 *
 * A reference field's picker opens inline under the field. Its filter
 * box narrows the live list as the operator types (case-insensitive
 * substring on the current name); ticks persist while the filter
 * changes; "Select all shown" and "Clear shown" act on the filtered list.
 * The field's count and chips are its value. While the panel is open,
 * ticking updates only the panel's live count, so nothing above the list
 * changes size under the pointer (UI-R-011); Done redraws the value from
 * the ticks, and Cancel puts back what the field held when the panel
 * opened. A chip's own Remove takes it out at once, open or closed. Entries the server marked missing (data-missing) are never
 * dropped by the script; only their own Remove button takes them out.
 *
 * Keyboard (multi-select): the list is one Tab stop (roving tabindex);
 * Down from the filter enters it, Up/Down/Home/End move, Space ticks,
 * Up from the first entry returns to the filter. Escape in the filter
 * clears it. Single selection uses a native radio group.
 *
 * In the product the list is fetched live on first open; here it is in
 * the page.
 */
(function () {
  "use strict";

  var ICON = "static/icons.svg#i-";

  function svgIcon(name) {
    var ns = "http://www.w3.org/2000/svg";
    var svg = document.createElementNS(ns, "svg");
    svg.setAttribute("class", "icon");
    svg.setAttribute("aria-hidden", "true");
    var use = document.createElementNS(ns, "use");
    use.setAttribute("href", ICON + name);
    svg.appendChild(use);
    return svg;
  }

  function setAvailable(el, available) {
    if (!el) {
      return;
    }
    if (available) {
      el.removeAttribute("aria-disabled");
    } else {
      el.setAttribute("aria-disabled", "true");
    }
  }

  /** Wires one picker: a [data-picker="multi"] or [data-picker="single"]. */
  function initPicker(root) {
    var multi = root.getAttribute("data-picker") === "multi";
    var noun = root.getAttribute("data-noun");
    var nouns = root.getAttribute("data-nouns");
    var toggle = root.querySelector("[data-picker-toggle]");
    var panel = root.querySelector("[data-picker-panel]");
    var filter = root.querySelector("[data-picker-filter]");
    if (!toggle || !panel) {
      return; // Not a complete picker; leave it alone rather than throw.
    }
    var live = root.querySelector("[data-picker-live]");
    var reason = root.querySelector("[data-picker-reason]");
    var chips = root.querySelector("[data-picker-chips]");
    var count = root.querySelector("[data-picker-count]");
    var error = root.querySelector("[data-picker-error]");
    var allBtn = root.querySelector("[data-picker-all]");
    var noneBtn = root.querySelector("[data-picker-none]");
    var empty = root.querySelector("[data-picker-empty]");
    var items = Array.prototype.slice.call(root.querySelectorAll("[data-picker-list] > li:not([data-picker-empty])"));
    var inputs = items.map(function (li) { return li.querySelector("input"); });
    // Lower-cased text each entry is filtered on: its current name (and,
    // for a group, its address).
    var keys = items.map(function (li) { return li.textContent.trim().toLowerCase(); });
    var snapshot = null;
    var active = 0;
    var announceTimer = 0;

    function shownInputs() {
      return inputs.filter(function (input, i) { return !items[i].hidden; });
    }

    function checkedCount() {
      return inputs.filter(function (input) { return input.checked; }).length;
    }

    function missingChips() {
      return chips ? chips.querySelectorAll("[data-missing]") : [];
    }

    /** Builds a chip for one ticked entry; its button unticks the entry. */
    function makeChip(input) {
      var li = document.createElement("li");
      li.className = "picker-chip";
      li.dataset.value = input.value;
      var name = input.parentNode.textContent.trim();
      var label = document.createElement("span");
      label.textContent = name;
      var remove = document.createElement("button");
      remove.type = "button";
      remove.className = "picker-chip-remove";
      remove.setAttribute("aria-label", "Remove " + name);
      remove.title = "Remove " + name;
      remove.appendChild(svgIcon("close"));
      li.appendChild(label);
      li.appendChild(remove);
      return li;
    }

    /**
     * Redraws the field's value from the ticks: chips (missing ones first)
     * and its count. Not called on a tick while the panel is open.
     */
    function renderValue() {
      if (!multi) {
        var picked = inputs.filter(function (input) { return input.checked; })[0];
        if (picked) {
          root.querySelector("[data-picker-single-main]").textContent = picked.value;
          root.querySelector("[data-picker-single-sub]").textContent = picked.dataset.name;
        }
        return;
      }
      chips.querySelectorAll("li:not([data-missing])").forEach(function (li) { li.remove(); });
      inputs.forEach(function (input) {
        if (input.checked) {
          chips.appendChild(makeChip(input));
        }
      });
      renderSummary();
    }

    /** Sets the field's count and missing-entry error from its chips. */
    function renderSummary() {
      var missing = missingChips().length;
      var total = chips.children.length;
      count.textContent = total ? total + " selected" : "None selected";
      if (missing) {
        count.textContent += ", " + missing + " no longer in ParishSoft";
      }
      error.textContent = "";
      if (missing) {
        error.appendChild(svgIcon("error"));
        error.appendChild(document.createTextNode(
          (missing === 1 ? "1 " + noun + " is" : missing + " " + nouns + " are") +
          " no longer in ParishSoft, so this rule stops at its next run. Remove " +
          (missing === 1 ? "it" : "them") + ", then add any replacement with " + toggle.textContent.trim() + "."));
      }
    }

    /** Updates the live count line, politely and not on every keystroke. */
    function announce() {
      clearTimeout(announceTimer);
      announceTimer = setTimeout(function () {
        var shown = shownInputs().length;
        var text = filter.value.trim()
          ? shown + " of " + inputs.length + " shown"
          : inputs.length + " " + nouns;
        if (multi) {
          text += " · " + (checkedCount() + missingChips().length) + " selected";
        }
        live.textContent = text;
      }, 400);
    }

    /** Sets which shown entry holds the list's single Tab stop. */
    function setActive(index) {
      if (!multi) {
        return;
      }
      var shown = shownInputs();
      active = Math.max(0, Math.min(index, shown.length - 1));
      inputs.forEach(function (input) { input.tabIndex = -1; });
      if (shown[active]) {
        shown[active].tabIndex = 0;
      }
    }

    /** Updates the unavailable reasons for Select all shown and Clear shown. */
    function updateTools() {
      if (!multi) {
        return;
      }
      var shown = shownInputs();
      var ticked = shown.filter(function (input) { return input.checked; }).length;
      setAvailable(allBtn, shown.length > 0 && ticked < shown.length);
      setAvailable(noneBtn, ticked > 0);
      if (!shown.length) {
        reason.textContent = "No " + nouns + " are shown.";
      } else if (ticked === shown.length) {
        reason.textContent = "Every shown " + noun + " is selected.";
      } else if (!ticked) {
        reason.textContent = "None of the shown " + nouns + " is selected.";
      } else {
        reason.textContent = "";
      }
    }

    /** Applies the filter box to the list. */
    function applyFilter() {
      var q = filter.value.trim().toLowerCase();
      items.forEach(function (li, i) {
        li.hidden = q !== "" && keys[i].indexOf(q) === -1;
      });
      var none = shownInputs().length === 0;
      empty.hidden = !none;
      if (none) {
        empty.querySelector("[data-picker-empty-text]").textContent =
          "No " + nouns + " match “" + filter.value.trim() + "”.";
      }
      setActive(0);
      updateTools();
      announce();
    }

    /** Reacts to a tick: the field's value waits for Done while open. */
    function changed() {
      if (!isOpen()) {
        renderValue();
      }
      updateTools();
      announce();
    }

    function isOpen() {
      return toggle.getAttribute("aria-expanded") === "true";
    }

    /** Keeps the ticks: redraws the field's value, then closes. */
    function done() {
      renderValue();
      close();
    }

    /** Opens the panel and remembers the value so Cancel can restore it. */
    function open() {
      snapshot = {
        checked: inputs.map(function (input) { return input.checked; }),
        missing: Array.prototype.map.call(missingChips(), function (li) { return li.cloneNode(true); })
      };
      panel.hidden = false;
      toggle.setAttribute("aria-expanded", "true");
      filter.focus();
    }

    /** Hides the panel and returns focus to the field's button. */
    function close() {
      panel.hidden = true;
      toggle.setAttribute("aria-expanded", "false");
      snapshot = null;
      toggle.focus();
    }

    /** Puts back the value the field held when the panel opened. */
    function cancel() {
      if (snapshot) {
        inputs.forEach(function (input, i) { input.checked = snapshot.checked[i]; });
        if (multi) {
          missingChips().forEach(function (li) { li.remove(); });
          // Reinserted in reverse so they keep their original order.
          snapshot.missing.slice().reverse().forEach(function (li) { chips.insertBefore(li, chips.firstChild); });
        }
        renderValue();
        updateTools();
        announce();
      }
      close();
    }

    // The panel may start open (server-rendered expanded); remember its value.
    if (isOpen()) {
      snapshot = {
        checked: inputs.map(function (input) { return input.checked; }),
        missing: Array.prototype.map.call(missingChips(), function (li) { return li.cloneNode(true); })
      };
    }

    // The field's button closes an open panel the way Done does.
    toggle.addEventListener("click", function () {
      if (isOpen()) {
        done();
      } else {
        open();
      }
    });
    root.querySelector("[data-picker-done]").addEventListener("click", done);
    root.querySelector("[data-picker-cancel]").addEventListener("click", cancel);

    // An unavailable filter (aria-disabled, e.g. the list didn't load)
    // stays focusable so its reason can be read, but ignores typing.
    function filterUnavailable() {
      return filter.getAttribute("aria-disabled") === "true";
    }
    filter.addEventListener("input", function () {
      if (!filterUnavailable()) {
        applyFilter();
      }
    });
    filter.addEventListener("keydown", function (event) {
      // Unavailable: no list moves or clearing; readonly blocks typing,
      // and the caret keys still let a screen reader read the value.
      if (filterUnavailable()) {
        return;
      }
      if (event.key === "ArrowDown") {
        var shown = shownInputs();
        var target = multi ? shown[active] : (shown.filter(function (i) { return i.checked; })[0] || shown[0]);
        if (target) {
          event.preventDefault();
          target.focus();
        }
      } else if (event.key === "Escape" && filter.value) {
        event.preventDefault();
        filter.value = "";
        applyFilter();
      }
    });

    root.querySelector("[data-picker-list]").addEventListener("change", changed);
    root.querySelector("[data-picker-list]").addEventListener("keydown", function (event) {
      if (!multi || event.target.tagName !== "INPUT") {
        return;
      }
      var shown = shownInputs();
      var index = shown.indexOf(event.target);
      var to = null;
      if (event.key === "ArrowDown") {
        to = index + 1;
      } else if (event.key === "ArrowUp") {
        if (index === 0) {
          event.preventDefault();
          filter.focus();
          return;
        }
        to = index - 1;
      } else if (event.key === "Home") {
        to = 0;
      } else if (event.key === "End") {
        to = shown.length - 1;
      }
      if (to !== null && shown[to]) {
        event.preventDefault();
        setActive(to);
        shown[to].focus();
      }
    });
    root.querySelector("[data-picker-list]").addEventListener("focusin", function (event) {
      if (multi && event.target.tagName === "INPUT") {
        setActive(shownInputs().indexOf(event.target));
      }
    });

    if (allBtn) {
      allBtn.addEventListener("click", function () {
        if (allBtn.getAttribute("aria-disabled") !== "true") {
          shownInputs().forEach(function (input) { input.checked = true; });
          changed();
        }
      });
      noneBtn.addEventListener("click", function () {
        if (noneBtn.getAttribute("aria-disabled") !== "true") {
          shownInputs().forEach(function (input) { input.checked = false; });
          changed();
        }
      });
    }

    var clearFilter = root.querySelector("[data-picker-clear-filter]");
    if (clearFilter) {
      clearFilter.addEventListener("click", function () {
        filter.value = "";
        applyFilter();
        filter.focus();
      });
    }

    // A chip's Remove unticks its entry (or drops a missing one) and takes
    // out only that chip, so ticks not yet kept with Done stay out of the
    // value; then focus moves to the next chip, the previous one, or the
    // field button.
    if (chips) {
      chips.addEventListener("click", function (event) {
        var button = event.target.closest(".picker-chip-remove");
        if (!button) {
          return;
        }
        var li = button.closest("li");
        var siblings = Array.prototype.slice.call(chips.children);
        var index = siblings.indexOf(li);
        if (!li.hasAttribute("data-missing")) {
          inputs.forEach(function (input) {
            if (input.value === li.dataset.value) {
              input.checked = false;
            }
          });
        }
        li.remove();
        renderSummary();
        updateTools();
        announce();
        var rest = chips.querySelectorAll(".picker-chip-remove");
        var next = rest[Math.min(index, rest.length - 1)];
        (next || toggle).focus();
      });
    }

    renderValue();
    applyFilter();
  }

  // Only picker roots: a page may also have buttons that open a picker
  // (data-picker-open), which are not pickers themselves.
  document.querySelectorAll('[data-picker="multi"], [data-picker="single"]').forEach(initPicker);
})();
