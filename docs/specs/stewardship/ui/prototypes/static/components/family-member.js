/*
 * A Member page of the Family form (#2617), prototype version.
 *
 * - "All correct" or "Change details": the details open below the choice. The
 *   Ministry choices stay on the page either way, and edits already made are
 *   kept (Administrator, 2026-12-03, #2420).
 * - One reserved line under each field holds its error or its Updated mark.
 * - Household status and Cancel ask first, in a native dialog. The family
 *   script's dialog() returns focus to the control that opened it.
 */
(function () {
  "use strict";
  var SVG = "http://www.w3.org/2000/svg";
  var ICONS = "../../../sync/ui/prototypes/static/icons.svg#";
  var details = document.getElementById("details");
  var status = document.getElementById("choice-status");

  /** Returns a sprite icon. */
  function icon(name) {
    var svg = document.createElementNS(SVG, "svg");
    var use = document.createElementNS(SVG, "use");
    svg.setAttribute("class", "icon");
    svg.setAttribute("aria-hidden", "true");
    use.setAttribute("href", ICONS + name);
    svg.append(use);
    return svg;
  }
  /** Returns a span holding some nodes or text. */
  function span(className, parts) {
    var el = document.createElement("span");
    el.className = className;
    el.append.apply(el, parts);
    return el;
  }

  /** Shows or hides the details for a choice, and says what is next. */
  function choose(value) {
    details.hidden = value !== "edit";
    if (value === "ok") {
      status.replaceChildren(icon("i-ok"), "Marked correct. Choose Next to go on to Rose Bell.");
    } else {
      status.replaceChildren("Change what is different below, then choose Next.");
    }
  }
  document.querySelectorAll("input[name=confirm]").forEach(function (radio) {
    radio.addEventListener("change", function () { choose(radio.value); });
  });

  /** Writes a field's reserved line: its error, its Updated mark or nothing. */
  function setError(input, words) {
    var line = document.getElementById(input.id + "-err");
    if (words) {
      input.setAttribute("aria-invalid", "true");
      line.replaceChildren(icon("i-error"), span("", [words]));
    } else {
      input.removeAttribute("aria-invalid");
      line.replaceChildren();
      if (input.value !== input.getAttribute("data-orig")) {
        line.append(span("badge badge-info", [icon("i-edit"), "Updated"]));
      }
    }
  }
  /** Checks one field and shows its error; returns true when it is right. */
  function check(input) {
    var need = input.getAttribute("data-required");
    var bad = need && !input.value.trim() ? need : "";
    if (!bad && input.type === "email" && input.value && !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(input.value)) {
      bad = "Enter a full email address.";
    }
    setError(input, bad);
    return !bad;
  }
  document.querySelectorAll("[data-orig]").forEach(function (input) {
    input.addEventListener("input", function () { setError(input, ""); });
    if (input.hasAttribute("data-required") || input.type === "email") {
      input.addEventListener("blur", function () { check(input); });
    }
  });

  // Birth date unknown: the date stays in place, unavailable (UI-R-014).
  document.getElementById("birth-unknown").addEventListener("change", function (event) {
    var birth = document.getElementById("birth");
    birth.disabled = event.target.checked;
    birth.value = event.target.checked ? "" : birth.getAttribute("data-orig");
  });

  // One language control; "Another language" reveals its text box.
  document.getElementById("lang").addEventListener("change", function (event) {
    document.getElementById("lang-other-field").hidden = event.target.value !== "other";
  });

  // Household status asks first; Escape counts as Keep.
  var household = document.getElementById("household-dialog");
  var householdDialog = window.ParishKit.dialog(household);
  var kept = "here";
  var asked = null;
  document.querySelectorAll("input[name=household]").forEach(function (radio) {
    radio.addEventListener("change", function () {
      if (radio.value === "here") {
        kept = "here";
        return;
      }
      asked = radio;
      document.getElementById("hd-title").textContent = radio.value === "died" ? "Record that Francis has died?" : "Mark Francis as moved out?";
      household.querySelector("[data-answer=yes]").textContent = radio.value === "died" ? "Yes, record it" : "Yes, Francis moved out";
      householdDialog.open(radio);
    });
  });
  household.addEventListener("click", function (event) {
    var button = event.target.closest("[data-answer]");
    if (button) {
      if (button.getAttribute("data-answer") === "yes") {
        kept = asked.value;
      }
      householdDialog.close();
    }
  });
  household.addEventListener("close", function () {
    var back = document.querySelector('input[name=household][value="' + kept + '"]');
    back.checked = true;
    back.focus();
  });

  var cancel = document.getElementById("cancel-dialog");
  var cancelDialog = window.ParishKit.dialog(cancel);
  document.getElementById("cancel").addEventListener("click", function (event) {
    cancelDialog.open(event.currentTarget);
  });
  cancel.addEventListener("click", function (event) {
    if (event.target.closest("[data-answer]")) {
      cancelDialog.close();
    }
  });

  // Next checks the open fields; the first problem takes focus.
  document.getElementById("next").addEventListener("click", function () {
    var bad = null;
    if (!details.hidden) {
      details.querySelectorAll("[data-required], input[type=email]").forEach(function (input) {
        if (!check(input) && !bad) {
          bad = input;
        }
      });
    }
    if (bad) {
      bad.focus();
    }
  });
})();
