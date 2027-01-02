/*
 * The generated module pages' behaviour (#2216; Sync UI spec,
 * "Configuration form"; prototype config-form.js). Saving, paging and
 * reverting go through sync.js's in-place helper (UI-R-010); this script
 * adds what the pages need beyond it:
 *
 * - the Settings, Schedule and History tabs (ARIA tabs; the address keeps
 *   the chosen one), and, after any region is swapped in, the address and
 *   title the new content names (its data-url and data-title);
 * - Save is unavailable with "No changes to save" until the form has
 *   changes (UI-R-013), and a field's mark clears when it is edited
 *   (UI-R-015); while a save is out everything its answer replaces (the
 *   whole page region) is held, and while the switch's is out, its own
 *   choices: each through its request's hold (module-requests.js owns
 *   every request's life and releases them; while any change is out it
 *   makes every other change unavailable with its reason); an outcome
 *   said on a status line the answer just put on the page is announced
 *   a moment later (sync.js's announce), as a line born with its words
 *   may not be;
 * - a union's Type shows only the chosen type's fields; the others are
 *   disabled, so they aren't sent (UI-R-014), and keep what was typed in
 *   them until a save, through a refused one too (``keepHidden``), while
 *   the line under Type names the fields a save drops; a list of unions
 *   gets and loses numbered items on the page (``addItem``,
 *   ``removeItem``), saved with the form;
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
 * - opening the Reset to defaults dialog of damaged config, whose
 *   outcome then goes on the form's status line (the dialog is gone once
 *   the config is repaired), and the Revert dialog, which names the
 *   revision and warns that unsaved edits are discarded, and whose
 *   outcome moves to the History status line after a revert. Both are
 *   sync.js's dialogs: they stay open while their request is out
 *   (Escape and Cancel wait; a browser that closes one anyway sees it
 *   reopen), show a refusal on their own line, and give focus back to
 *   the button that opened them;
 * - Preview, the form's second button, whose answer shows the form as it
 *   was sent and the panel (sync/jobs/preview.html). As the panel reads
 *   itself, the button is unavailable while a Preview of the module is under
 *   way, its line says how this page's ended, and the panel says whether the
 *   form was changed since (``followPreview``);
 * - leaving with unsaved changes: a dialog for links inside Sync, the
 *   browser's own prompt otherwise; the dialog is closed before leaving
 *   and on coming back from the back/forward cache, and Stay gives focus
 *   back to the link (sync.js, by its focus key);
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
  var SUFFIX = " · ParishKit Sync";
  var leaving = false; // True once the person chose to discard and leave.
  var previewing = ""; // The run whose Preview the panel showed under way.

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
          leave.close();
        }
      }
      // Of a page that it loads anew for Back, the browser may fill the
      // fields in after this script ran, without an event (#4510).
      restore();
    });
    window.addEventListener("pagehide", forgetPreview);
    window.addEventListener("beforeunload", function (event) {
      if (!leaving && dirty()) {
        event.preventDefault();
        event.returnValue = "";
      }
    });
  }

  /** Brings Save in line with the fields, which the browser may have restored. */
  function restore() {
    document.querySelectorAll("form[data-cf-form]").forEach(function (form) {
      form.querySelectorAll("[data-cf-type]").forEach(showVariant);
      gate(form);
    });
    followPreview();
  }

  /* ---- Changes and Save (UI-R-013) ------------------------------------- */

  /**
   * The form's named fields as one string: with ``initial``, the values the
   * server rendered, else the current ones. Hidden inputs (the token, the
   * revision) are left out, but for a reference's ID, and so are fields
   * that aren't sent: another type's (their fieldset is disabled), and what
   * a picker's panel holds (another form's; picker.js).
   */
  function serialize(form, initial) {
    var values = [];
    form.querySelectorAll("input[name], select[name], textarea[name]").forEach(function (el) {
      var reference = el.hasAttribute("data-cf-reference");
      if ((el.type === "hidden" && !reference) || el.form !== form || el.matches(":disabled")) {
        return;
      }
      if (reference) {
        values.push(initial ? el.getAttribute("data-initial") : el.value);
      } else if (el.type === "checkbox" || el.type === "radio") {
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
   * submitted, not what is saved, as does one whose Preview tries edits;
   * otherwise any edit since.
   */
  function changed(form) {
    return form.hasAttribute("data-refused") || edited(form);
  }

  /** Whether any field differs from what the server rendered, or a list has
      an item added or removed. */
  function edited(form) {
    return serialize(form, false) !== serialize(form, true) ||
      Array.prototype.some.call(form.querySelectorAll("[data-cf-items]"), function (list) {
        return !list.matches(":disabled") && keysOf(list).join(",") !== list.getAttribute("data-cf-keys");
      });
  }

  /** Whether any form on the page holds unsaved edits, or an open picker a
      choice that isn't in its field yet (picker.js). */
  function dirty() {
    return Array.prototype.some.call(document.querySelectorAll("form[data-cf-form]"), changed) ||
      !!(window.ParishKitPicker && window.ParishKitPicker.changed());
  }

  /**
   * Makes Save available exactly while the form has changes. An out-of-date
   * or locked form keeps its own reason, and a new record's Save is always
   * available (adding is the change).
   */
  function gate(form) {
    noteSince(form);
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
      if (field.hasAttribute("data-cf-type")) {
        clearEntries(function (entry) {
          return entry.getAttribute("data-error-inside") === field.id;
        });
        showVariant(field);
      }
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
    var reference = field.getAttribute("data-cf-reference");
    if (reference) {
      clearError(reference, reference + "-change"); // chosen in its panel
      return;
    }
    if (field.getAttribute("aria-invalid") !== "true") {
      return;
    }
    var radios = field.type === "radio" ? field.form.querySelectorAll('input[name="' + field.name + '"]') : [field];
    Array.prototype.forEach.call(radios, function (el) {
      el.removeAttribute("aria-invalid");
    });
    var base = field.type === "radio" ? field.id.replace(/-(on|off|unset|other)$/, "") : field.id;
    clearError(base, field.type === "radio" ? base + "-on" : field.id);
  }

  /** Empties a field's error line and clears its summary entry (``clearMark``). */
  function clearError(base, target) {
    var error = document.getElementById(base + "-error");
    if (error) {
      error.textContent = "";
    }
    clearEntries(function (entry) {
      return entry.getAttribute("data-error-for") === target;
    });
  }

  /**
   * Clears the error summary's entries that ``test`` picks: a link to a
   * field, or an item about a part of a union no field shows. Each goes
   * but keeps its space (UI-R-011), and so does a summary left with none.
   */
  function clearEntries(test) {
    document.querySelectorAll("[data-error-for], [data-error-inside]").forEach(function (entry) {
      if (!test(entry)) {
        return;
      }
      entry.closest("li").classList.add("is-cleared");
      if (entry.hasAttribute("href")) {
        entry.setAttribute("tabindex", "-1");
      }
      var summary = entry.closest(".error-summary");
      if (!summary.querySelector("li:not(.is-cleared)")) {
        summary.classList.add("is-cleared");
      }
    });
  }

  /**
   * Clears every mark inside ``part``, which goes or is hidden: each
   * field's (a read-only one's too, which has only its error line) and
   * the summary's entries for anything in it.
   */
  function clearMarks(part) {
    part.querySelectorAll('[aria-invalid="true"]').forEach(clearMark);
    part.querySelectorAll(".field-error").forEach(function (error) {
      error.textContent = "";
    });
    clearEntries(function (entry) {
      return part.contains(document.getElementById(entry.getAttribute("data-error-for") ||
        entry.getAttribute("data-error-inside")));
    });
  }

  /* ---- Unions: a Type and its fields (UI-R-014) --------------------------- */

  /** The variants' fieldsets of the union ``select`` is the Type of. */
  function variantsOf(select) {
    return Array.prototype.filter.call(select.closest("[data-cf-union]").children, function (el) {
      return el.hasAttribute("data-cf-variant");
    });
  }

  /**
   * Shows the chosen type's fields only. The others are disabled, so they
   * are neither sent nor part of what changed, and keep what was typed in
   * them: choosing their type again brings it back. Their marks go. The
   * line under the select names the fields a save then drops.
   */
  function showVariant(select) {
    var dropped = [];
    variantsOf(select).forEach(function (variant) {
      var chosen = variant.getAttribute("data-cf-variant") === select.value;
      variant.hidden = !chosen;
      variant.disabled = !chosen;
      if (!chosen) {
        clearMarks(variant);
        dropped = dropped.concat(heldIn(variant));
      }
    });
    var words = dropped.length ? "Saving drops " + dropped.join(", ") + "." : "";
    var line = document.getElementById(select.id + "-drops");
    if (sync.outcome(line).text !== words) {
      sync.say(line, words);
    }
  }

  /** The titles of a variant's fields that hold more than their default. */
  function heldIn(variant) {
    return JSON.parse(variant.getAttribute("data-cf-held")).filter(function held(field) {
      return field.name ? valueIn(variant, field.name) !== lines(field.value) ||
        (field.inside || []).some(held) : field.kept;
    }).map(function (field) {
      return field.title;
    });
  }

  /**
   * The value of the field named ``name`` inside ``variant``: the checked
   * radio's, a list of unions' item keys, else the input's text.
   */
  function valueIn(variant, name) {
    return lines(Array.prototype.filter.call(variant.querySelectorAll("[name]"), function (el) {
      return el.name === name && (el.type !== "radio" || el.checked) && (el.type !== "hidden" || el.value);
    }).map(function (el) {
      return el.value;
    }).join(","));
  }

  /** Text as a save reads it: no spaces or line breaks at its ends. */
  function lines(text) {
    return text.replace(/\r\n?/g, "\n").trim();
  }

  // A form that an answer drew again from what was sent.
  var SENT = "form[data-refused], form[data-tried]";

  /**
   * After a save was refused, or a Preview: the answer drew the form again from what was
   * sent, which leaves out the other types' fields. Theirs on the old form
   * take the place of the new ones, so what was typed there is still kept
   * until a save. A stored type that is none of the choices isn't drawn
   * again at all once another was sent: its fields and its choice go back
   * too, as the save still drops them. ``hidden`` are the old form's
   * (``watched``).
   */
  function keepHidden(hidden) {
    var kept = Array.prototype.filter.call(hidden, function (old) {
      var drawn = document.getElementById(old.id);
      if (!drawn) {
        return putBackUnknown(old);
      }
      if (drawn === old || !drawn.hidden || !drawn.closest(SENT)) {
        return false;
      }
      drawn.replaceWith(old);
      return true;
    });
    if (kept.length) {
      restore();
    }
  }

  /**
   * Puts an old form's hidden ``variant`` the new form doesn't have, and
   * its choice, back into its union. Returns whether that union is there.
   */
  function putBackUnknown(variant) {
    var before = variant.parentNode.querySelector("[data-cf-type]");
    var select = before && document.getElementById(before.id);
    if (!select || select === before || !select.closest(SENT)) {
      return false;
    }
    var choice = Array.prototype.filter.call(before.options, function (option) {
      return option.value === variant.getAttribute("data-cf-variant");
    })[0];
    if (choice) {
      select.add(new Option(choice.text, choice.value));
    }
    select.closest("[data-cf-union]").appendChild(variant);
    return true;
  }

  /* ---- Lists of unions: add and remove ------------------------------------ */

  /** A list's items, in order (not those of a list inside one). */
  function itemsOf(list) {
    return Array.prototype.slice.call(listIn(list).children);
  }

  /** The element that holds a list's items. */
  function listIn(list) {
    return list.querySelector("[data-cf-list]");
  }

  /** The keys of a list's items, as they are sent. */
  function keysOf(list) {
    return itemsOf(list).map(function (item) {
      return item.querySelector("[data-cf-key]").value;
    });
  }

  /**
   * Adds an item at the end, a copy of the list's blank one under a key of
   * its own ("n1"), and puts focus on its Type.
   */
  function addItem(button) {
    var list = button.closest("[data-cf-items]");
    var key = "n" + (1 + keysOf(list).reduce(function (most, each) {
      return /^n/.test(each) ? Math.max(most, Number(each.slice(1))) : most;
    }, 0));
    var path = list.getAttribute("data-cf-items");
    var id = path.replace(/\./g, "--");
    var blank = Array.prototype.filter.call(list.children, function (el) {
      return el.hasAttribute("data-cf-blank");
    })[0];
    var copy = document.importNode(blank.content, true);
    rename(copy, [[path + ".NEW", path + "." + key], [id + "--NEW", id + "--" + key]]);
    var item = copy.querySelector("[data-cf-item]");
    item.querySelector("[data-cf-key]").value = key;
    listIn(list).appendChild(item);
    renumber(list);
    tell(list, "Added " + nounOf(list) + " " + itemsOf(list).length + ".");
    item.querySelector("[data-cf-type]").focus();
  }

  /**
   * Gives a copied item its own names, ids and references to them: every
   * attribute that holds the blank item's place, in a nested list's own
   * blank item too.
   */
  function rename(root, pairs) {
    root.querySelectorAll("*").forEach(function (el) {
      Array.prototype.forEach.call(el.attributes, function (attribute) {
        pairs.forEach(function (pair) {
          if (attribute.value.indexOf(pair[0]) >= 0) {
            attribute.value = attribute.value.split(pair[0]).join(pair[1]);
          }
        });
      });
      if (el.content) {
        rename(el.content, pairs);
      }
    });
  }

  /**
   * Takes an item off the page; the save removes it. Focus goes to the
   * Type of the item that took its place, else the one before, else Add.
   */
  function removeItem(button) {
    var item = button.closest("[data-cf-item]");
    var list = item.closest("[data-cf-items]");
    var number = itemsOf(list).indexOf(item) + 1;
    var next = item.nextElementSibling || item.previousElementSibling;
    clearMarks(item);
    item.remove();
    renumber(list);
    tell(list, "Removed " + nounOf(list) + " " + number + ". Saving keeps the change.");
    (next ? next.querySelector("[data-cf-type]") : list.querySelector("[data-cf-add]")).focus();
  }

  /** What one of a list's items is called, in lower case ("source"). */
  function nounOf(list) {
    return list.getAttribute("data-cf-noun").toLowerCase();
  }

  /** Numbers items' titles (the error summary's too) and Remove buttons from 1. */
  function renumber(list) {
    var items = itemsOf(list);
    items.forEach(function (item, index) {
      var title = item.querySelector("[data-cf-title]");
      title.textContent = list.getAttribute("data-cf-noun") + " " + (index + 1);
      document.querySelectorAll('[data-error-item="' + title.id + '"]').forEach(function (named) {
        named.textContent = title.textContent;
      });
      var remove = item.querySelector("[data-cf-remove]");
      var words = "Remove " + nounOf(list) + " " + (index + 1);
      remove.setAttribute("aria-label", words);
      remove.title = words;
    });
    listIn(list).hidden = !items.length;
    Array.prototype.forEach.call(list.children, function (el) {
      if (el.hasAttribute("data-cf-none")) {
        el.hidden = items.length > 0;
      }
    });
  }

  /** After an item came or went: says so; the list's mark clears, Save follows. */
  function tell(list, words) {
    sync.say(document.getElementById(list.id + "-changed"), words);
    clearError(list.id, list.id + "-add");
    gate(list.form);
  }

  /* ---- Requests and swaps ----------------------------------------------- */

  // What a request's hold holds through the shared helper: buttons too,
  // and nothing inside a <dialog> (a dialog's form has its own request).
  var HOLD = { buttons: true, skipDialogs: true };

  /**
   * Every request of the page (the coordinator's watch): when it is sent,
   * the line its outcome goes on (the submitter's, else the form's) is
   * noted on the request; when its answer is shown, that outcome is
   * announced, or moved where the person sees it (``outcomeShown``).
   */
  var noted = {
    onStart: function (request) {
      var line = sync.statusLine(request.submitter || request.form);
      request.data.lineId = line ? line.id : "";
      request.data.oldLine = line;
    },
    onAnswer: function (request) {
      outcomeShown(request);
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
   * - a confirm dialog (Revert, Reset, a table's Delete): nothing here.
   *   sync.js keeps it open while its request is out (its Cancel waits
   *   with the working words, data-dialog-close) and the modal dialog
   *   keeps the rest of the page inert. A refusal leaves it open with the
   *   reason on its line.
   */
  var watched = {
    test: function (form) {
      return form.hasAttribute("data-cf-form") || form.hasAttribute("data-cf-switch");
    },
    onStart: function (request) {
      var form = request.form;
      if (form.hasAttribute("data-cf-form")) {
        request.data.hidden = form.querySelectorAll("[data-cf-variant][hidden]");
        [form].concat(regionAround(form)).forEach(function (each) {
          request.hold(each, request.submitter, HOLD);
        });
      } else {
        request.hold(form, null, HOLD); // the switch
      }
    },
    onAnswer: function (request) {
      keepHidden(request.data.hidden || []);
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
  }

  /**
   * After a region is swapped in: its times are localized, its address and
   * title go in the bar, and Save follows the new form. Focus is the
   * coordinator's (module-requests.js) alone.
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
      if (region.id === "cf-preview-region") {
        followPreview();
      }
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
    });
  }

  /**
   * History's address with the tab now selected: its answer may arrive
   * after the person chose Settings, which the address must keep
   * (UI-R-012); only History's own view (rows, page, compare) is taken.
   */
  function keepTab(url) {
    var next = new URL(url, window.location.href);
    var tab = document.querySelector("[data-tabs] [role=tab][aria-selected=true]");
    nameTab(next, tab);
    return next.pathname + next.search;
  }

  /** Puts a tab's name in ``url`` (tab-history is "history"); Settings,
      the first, has none. */
  function nameTab(url, tab) {
    var name = tab ? tab.id.replace(/^tab-/, "") : "history";
    if (name === "settings") {
      url.searchParams.delete("tab");
    } else {
      url.searchParams.set("tab", name);
    }
  }

  /* ---- Preview ------------------------------------------------------------- */

  /** What the panel's answer says of itself (its first element), or null. */
  function previewState() {
    return document.querySelector("#cf-preview-region [data-cf-preview-state]");
  }

  /**
   * After the panel was drawn, by its own read, a page of its list, Cancel or
   * with the form: it reads itself again from the page shown; the button
   * is unavailable while a Preview of the module is under way, or as long
   * as a credential is missing (a form that is out of date or locked keeps
   * its own reason), with a link to one that this page doesn't show; and
   * when the Preview that the panel showed has ended, the button's line says
   * how, unless it was cancelled here, which the panel's line says.
   */
  function followPreview() {
    var state = previewState();
    if (!state) {
      return;
    }
    document.getElementById("cf-preview-region").setAttribute("data-poll", state.getAttribute("data-address"));
    var button = document.getElementById("cf-preview");
    var form = button && button.form;
    var runs = document.getElementById("cf-preview-runs");
    if (button && !form.hasAttribute("data-stale") && !form.hasAttribute("data-locked")) {
      var words = state.getAttribute("data-busy") || button.getAttribute("data-lacking");
      button.setAttribute("data-reason-prerequisite", words);
      if (words) {
        sync.addReason(button, "prerequisite");
      } else {
        sync.removeReason(button, "prerequisite");
      }
      runs.hidden = !state.hasAttribute("data-elsewhere");
    }
    var run = state.getAttribute("data-run") || "";
    var said = state.getAttribute("data-said") || "";
    if (button && said && run === previewing && !state.hasAttribute("data-answered")) {
      sync.say(sync.statusLine(button), said, state.getAttribute("data-kind"));
    }
    previewing = said ? "" : run;
    document.querySelectorAll("form[data-cf-form]").forEach(noteSince);
  }

  /**
   * Shows in the panel that the form holds something else than what the
   * Preview tries: that it was changed since, if it was drawn with just that,
   * by the answer to Preview, or as saved when that is what it tries; or
   * else that it was never the same. The server says the same of a page as
   * it is opened (modules/views.py, ``shows_what_it_tries``).
   */
  function noteSince(form) {
    var note = document.querySelector("[data-cf-preview-since]");
    var state = note && previewState();
    if (!state) {
      return;
    }
    var base = form.querySelector('input[name="base"]');
    var tried = form.getAttribute("data-tried") === state.getAttribute("data-run") ||
      (!!base && base.value === state.getAttribute("data-saved") && !form.hasAttribute("data-refused"));
    note.hidden = !tried || !edited(form);
    document.querySelector("[data-cf-preview-other]").hidden = tried;
  }

  /**
   * On leaving the page: the browser may keep it as it is, and Back would
   * show the people in the panel to whoever is there then. The panel reads
   * itself again when the page comes back, which needs a session. Its box
   * stays as it is, so that the browser finds the place on the page again.
   */
  function forgetPreview() {
    var region = document.getElementById("cf-preview-region");
    var panel = region && region.querySelector(".cf-preview");
    if (panel) {
      panel.style.height = panel.getBoundingClientRect().height + "px";
      panel.replaceChildren();
      region.pkShown = null; // so that sync.js draws the same answer again
    }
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
        if (locked && !sync.hasReason(radio, "maintenance")) {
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
      // Its reason goes on the line it declares (data-reason-line: Save's,
      // the table's reasons), which sync.js then describes it by.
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
    nameTab(url, tab);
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

  /** Routes a click to a tab, Revert, an item's Add or Remove, a dialog's button or a link. */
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
      } else if (button.hasAttribute("data-leave-go")) {
        var leave = button.closest("dialog");
        leave.pkGo(leave);
      } else if (button.hasAttribute("data-cf-add")) {
        addItem(button);
      } else if (button.hasAttribute("data-cf-remove")) {
        removeItem(button);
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

  /* ---- Revert and Reset (Sync UI spec, History; damaged config) ------------ */

  // Their dialogs are sync.js's (opened by sync.openDialog; data-dialog-close:
  // Cancel and Escape wait while the request is out, a dialog closed
  // anyway opens again; closing resets it and gives focus back to the
  // button that opened it by sync.js's focus rule, returnFocus).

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
    sync.openDialog(dialog, button);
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
    sync.openDialog(dialog, button);
  }

  /**
   * Clears an earlier outcome from a confirm dialog's line (Revert's,
   * Reset's: its button's description). A reason the button has (an
   * update installing) stays drawn there (UI-R-013): sync.js draws the
   * line from both.
   */
  function clearDialogLine(go) {
    sync.say(sync.statusLine(go), "");
  }

  /**
   * After a request's answer is shown (``noted``): sync.js said its
   * outcome on the line noted, as data its renderer draws there. A line
   * the answer just put on the page is announced a moment later (a
   * screen reader may not announce the words a live region is born
   * with); a line the answer left in place announces itself. Two
   * outcomes move first, the words and their kind, never what the line
   * shows: a revert's, from its dialog's line to History's, and a
   * reset's, whose dialog went with the swap (the settings repaired), to
   * the form's line. Focus is the coordinator's (the forms'
   * data-focus-after).
   */
  function outcomeShown(request) {
    var id = request.data.lineId;
    var old = request.data.oldLine;
    var line = id ? document.getElementById(id) : null;
    var target = null;
    if (id === "cf-revert-status") {
      target = document.getElementById("cf-history-status");
    } else if (!line && old && !old.isConnected) {
      line = old;
      target = document.getElementById("cf-status");
    } else if (line && line !== old) {
      target = line;
    }
    if (!line || !target || !sync.outcome(line).text) {
      return;
    }
    if (target !== line) {
      sync.moveOutcome(line, target);
    }
    sync.announce(target);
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
    askDiscard(link, function (dialog) {
      leaving = true;
      // Closed first: a page kept in the back/forward cache must not come
      // back with it open.
      dialog.close();
      window.location.assign(url.href);
    });
  }

  /**
   * Opens the leave dialog for ``link``: ``go`` runs on Discard changes
   * (given the dialog). Stay (data-dialog-close) and Escape are sync.js's:
   * closing gives focus back to the link by its focus key (a row's link
   * keeps one through a redraw; reads pause while the dialog is open,
   * module-requests.js), else the browser gives it back to what had it.
   */
  function askDiscard(link, go) {
    var dialog = document.querySelector("[data-leave-dialog]");
    dialog.pkGo = go;
    sync.openDialog(dialog, link);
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
