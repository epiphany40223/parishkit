/*
 * The generated module pages' behaviour (#2216; Sync UI spec,
 * "Configuration form"; prototype config-form.js). Saving, paging and
 * reverting go through sync.js's in-place helper (UI-R-010); this script
 * adds what the pages need beyond it:
 *
 * - the Settings and History tabs (ARIA tabs; the address keeps the chosen
 *   one), and, after any region is swapped in, the address and title the
 *   new content names (its data-url and data-title);
 * - Save is unavailable with "No changes to save" until the form has
 *   changes (UI-R-013), and a field's mark clears when it is edited
 *   (UI-R-015); while a save is out everything its answer replaces (the
 *   whole page region) is held, and while the switch's is out, its own
 *   choices: each through its request's hold (module-requests.js owns
 *   every request's life and releases them; while any change is out it
 *   makes every other change unavailable with its reason); an outcome
 *   said on a status line the answer just put on the page is written a
 *   moment later, so it is announced;
 * - a module's On/Off switch saves on change (UI-R-016) and goes back to
 *   what is saved when the change is refused (an update installing, or a
 *   configuration upgrade that still fails); while an update installs its
 *   choices say so beforehand (UI-R-013); its answer is only ever its own
 *   region, and when turning on saved an upgrade of the settings the page
 *   shows, every action on the page (data-cf-action: Save, Revert, Reset,
 *   Add, Duplicate) is unavailable with the switch's words until the page
 *   is reloaded, while typed edits stay where they are;
 * - History's Rows per page, which shows the first page again (the
 *   coordinator puts both back when that read fails);
 * - the Reset to defaults dialog of damaged config, which stays open
 *   while its request is out, like Revert's; its outcome then goes on the
 *   form's status line (the dialog is gone once the config is repaired);
 * - the Revert dialog: it names the revision, warns that unsaved edits are
 *   discarded, stays open while its request is out (Escape and Cancel do
 *   nothing then; a browser that closes it anyway sees it reopen) and
 *   shows a refusal on its own line; after a revert the
 *   outcome moves to the History status line;
 * - leaving with unsaved changes: a dialog for links inside Sync, the
 *   browser's own prompt otherwise; the dialog is closed before leaving
 *   and on coming back from the back/forward cache;
 * - times in the browser's time zone (UI-R-018).
 *
 * Every listener is delegated, so swapped-in content works like the first.
 * Its part of each request's life is its watch on the page's coordinator
 * (``watched``, ``noted``). It runs on DOMContentLoaded, after sync.js
 * and module-requests.js (all deferred). No dependencies, no inline
 * script (UI-S-001, UI-S-002).
 */
(function () {
  "use strict";

  var sync = null;
  var BUSY = /(^|\s)busy(\s|$)/;
  var SUFFIX = " · ParishKit Sync";
  // The dialogs that confirm a change and stay open while it is out:
  // Revert, Reset, and a collection table's Delete (collection-table.js).
  var CONFIRMS = "[data-revert-dialog], [data-reset-dialog], [data-ct-dialog]";
  var leaving = false; // True once the person chose to discard and leave.

  /** Wires the page, when it is a module page and sync.js is there. */
  function init() {
    sync = window.ParishKitSync;
    if (!sync || !document.querySelector(".cf-main")) {
      return;
    }
    localize(document);
    restore();
    document.addEventListener("input", onEdit);
    document.addEventListener("change", onEdit);
    document.addEventListener("click", onClick);
    document.addEventListener("keydown", onKey);
    if (window.ParishKitRequests) {
      window.ParishKitRequests.watch(noted);
      window.ParishKitRequests.watch(watched);
    }
    // Escape on a dialog fires "cancel", and closing it "close"; neither
    // bubbles.
    document.addEventListener("cancel", onCancel, true);
    document.addEventListener("close", onClose, true);
    // The switch follows the update barrier, whoever raises or lifts it
    // (the first render, a swap, revalidate() on a watch or pageshow).
    lockSwitches();
    new MutationObserver(lockSwitches).observe(document.body, {
      subtree: true,
      attributes: true,
      attributeFilter: ["data-unavailable", "data-maintenance"]
    });
    new MutationObserver(onSwap).observe(document.body, { childList: true, subtree: true });
    window.addEventListener("pageshow", function (event) {
      if (event.persisted) {
        // Back to a page kept in the back/forward cache: the person who
        // chose to leave is here again, so new edits must be guarded.
        leaving = false;
        var leave = document.querySelector("[data-leave-dialog]");
        if (leave && leave.open) {
          leave.pkWent = true; // its Stay handler is for the old visit
          leave.close();
        }
        restore();
      }
    });
    window.addEventListener("beforeunload", function (event) {
      if (!leaving && dirty()) {
        event.preventDefault();
        event.returnValue = "";
      }
    });
  }

  /** Brings Save in line with the fields, which the browser may have restored. */
  function restore() {
    document.querySelectorAll("form[data-cf-form]").forEach(gate);
  }

  /* ---- Changes and Save (UI-R-013) ------------------------------------- */

  /**
   * The form's named fields as one string: with ``initial``, the values the
   * server rendered, else the current ones. Hidden inputs (the token, the
   * revision) are left out.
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
   * Whether a form holds unsaved edits: a refused form shows what was
   * submitted, not what is saved; otherwise any field that differs from
   * what the server rendered.
   */
  function changed(form) {
    return form.hasAttribute("data-refused") || serialize(form, false) !== serialize(form, true);
  }

  /** Whether any form on the page holds unsaved edits. */
  function dirty() {
    return Array.prototype.some.call(document.querySelectorAll("form[data-cf-form]"), changed);
  }

  /**
   * Makes Save available exactly while the form has changes. An out-of-date
   * or locked form keeps its own reason, and a new record's Save is always
   * available (adding is the change).
   */
  function gate(form) {
    var save = form.querySelector("button[type=submit][data-reason-prerequisite]");
    if (!save || form.hasAttribute("data-stale") || form.hasAttribute("data-locked") || form.hasAttribute("data-new")) {
      return;
    }
    if (changed(form)) {
      sync.removeReason(save, "prerequisite");
    } else {
      sync.addReason(save, "prerequisite");
    }
  }

  /** An edit: a mark clears and Save follows; a switch saves at once. */
  function onEdit(event) {
    var field = event.target;
    var form = field.form;
    if (!form) {
      return;
    }
    if (form.hasAttribute("data-cf-switch")) {
      if (event.type === "change") {
        toggle(form, field);
      }
      return;
    }
    if (field.hasAttribute("data-history-rows")) {
      if (event.type === "change") {
        showRows(field);
      }
      return;
    }
    clearMark(field);
    if (form.hasAttribute("data-cf-form")) {
      gate(form);
    }
  }

  /* ---- Marks (UI-R-015) ------------------------------------------------- */

  /**
   * Editing a marked field (or a radio of a marked On/Off) clears its mark
   * and its error line, and its summary entry goes but keeps its space
   * (UI-R-011).
   */
  function clearMark(field) {
    if (field.getAttribute("aria-invalid") !== "true") {
      return;
    }
    var radios = field.type === "radio" ? field.form.querySelectorAll('input[name="' + field.name + '"]') : [field];
    Array.prototype.forEach.call(radios, function (el) {
      el.removeAttribute("aria-invalid");
    });
    var base = field.type === "radio" ? field.id.replace(/-(on|off|unset|other)$/, "") : field.id;
    var line = document.getElementById(base + "-error");
    if (line) {
      line.textContent = "";
    }
    var target = field.type === "radio" ? base + "-on" : field.id;
    var entry = document.querySelector('[data-error-for="' + target + '"]');
    if (entry) {
      entry.parentNode.classList.add("is-cleared");
      entry.setAttribute("tabindex", "-1");
      var summary = entry.closest(".error-summary");
      if (summary && !summary.querySelector("li:not(.is-cleared)")) {
        summary.classList.add("is-cleared");
      }
    }
  }

  /* ---- Requests and swaps ----------------------------------------------- */

  /** Whether the form's request is out (sync.js marks the form busy). */
  function sending(form) {
    return BUSY.test(form.getAttribute("data-unavailable") || "");
  }

  // What a request's hold holds through the shared helper: buttons too,
  // and nothing inside a <dialog> (a dialog's form has its own request).
  var HOLD = { buttons: true, skipDialogs: true };

  /**
   * Every request of the page, when it is sent (the coordinator's watch):
   * the line its outcome goes on is noted (``noteLine``).
   */
  var noted = {
    onStart: function (request) {
      noteLine(request.form, request.submitter);
    }
  };

  /**
   * The page's own changes (the coordinator's watch, module-requests.js,
   * which releases the holds when the request ends):
   *
   * - Save: its answer replaces the whole page region, so everything in
   *   it is held (UI-R-010: an edit made meanwhile would be lost without
   *   a word): text fields read-only, other controls inert with their
   *   labels, the submitter and dialogs left alone;
   * - the switch: its own choices are held; when it ends they show what
   *   is saved (a refusal leaves the old answer);
   * - a confirm dialog (Revert, Reset, a table's Delete): Cancel waits
   *   while its request is out; the modal dialog keeps the rest of the
   *   page inert. A refusal leaves it open with the reason on its line.
   */
  var watched = {
    test: function (form) {
      return form.hasAttribute("data-cf-form") || form.hasAttribute("data-cf-switch") || !!form.closest(CONFIRMS);
    },
    onStart: function (request) {
      var form = request.form;
      if (form.hasAttribute("data-cf-form")) {
        [form].concat(regionAround(form)).forEach(function (each) {
          request.hold(each, request.submitter, HOLD);
        });
      } else if (form.hasAttribute("data-cf-switch")) {
        request.hold(form, null, HOLD);
      } else {
        var cancel = form.closest("dialog").querySelector("[data-dialog-cancel]");
        cancel.setAttribute("aria-disabled", "true");
        request.data.cancel = cancel;
      }
    },
    onAnswer: function (request) {
      settled(request);
    },
    onFail: function (request) {
      settled(request);
    }
  };

  /** One of the page's changes ended (``watched``). */
  function settled(request) {
    var form = request.form;
    if (form.isConnected && form.hasAttribute("data-cf-switch")) {
      form.querySelectorAll("input[type=radio]").forEach(function (radio) {
        radio.checked = radio.defaultChecked;
      });
    }
    if (request.data.cancel) {
      request.data.cancel.removeAttribute("aria-disabled");
    }
  }

  /**
   * Notes, on the region the answer replaces, which status line sync.js
   * writes the outcome on (the submitter's, else the form's), so ``onSwap``
   * can say it again once the new line is on the page (``announce``).
   */
  function noteLine(form, submitter) {
    var region = regionAround(form)[0];
    var control = submitter || form;
    if (region) {
      region.pkLine = control.getAttribute("data-inplace-status") ||
        (control.getAttribute("aria-describedby") || "").split(" ")[0];
      region.pkOld = region.pkLine ? document.getElementById(region.pkLine) : null;
    }
  }

  /**
   * After a region is swapped in: its times are localized, its address and
   * title go in the bar, and a switch's choice is focused if focus was
   * lost and nothing gave it back (the coordinator gives back the control
   * focused when the request went). Save follows the new form.
   */
  function onSwap(records) {
    records.forEach(function (record) {
      var region = record.target;
      if (record.type !== "childList" || !region.id || !record.addedNodes.length) {
        return;
      }
      // Only a region the helper swaps (data-cf-region), never a status
      // line written inside one (switch-status-…), which is no swap and
      // must not move focus.
      if (!region.hasAttribute || !region.hasAttribute("data-cf-region")) {
        return;
      }
      localize(region);
      var state = region.querySelector("[data-url]");
      if (state) {
        var url = state.getAttribute("data-url");
        if (url && region.id === "history-region") {
          url = keepTab(url);
        }
        if (url && url !== window.location.pathname + window.location.search) {
          window.history.replaceState(null, "", url);
        }
        if (state.hasAttribute("data-title")) {
          document.title = state.getAttribute("data-title") + SUFFIX;
        }
      }
      if (region.id === "cf-region") {
        restore();
      }
      reloadLock(region);
      announce(region);
      if (region.id === "cf-region") {
        reverted(region);
      }
      if (!document.activeElement || document.activeElement === document.body) {
        var target = region.querySelector("input[type=radio]:checked");
        if (target) {
          target.focus({ preventScroll: true });
        }
      }
    });
  }

  /**
   * History's address with the tab now selected: its answer may arrive
   * after the person chose Settings, which the address must keep
   * (UI-R-012); only History's own view (rows, page, compare) is taken.
   */
  function keepTab(url) {
    var next = new URL(url, window.location.href);
    var tab = document.getElementById("tab-history");
    if (tab && tab.getAttribute("aria-selected") !== "true") {
      next.searchParams.delete("tab");
    } else {
      next.searchParams.set("tab", "history");
    }
    return next.pathname + next.search;
  }

  /* ---- The switch (UI-R-016) --------------------------------------------- */

  /**
   * A switch's choice saves at once. While the switch or the choice is
   * unavailable (its save is out, an update installing, another change
   * out, or this choice's own reason) nothing is sent and the choice goes
   * back. The reason is already on the switch's line (sync.js shows a
   * choice's reasons there; "Saving…" is its own save's), except a
   * choice's own, whose words are shown under the switch: those are said.
   */
  function toggle(form, radio) {
    var reasons = (form.getAttribute("data-unavailable") || "").trim() ||
      (radio && radio.getAttribute("data-unavailable")) || "";
    if (!reasons) {
      form.requestSubmit();
      return;
    }
    form.querySelectorAll("input[type=radio]").forEach(function (each) {
      each.checked = each.defaultChecked;
    });
    var own = radio && radio.getAttribute("data-cf-unavailable");
    if (own && reasons === "prerequisite") {
      // This choice is unavailable (UI-R-013: On for damaged config).
      var reason = document.getElementById(own);
      sync.say(document.getElementById(form.getAttribute("data-inplace-status")),
        reason ? reason.textContent.trim() : "This can't be chosen now.", "lock");
    }
  }

  /** The region a form's answer replaces, as a list for ``hold``. */
  function regionAround(form) {
    var region = document.getElementById(form.getAttribute("data-inplace-region") || "");
    return region ? [region] : [];
  }

  /**
   * Keeps each switch's choices in step with the update barrier (UI-R-013):
   * sync.js gives the switch's form the maintenance reason (lockWithin) and
   * takes it away from everything that has it (setMaintenance), but radios
   * are not among the controls it marks. So each choice gets the reason
   * too, and sync.js shows it on the switch's line (the choices'
   * data-inplace-status) and takes its words away when it lifts. Only a
   * change is written: this runs on every data-unavailable change.
   */
  function lockSwitches() {
    document.querySelectorAll("form[data-cf-switch]").forEach(function (form) {
      var locked = /(^|\s)maintenance(\s|$)/.test(form.getAttribute("data-unavailable") || "");
      form.querySelectorAll("input[type=radio]").forEach(function (radio) {
        if (locked && (!sync.hasReason(radio, "maintenance") || !radio.hasAttribute("data-shown-reason"))) {
          // New, or the update's words changed (setMaintenance forgets
          // what each control showed): sync.js shows them again.
          sync.addReason(radio, "maintenance");
        } else if (!locked && sync.hasReason(radio, "maintenance")) {
          sync.removeReason(radio, "maintenance");
        }
      });
    });
  }

  /**
   * After a swap: a switch answering that turning on saved an upgrade of
   * the settings (its data-cf-reload, switch.html) means the page shows
   * what is no longer stored. Its words are kept on the page (a later
   * answer of the switch no longer carries them), and every action on the
   * page (data-cf-action) is unavailable with them from then on (UI-R-013),
   * including those a later swap brings (a page of History). Fields are
   * left alone: typed edits stay, and leaving still asks first.
   */
  function reloadLock(region) {
    var main = document.querySelector(".cf-main");
    var answer = region.querySelector("[data-cf-reload]");
    if (!main) {
      return;
    }
    if (answer) {
      main.setAttribute("data-cf-reload-reason", answer.getAttribute("data-cf-reload"));
    }
    var words = main.getAttribute("data-cf-reload-reason");
    if (!words) {
      return;
    }
    (answer ? document : region).querySelectorAll("[data-cf-action]").forEach(function (el) {
      // Its reason goes on the line it names (Save's, the table's reasons),
      // else on one sync.js makes after it.
      var line = el.getAttribute("data-cf-action");
      var described = (el.getAttribute("aria-describedby") || "").split(" ").filter(Boolean);
      if (line && described[0] !== line) {
        el.setAttribute("aria-describedby", [line].concat(described.filter(function (id) {
          return id !== line;
        })).join(" "));
      }
      el.setAttribute("data-reason-reload", words);
      sync.addReason(el, "reload");
    });
  }

  /* ---- History ----------------------------------------------------------- */

  /**
   * A new Rows per page shows the first page of that size, through the
   * page's coordinator (module-requests.js): it goes when nothing holds
   * it, with the size chosen, and when it fails the select and the page
   * go back to what History shows, so Next or Previous never pairs the old
   * pager with the new size.
   */
  function showRows(select) {
    var form = select.form;
    var requests = window.ParishKitRequests;
    if (requests) {
      requests.choose(form, "page", "1");
      requests.read(form);
    } else {
      form.requestSubmit();
    }
  }

  /* ---- Tabs ---------------------------------------------------------------- */

  /** Shows one tab's panel; the address keeps the choice. */
  function select(tab, focus) {
    var list = tab.closest("[data-tabs]");
    list.querySelectorAll("[role=tab]").forEach(function (other) {
      var on = other === tab;
      other.setAttribute("aria-selected", on ? "true" : "false");
      other.tabIndex = on ? 0 : -1;
      var panel = document.getElementById(other.getAttribute("aria-controls"));
      if (panel) {
        panel.hidden = !on;
      }
    });
    if (focus) {
      tab.focus();
    }
    var url = new URL(window.location.href);
    if (tab.id === "tab-history") {
      url.searchParams.set("tab", "history");
    } else {
      url.searchParams.delete("tab");
    }
    window.history.replaceState(null, "", url.pathname + url.search);
  }

  /** Arrow keys, Home and End move between tabs (the ARIA tabs pattern). */
  function onKey(event) {
    var tab = event.target.closest && event.target.closest("[role=tab]");
    if (!tab) {
      return;
    }
    var tabs = Array.prototype.slice.call(tab.closest("[data-tabs]").querySelectorAll("[role=tab]"));
    var index = tabs.indexOf(tab);
    var next = {
      ArrowRight: tabs[(index + 1) % tabs.length],
      ArrowLeft: tabs[(index - 1 + tabs.length) % tabs.length],
      Home: tabs[0],
      End: tabs[tabs.length - 1]
    }[event.key];
    if (next) {
      event.preventDefault();
      select(next, true);
    }
  }

  /* ---- Clicks: tabs, Revert, dialogs, links ------------------------------ */

  /** Routes a click to a tab, Revert, a dialog's button or a link. */
  function onClick(event) {
    var target = event.target;
    if (!target.closest) {
      return;
    }
    var tab = target.closest("[role=tab]");
    if (tab) {
      select(tab, false);
      return;
    }
    var button = target.closest("button");
    if (button) {
      if (button.hasAttribute("data-revert")) {
        openRevert(button);
      } else if (button.hasAttribute("data-reset-open")) {
        openReset(button);
      } else if (button.hasAttribute("data-dialog-cancel")) {
        var dialog = button.closest("dialog");
        if (!busy(dialog)) {
          dialog.close();
        }
      } else if (button.hasAttribute("data-leave-stay")) {
        button.closest("dialog").close();
      } else if (button.hasAttribute("data-leave-go")) {
        var leave = button.closest("dialog");
        leave.pkWent = true;
        leave.pkGo(leave);
      }
      return;
    }
    var link = target.closest("a[href]");
    if (link && link.getAttribute("aria-disabled") === "true") {
      // An unavailable link action (Add, Duplicate) goes nowhere; its
      // reason is on its line (UI-R-013).
      event.preventDefault();
      return;
    }
    guard(event, link);
  }

  /* ---- Revert (Sync UI spec, History) ------------------------------------ */

  /** Whether the dialog's request is out. */
  function busy(dialog) {
    var form = dialog && dialog.querySelector("form");
    return !!form && sending(form);
  }

  /** Escape closes a dialog, except while its request is out. */
  function onCancel(event) {
    if (event.target.tagName === "DIALOG" && busy(event.target)) {
      event.preventDefault();
    }
  }

  /**
   * A Revert dialog closing: while its request is out it opens again (a
   * browser may close a modal on a second Escape whatever "cancel" said,
   * and the outcome must land where the person sees it); otherwise focus
   * goes back to the row's button that opened it.
   */
  function onClose(event) {
    var dialog = event.target;
    if (dialog.tagName !== "DIALOG" || !dialog.matches(CONFIRMS)) {
      return;
    }
    if (busy(dialog) && dialog.isConnected) {
      dialog.showModal();
      return;
    }
    var opener = document.getElementById(dialog.pkOpener);
    if (opener && dialog.isConnected) {
      opener.focus();
    }
  }

  /**
   * Opens the Revert dialog for a row's revision. With unsaved edits on
   * the form it says they are discarded, and its button says so too.
   */
  function openRevert(button) {
    if (button.getAttribute("aria-disabled") === "true") {
      return;
    }
    var dialog = document.querySelector("[data-revert-dialog]");
    var number = button.getAttribute("data-revert");
    var subject = dialog.getAttribute("data-subject");
    var next = dialog.querySelector("[data-revert-next]").getAttribute("data-revert-next");
    var discards = dirty();
    dialog.querySelector("[data-revert-number]").value = number;
    dialog.querySelector("[data-revert-title]").textContent = "Revert " + subject + " to revision " + number + "?";
    dialog.querySelector("[data-revert-body]").textContent = "Sync saves revision " + number +
      "'s settings as a new revision " + next + (discards ?
        ", and your unsaved edits on this page are discarded." :
        ". The next run uses them.");
    var go = dialog.querySelector("[data-revert-go]");
    go.textContent = discards ? "Discard edits and revert" : "Revert to revision " + number;
    go.classList.toggle("btn-danger", discards);
    go.classList.toggle("btn-primary", !discards);
    clearDialogLine(go);
    dialog.pkOpener = button.id; // onClose returns focus there
    dialog.showModal();
  }

  /**
   * Opens the Reset to defaults dialog (damaged config), its line clear.
   * It names what is replaced itself (reset.html).
   */
  function openReset(button) {
    if (button.getAttribute("aria-disabled") === "true") {
      return;
    }
    var dialog = document.querySelector("[data-reset-dialog]");
    clearDialogLine(dialog.querySelector("#reset-go"));
    dialog.pkOpener = button.id; // onClose returns focus there
    dialog.showModal();
  }

  /**
   * Clears an earlier outcome from a confirm dialog's line (Revert's,
   * Reset's: its button's description), unless the button is unavailable
   * (an update installing): then its reason is written back, never erased
   * (UI-R-013). Removing an absent reason recomputes the button, and with
   * the shown reason forgotten the top reason is said again.
   */
  function clearDialogLine(go) {
    if (go.hasAttribute("data-unavailable")) {
      go.removeAttribute("data-shown-reason");
      sync.removeReason(go, "refused");
    } else {
      sync.say(document.getElementById(go.getAttribute("aria-describedby")), "");
    }
  }

  /**
   * After a region is swapped in, says the outcome again (Save's, a
   * switch's, a page of History's): sync.js writes it on the new status
   * line in the same task as the swap, when the line is brand new, and a
   * screen reader may not announce a live region's first words. So the
   * words are taken off and written back a moment later, as ``reverted``
   * does. A revert's outcome is ``reverted``'s to move.
   */
  function announce(region) {
    var id = region.pkLine;
    var old = region.pkOld;
    region.pkLine = "";
    region.pkOld = null;
    if (!id || id === "cf-revert-status") {
      return; // nothing noted, or a revert's (``reverted`` moves it)
    }
    var line = document.getElementById(id);
    if (line && region.contains(line) && line.textContent.trim()) {
      later(line, line);
    } else if (!line && old && !old.isConnected && old.textContent.trim()) {
      // Its line went with the swap (Reset's dialog, gone once the
      // settings are repaired): the outcome goes on the form's line.
      var target = region.querySelector("#cf-status");
      if (target) {
        later(old, target);
        // Focus goes to the Settings tab, beside the outcome: now, and
        // again after the dialog's removal settles (WebKit moves focus
        // to the body once a removed modal dialog is gone).
        settle(region.querySelector("#tab-settings"));
      }
    }
  }

  /** Focuses ``el`` now, and again a moment later if focus was lost. */
  function settle(el) {
    if (!el) {
      return;
    }
    el.focus({ preventScroll: true });
    window.setTimeout(function () {
      if (el.isConnected && (!document.activeElement || document.activeElement === document.body)) {
        el.focus({ preventScroll: true });
      }
    }, 50);
  }

  /**
   * Takes the outcome off ``line`` and writes it on ``target`` a moment
   * later (50 ms), so the status region already exists when its words
   * change and assistive technology announces them. Words written there
   * meanwhile (an edit's, a new reason's) are newer, and stay. Another
   * ``target``'s own words (the form line's "No changes to save.") give
   * way to the outcome. Until then ``target`` is marked
   * data-outcome-pending: a read sent meanwhile (one called off and read
   * again) writes nothing there, so the outcome, newer than what it asked,
   * still lands (module-requests.js, ``teller``).
   */
  function later(line, target) {
    var kind = line.classList.contains("status-error") ? "error" :
      line.classList.contains("status-ok") ? "ok" :
      line.classList.contains("status-warn") ? "warn" : "";
    var text = line.textContent.trim();
    sync.say(line, "");
    if (target !== line) {
      sync.say(target, "");
    }
    target.setAttribute("data-outcome-pending", "");
    window.setTimeout(function () {
      target.removeAttribute("data-outcome-pending");
      if (target.isConnected && !target.textContent.trim()) {
        sync.say(target, text, kind);
      }
    }, 50);
  }

  /**
   * After cf-region is swapped in: if a revert's outcome is on the new
   * dialog's line (sync.js writes it there after the swap, before this
   * runs), it moves to the History status line, which a screen reader then
   * announces, and focus goes to the revision table.
   */
  function reverted(region) {
    var line = region.querySelector("#cf-revert-status");
    var target = region.querySelector("#cf-history-status");
    if (!line || !target || !line.textContent.trim()) {
      return;
    }
    later(line, target);
    var table = region.querySelector("#history-table");
    if (table) {
      table.focus({ preventScroll: true });
    }
  }

  /* ---- Leaving with unsaved changes -------------------------------------- */

  /**
   * A link inside Sync, followed with unsaved edits on the form, asks
   * first in the leave dialog. Links that open elsewhere (a new tab, a
   * modified click, another site, this page's own fragment) leave the
   * edits where they are, so they go unasked.
   */
  function guard(event, link) {
    if (!link || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey ||
        event.shiftKey || event.altKey || link.target === "_blank" || link.hasAttribute("download")) {
      return;
    }
    var url = new URL(link.href, window.location.href);
    var here = new URL(window.location.href);
    if (url.origin !== here.origin || (url.hash && url.pathname === here.pathname && url.search === here.search)) {
      return;
    }
    if (!dirty()) {
      return;
    }
    event.preventDefault();
    askDiscard(function (dialog) {
      leaving = true;
      // Closed first (pkWent is set, so Stay's handler does nothing): a
      // page kept in the back/forward cache must not come back with it
      // open.
      dialog.close();
      window.location.assign(url.href);
    }, function () {
      link.focus();
    });
  }

  /**
   * Opens the leave dialog: ``go`` runs on Discard changes (given the
   * dialog), and ``stay`` when it closes any other way (Stay, Escape).
   */
  function askDiscard(go, stay) {
    var dialog = document.querySelector("[data-leave-dialog]");
    dialog.pkGo = go;
    dialog.pkWent = false;
    dialog.addEventListener("close", function () {
      if (!dialog.pkWent) {
        stay();
      }
    }, { once: true });
    dialog.showModal();
  }

  /* ---- Times (UI-R-018) ----------------------------------------------------- */

  /** Shows each <time data-local> in the browser's time zone. */
  function localize(root) {
    var now = new Date();
    root.querySelectorAll("time[data-local]").forEach(function (el) {
      var when = new Date(el.getAttribute("datetime"));
      if (isNaN(when.getTime())) {
        return;
      }
      var options = { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" };
      if (when.getFullYear() !== now.getFullYear()) {
        options.year = "numeric";
      }
      el.textContent = when.toLocaleString([], options);
    });
  }

  document.addEventListener("DOMContentLoaded", init);
})();
