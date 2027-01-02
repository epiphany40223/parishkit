/*
 * The Schedule tab of a module's page (#2214; Sync UI spec, "Configuration
 * form"). Saving, Run now and the job's state go through sync.js and
 * module-requests.js, and config-form.js keeps Save's availability and asks
 * before unsaved edits are left. This script adds:
 *
 * - a field that is used chooses the phrase it stands in ("Every [30]
 *   minutes");
 * - what the choices mean and when the job would run next, asked of the
 *   server a moment after each edit, as only the server works out times;
 * - "Use the defaults", which fills in the module's own values and saves nothing;
 * - the parish's time zone beside the next run, where the browser's clock is
 *   another one, as the last run is told by that.
 *
 * Every listener is delegated, so swapped-in content works like the first. No
 * dependencies, no inline script (UI-S-001, UI-S-002).
 */
(function () {
  "use strict";

  var PAUSE_MS = 300; // after the last key, before the server is asked
  var WHEN = ["on", "kind", "minutes", "hours", "daily_at", "day", "weekly_at"];
  var sync = null;
  // By job: the address whose answer is wanted, "" once it is there.
  var wanted = {};
  var pauses = {};
  var settling = false; // while this script tells config-form.js of its own changes

  /** The Schedule form that ``el`` belongs to, or null. */
  function formOf(el) {
    return el && el.form && el.form.hasAttribute("data-sched") ? el.form : null;
  }

  /** Chooses the phrase that ``field`` stands in. */
  function choose(field) {
    var line = field.closest(".sched-choice");
    var radio = line && line.querySelector('input[type="radio"]');
    if (radio && radio !== field) {
      radio.checked = true;
    }
  }

  /** Tells config-form.js that ``fields`` changed: their marks clear, and Save
   * follows. */
  function settle(fields) {
    settling = true;
    Array.prototype.forEach.call(fields, function (field) {
      field.dispatchEvent(new Event("change", { bubbles: true }));
    });
    settling = false;
  }

  /** Clears the marks in the phrases that aren't chosen: they don't count. */
  function clearOthers(form) {
    settle(form.querySelectorAll('.sched-choice:not(:has(input[type="radio"]:checked)) [aria-invalid="true"]'));
  }

  /** The address that says what the form's choices mean. */
  function addressOf(form) {
    var query = new URLSearchParams();
    new FormData(form).forEach(function (value, name) {
      if (WHEN.indexOf(name) >= 0) {
        query.set(name, value);
      }
    });
    return form.getAttribute("action").split("?")[0] + "?" + query.toString();
  }

  /**
   * Asks what the form's choices mean. The read ends once it is answered, and
   * a newer one takes its place; while a request of the page is out it waits
   * (sync.js's passive reads).
   */
  function ask(job) {
    var form = document.getElementById("sched-form-" + job);
    if (!form) {
      return;
    }
    var address = addressOf(form);
    wanted[job] = address;
    sync.passive({
      region: "sched-means-" + job,
      address: function () {
        return wanted[job] === address ? address : null;
      },
      answered: function (html) {
        var region = document.getElementById("sched-means-" + job);
        if (region && wanted[job] === address) {
          var answer = document.createElement("template");
          answer.innerHTML = html;
          region.replaceChildren(answer.content);
        }
        wanted[job] = "";
        return true;
      },
      trouble: function () {} // Save works without it
    })();
  }

  /** An edit of a Schedule form: its phrase, and what it means now. */
  function onEdit(event) {
    var form = settling ? null : formOf(event.target);
    if (form) {
      choose(event.target);
      clearOthers(form);
      askSoon(form);
    }
  }

  /** Asks for ``form``'s meaning once no edit has come for a moment. */
  function askSoon(form) {
    var job = form.getAttribute("data-sched");
    window.clearTimeout(pauses[job]);
    wanted[job] = ""; // an answer on its way says what was chosen before
    pauses[job] = window.setTimeout(ask, PAUSE_MS, job);
  }

  /** Fills in the values that the module brings, to be saved like any edit. */
  function onClick(event) {
    var button = event.target.closest("[data-sched-own]");
    var form = formOf(button);
    if (!form) {
      return;
    }
    var fields = form.querySelectorAll("[data-own]");
    var filled = false;
    fields.forEach(function (field) {
      var own = field.getAttribute("data-own");
      if (field.type === "radio") {
        filled = filled || field.checked !== (field.value === own);
        field.checked = field.value === own;
      } else {
        filled = filled || field.value !== own;
        field.value = own;
      }
    });
    settle(fields);
    askSoon(form);
    sync.say(document.getElementById(form.getAttribute("data-inplace-status")),
      filled ? "Filled in. Save to use them." : "These are the defaults already.");
  }

  /** Names the parish's time zone only where its clock isn't the browser's. */
  function nameZones() {
    document.querySelectorAll("[data-sched-zone]").forEach(function (words) {
      var when = new Date(words.parentNode.querySelector("time").getAttribute("datetime"));
      var zone = { timeZone: words.getAttribute("data-sched-zone") };
      try {
        words.hidden = when.toLocaleString("en-US", zone) === when.toLocaleString("en-US");
      } catch (unknown) {
        words.hidden = false;
      }
    });
  }

  /** Wires the page, when sync.js and a Schedule tab are there. */
  function init() {
    sync = window.ParishKitSync;
    if (!sync || !document.querySelector("[data-sched]")) {
      return;
    }
    // Before config-form.js compares the form, so that it sees the choice.
    document.addEventListener("input", onEdit, true);
    document.addEventListener("change", onEdit, true);
    document.addEventListener("click", onClick);
    nameZones();
    new MutationObserver(nameZones).observe(document.body, { childList: true, subtree: true });
  }

  document.addEventListener("DOMContentLoaded", init);
})();
