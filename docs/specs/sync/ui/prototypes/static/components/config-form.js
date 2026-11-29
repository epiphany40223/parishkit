/*
 * Generated configuration form prototype (#2436): one Google Groups rule.
 *
 * Shows the form's behaviour: Save stays unavailable (with its reason)
 * until something changes and applies at once; a source's Type shows only
 * its variant's fields; chips and sources are removed in place with focus
 * kept nearby; Preview runs on the unsaved edits and reports queued,
 * running and the result in a panel; History compares and reverts
 * revisions, and gains a row for every save or revert; Revert's dialog
 * stays open while its request is out and shows a refusal on its own
 * status line; one write (save or revert) runs at a time; the current tab
 * is kept in the URL; leaving with unsaved changes asks first. The server
 * calls are simulated with timers.
 */
(function () {
  "use strict";

  var form = document.querySelector("[data-cf-form]");
  if (!form) {
    return;
  }
  var ICON = "static/icons.svg#i-";
  var save = form.querySelector("[data-save]");
  var status = form.querySelector("[data-status]");
  var list = form.querySelector("[data-sources]");
  var snapshot = "";        // the rule as last saved (or as submitted)
  var previewState = "";    // "", "running", "done" or "stale"
  var previewSnapshot = ""; // the inputs the current preview ran on
  var previewDoneText = ""; // the finished preview's status line
  var shownErrors = [];     // [{target, line, li}] marked by the last refusal
  var revision = 12;
  var writing = "";         // "", "save" or "revert": the write in flight
  var revertingTo = 0;      // the revision a revert in flight restores

  function $all(sel, scope) {
    return Array.prototype.slice.call((scope || document).querySelectorAll(sel));
  }
  function icon(name) {
    return '<svg class="icon" aria-hidden="true"><use href="' + ICON + name + '"/></svg>';
  }
  /** The browser-local clock time, compact ("3:42 PM"). */
  function now() {
    return new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  }

  /** Writes a reserved status line: kind is "", "ok", "error" or "busy". */
  function say(line, kind, text) {
    line.className = line.className.replace(/\sis-(ok|error)/g, "") + (kind === "ok" || kind === "error" ? " is-" + kind : "");
    line.innerHTML = kind === "busy" ? '<span class="spinner" aria-hidden="true"></span>' :
      kind ? icon(kind === "ok" ? "ok" : "error") : "";
    line.appendChild(document.createTextNode(text));
  }

  /**
   * A control's value as the server rendered it (its default), not as the
   * browser may have restored it on a reload or back/forward.
   */
  function initialValue(el) {
    if (el.type === "checkbox" || el.type === "radio") {
      return el.defaultChecked;
    }
    if (el.tagName === "SELECT") {
      var options = $all("option", el);
      var chosen = options.filter(function (o) {
        return o.defaultSelected;
      })[0] || options[0];
      return chosen ? chosen.value : "";
    }
    return el.defaultValue;
  }

  /**
   * Whether a field is part of the rule: fields of a source's variant that
   * is not chosen, or its leader workgroups while Include leaders is off,
   * are not. With initial, the choice is read from the server-rendered
   * values, as the variants on screen follow the live ones.
   */
  function counts(el, initial) {
    var source = el.closest("[data-source]");
    var variant = el.closest("[data-variant]");
    var leaders = el.closest("[data-leaders]");
    if (!initial || !source) {
      return !el.closest("[data-variant][hidden], [data-leaders][hidden]");
    }
    if (variant && variant.getAttribute("data-variant") !== initialValue(source.querySelector("[data-source-type]"))) {
      return false;
    }
    return !leaders || initialValue(source.querySelector("[data-include-leaders]"));
  }

  /**
   * Everything the rule holds, so a change can be detected by comparison;
   * with initial, the fields' server-rendered values instead of the live
   * ones. Chips, picked workgroups and sources are page content, not
   * restored by the browser.
   */
  function serialize(initial) {
    var parts = $all("input, select", form).filter(function (el) {
      return counts(el, initial);
    }).map(function (el) {
      if (initial) {
        return initialValue(el);
      }
      return el.type === "checkbox" || el.type === "radio" ? el.checked : el.value;
    });
    $all("[data-chips], .cf-ref", form).forEach(function (el) {
      parts.push(el.textContent);
    });
    parts.push(list.children.length);
    return JSON.stringify(parts);
  }
  function isDirty() {
    return serialize() !== snapshot;
  }

  /**
   * Save is unavailable, with its reason, until the rule changes. A finished
   * preview is out of date whenever the form differs from the inputs it ran
   * on, and current again if the form returns to them.
   */
  function refresh() {
    var current = serialize();
    var dirty = current !== snapshot;
    if (previewState === "done" && current !== previewSnapshot) {
      markPreviewStale();
    } else if (previewState === "stale" && current === previewSnapshot) {
      markPreviewDone();
    }
    if (save.getAttribute("aria-busy") === "true") {
      return;
    }
    if (writing === "revert") {
      // One write at a time (UI-R-010): the status line is Save's reason.
      // The modal Revert dialog keeps the Rule tab out of reach meanwhile,
      // and a revert that goes through replaces any edits here.
      save.setAttribute("aria-disabled", "true");
      say(status, "", "Save is unavailable while the revert to revision " + revertingTo + " runs." +
        (dirty ? " If it goes through, its settings replace your edits here." : ""));
      return;
    }
    if (dirty) {
      save.removeAttribute("aria-disabled");
      if (!status.classList.contains("is-error")) {
        say(status, "", "You have unsaved changes.");
      }
    } else {
      save.setAttribute("aria-disabled", "true");
      if (!status.classList.contains("is-ok")) {
        say(status, "", "No changes to save.");
      }
    }
  }

  // ---- Sources: variants, chips, add and remove ------------------------

  /** Shows only the chosen Type's fields in one source. */
  function showVariant(source) {
    var type = source.querySelector("[data-source-type]").value;
    $all("[data-variant]", source).forEach(function (v) {
      v.hidden = v.getAttribute("data-variant") !== type;
    });
  }
  /** Shows the leader workgroups only while Include leaders is ticked. */
  function showLeaders(source) {
    var box = source.querySelector("[data-include-leaders]");
    var leaders = source.querySelector("[data-leaders]");
    if (box && leaders) {
      leaders.hidden = !box.checked;
    }
  }
  /** Renumbers the sources' titles and their buttons' names after a change. */
  function renumber() {
    $all("[data-source]", list).forEach(function (source, i) {
      var n = i + 1;
      source.querySelector("[data-source-title]").textContent = "Source " + n;
      var remove = source.querySelector("[data-remove-source]");
      remove.setAttribute("aria-label", "Remove source " + n);
      remove.title = "Remove source " + n;
    });
    form.querySelector("[data-sources-empty]").hidden = list.children.length > 0;
  }
  /** Keeps a chip list's count and empty line in step with its chips. */
  function recount(chips) {
    var field = chips.closest(".field");
    var n = chips.children.length;
    field.querySelector("[data-count]").textContent = n + " selected";
    field.querySelector("[data-chips-empty]").hidden = n > 0;
  }

  /**
   * Gives a source cloned from the template its own ids: the template's
   * "src-N-" prefix becomes "src-<n>-" in every id and every reference to
   * one, so labels and descriptions still point inside this source.
   */
  function numberIds(copy, n) {
    ["id", "for", "aria-labelledby", "aria-describedby"].forEach(function (attr) {
      $all("[" + attr + "]", copy).concat(copy.hasAttribute(attr) ? [copy] : []).forEach(function (el) {
        el.setAttribute(attr, el.getAttribute(attr).replace(/src-N-/g, "src-" + n + "-"));
      });
    });
  }

  /**
   * Stands in for the workgroup picker, prototyped separately: Pick on an
   * empty workgroup fills in a sample one. A pick is an edit, so it clears
   * the source's error mark (UI-R-015).
   */
  function pickWorkgroup(ref) {
    var family = Boolean(ref.closest('[data-variant="family"]'));
    var button = ref.querySelector("[data-picker-open]");
    ref.querySelector(".cf-ref-empty").remove();
    ref.insertAdjacentHTML("afterbegin", icon("groups") +
      '<span class="cf-ref-text"><span class="cf-ref-name"></span><span class="cf-ref-sub"></span></span>');
    ref.querySelector(".cf-ref-name").textContent = family ? "Parish Families" : "Altar Servers";
    ref.querySelector(".cf-ref-sub").textContent = family ? "Family workgroup · 312 families" : "Member workgroup · 14 members";
    button.firstChild.textContent = "Change";
    clearMarksFor(ref);
    refresh();
  }

  var added = 2;
  form.addEventListener("click", function (event) {
    var chipRemove = event.target.closest(".cf-chip-remove");
    var sourceRemove = event.target.closest("[data-remove-source]");
    var emptyRef = event.target.closest("[data-picker-open]") && event.target.closest(".cf-ref");
    if (emptyRef && emptyRef.querySelector(".cf-ref-empty")) {
      pickWorkgroup(emptyRef);
    } else if (chipRemove) {
      // Focus moves to the next chip's remove button, else the Edit button.
      var chip = chipRemove.closest(".cf-chip");
      var chips = chip.parentNode;
      var nextChip = chip.nextElementSibling || chip.previousElementSibling;
      chip.remove();
      recount(chips);
      clearMarksFor(chips);
      (nextChip ? nextChip.querySelector(".cf-chip-remove") : chips.closest(".field").querySelector("[data-picker-open]")).focus();
      refresh();
    } else if (sourceRemove) {
      var source = sourceRemove.closest("[data-source]");
      var name = source.querySelector("[data-source-title]").textContent;
      var after = source.nextElementSibling || source.previousElementSibling;
      source.remove();
      clearMarksFor(source);
      renumber();
      say(form.querySelector("[data-sources-status]"), "", "Removed " + name.toLowerCase() + ". Save to keep the change, or leave without saving to undo it.");
      (after ? after.querySelector("[data-source-type]") : form.querySelector("[data-add-source]")).focus();
      refresh();
    } else if (event.target.closest("[data-add-source]")) {
      added += 1;
      var copy = document.querySelector("[data-source-template]").content.firstElementChild.cloneNode(true);
      numberIds(copy, added);
      var select = copy.querySelector("[data-source-type]");
      list.appendChild(copy);
      renumber();
      say(form.querySelector("[data-sources-status]"), "", "Added source " + list.children.length + ".");
      select.focus();
      refresh();
    }
  });

  form.addEventListener("change", function (event) {
    var source = event.target.closest("[data-source]");
    if (source && event.target.matches("[data-source-type]")) {
      showVariant(source);
    }
    if (source && event.target.matches("[data-include-leaders]")) {
      showLeaders(source);
    }
    clearMarksFor(event.target);
    refresh();
  });
  form.addEventListener("input", function (event) {
    clearMarksFor(event.target);
    refresh();
  });

  // ---- Save: validate, then apply at once ------------------------------

  /** Plain-language checks; returns [{target, message, label}]. */
  function validate() {
    var errors = [];
    $all("[data-source]", list).forEach(function (source) {
      var title = source.querySelector("[data-source-title]").textContent;
      var type = source.querySelector("[data-source-type]").value;
      var variant = source.querySelector('[data-variant="' + type + '"]');
      var line = variant.querySelector(".field-error");
      if (type === "ministry" && !variant.querySelector("[data-chips]").children.length) {
        errors.push({ target: variant.querySelector("[data-picker-open]"), line: line,
          label: title, message: "Pick at least one ministry, or remove this source." });
      }
      // A workgroup source needs its one workgroup (member or family).
      if (type !== "ministry" && variant.querySelector(".cf-ref-empty")) {
        errors.push({ target: variant.querySelector(".cf-ref [data-picker-open]"), line: line,
          label: title, message: "Pick a workgroup, or remove this source." });
      }
    });
    var notify = form.querySelector("#cf-notify");
    var bad = notify.value.split(",").map(function (s) {
      return s.trim();
    }).filter(function (s) {
      return s && !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(s);
    });
    if (bad.length) {
      errors.push({ target: notify, line: form.querySelector("#cf-notify-error"), label: "Send change reports to",
        message: bad[0] + " isn't a full email address. Use one like office@stexample.org." });
    }
    return errors;
  }

  var summary = form.querySelector("[data-error-summary]");

  /**
   * Removes every field mark and error line. With keepSpace a visible
   * summary only turns invisible, so the form below it doesn't move up
   * under the pointer (UI-R-011); otherwise it is hidden outright.
   */
  function clearErrors(keepSpace) {
    if (keepSpace && !summary.hidden) {
      summary.classList.add("is-cleared");
    } else {
      summary.hidden = true;
    }
    $all("[aria-invalid]", form).forEach(function (el) {
      el.removeAttribute("aria-invalid");
    });
    $all(".cf-ref.is-invalid", form).forEach(function (el) {
      el.classList.remove("is-invalid");
    });
    $all(".field-error", form).forEach(function (el) {
      el.textContent = "";
    });
    shownErrors = [];
  }

  /** Adds an id to an element's aria-describedby, keeping the ids there. */
  function addDescribedBy(el, id) {
    var ids = (el.getAttribute("aria-describedby") || "").split(/\s+/).filter(Boolean);
    if (ids.indexOf(id) < 0) {
      ids.push(id);
      el.setAttribute("aria-describedby", ids.join(" "));
    }
  }

  /** Keeps the summary's title in step with its entries; gone once empty. */
  function updateSummary() {
    var n = shownErrors.length;
    if (n) {
      summary.querySelector("[data-error-title]").textContent = n === 1 ?
        "Fix this problem to save" : "Fix " + n + " problems to save";
      return;
    }
    summary.classList.add("is-cleared");
    // The refusal's status line no longer applies once nothing is marked.
    if (status.classList.contains("is-error")) {
      say(status, "", "");
    }
  }

  /**
   * UI-R-015: editing a field clears its own mark. el is the edited control
   * (or the chip list or removed source); every error inside its source, or
   * else its field, loses its aria-invalid, error line and summary entry.
   */
  function clearMarksFor(el) {
    if (!shownErrors.length) {
      return;
    }
    var scope = el.closest("[data-source]") || el.closest(".field") || el;
    shownErrors = shownErrors.filter(function (err) {
      if (!scope.contains(err.target)) {
        return true;
      }
      err.target.removeAttribute("aria-invalid");
      if (err.target.closest(".cf-ref")) {
        err.target.closest(".cf-ref").classList.remove("is-invalid");
      }
      if (err.line) {
        err.line.textContent = "";
      }
      // Hidden rather than removed, so the summary keeps its height and
      // the fields below don't move under the pointer (UI-R-011).
      err.li.classList.add("is-cleared");
      return false;
    });
    updateSummary();
  }

  /** Marks each refused field and lists it in the summary at the top. */
  function showErrors(errors) {
    var ul = summary.querySelector("[data-error-list]");
    ul.textContent = "";
    errors.forEach(function (err) {
      if (err.line) {
        err.line.innerHTML = icon("error");
        err.line.appendChild(document.createTextNode(err.message));
        if (!err.line.id) {
          err.line.id = "err-" + Math.random().toString(36).slice(2, 8);
        }
        addDescribedBy(err.target, err.line.id);
      }
      if (err.target.matches("input")) {
        err.target.setAttribute("aria-invalid", "true");
      }
      if (err.target.closest(".cf-ref")) {
        err.target.closest(".cf-ref").classList.add("is-invalid");
      }
      var a = document.createElement("a");
      a.href = "#";
      a.textContent = err.label + ": " + err.message;
      a.addEventListener("click", function (e) {
        e.preventDefault();
        err.target.focus();
      });
      var li = document.createElement("li");
      li.appendChild(a);
      ul.appendChild(li);
      shownErrors.push({ target: err.target, line: err.line, li: li });
    });
    updateSummary();
    summary.classList.remove("is-cleared");
    summary.hidden = false;
    summary.focus();
  }

  form.addEventListener("submit", function (event) {
    event.preventDefault();
    if (save.getAttribute("aria-disabled") === "true") {
      return;
    }
    clearErrors(true);
    var errors = validate();
    if (errors.length) {
      say(status, "error", "Not saved. Fix the problems listed at the top of the form.");
      showErrors(errors);
      return;
    }
    // The values sent are the ones saved: fields stay editable while the
    // request runs, and edits made meanwhile must stay unsaved.
    var submitted = serialize();
    setWriting("save", "Saving your edits on the Rule tab. Revert is available once the save finishes.");
    save.setAttribute("aria-busy", "true");
    save.setAttribute("aria-disabled", "true");
    save.insertAdjacentHTML("afterbegin", '<span class="spinner" aria-hidden="true"></span>');
    say(status, "", "Saving…");
    setTimeout(function () {
      save.removeAttribute("aria-busy");
      save.querySelector(".spinner").remove();
      setWriting("", "");
      recordRevision("Edited the rule");
      snapshot = submitted;
      refresh();
      say(status, "ok", "Saved at " + now() + " as revision " + revision + ". The next run uses it." +
        (isDirty() ? " Edits you made while it saved are not saved yet." : ""));
      // Leave focus alone if the person moved on to a field meanwhile.
      if (document.activeElement === document.body) {
        save.focus();
      }
    }, 900);
  });

  // ---- Preview: queued, running, then the result, in place -------------

  var previewButton = form.querySelector("[data-preview]");
  var panel = document.querySelector("[data-preview-panel]");
  var badge = panel.querySelector("[data-preview-badge]");
  var pStatus = panel.querySelector("[data-preview-status]");

  function setBadge(kind, iconName, word) {
    badge.innerHTML = '<span class="badge badge-' + kind + '">' +
      (iconName ? icon(iconName) : '<span class="spinner" aria-hidden="true"></span>') + word + "</span>";
  }
  /** The preview no longer matches the form: say so and how to update it. */
  function markPreviewStale() {
    setBadge("warning", "warning", "Out of date");
    pStatus.className = "status-line cf-preview-stale";
    pStatus.innerHTML = icon("warning");
    pStatus.appendChild(document.createTextNode("You changed the rule after this preview ran. Select Preview this change again to see the new result."));
    previewState = "stale";
  }
  /** The preview matches the form (again): show it as finished. */
  function markPreviewDone() {
    setBadge("success", "ok", "Finished");
    pStatus.className = "status-line";
    pStatus.textContent = previewDoneText;
    previewState = "done";
  }

  previewButton.addEventListener("click", function () {
    if (previewState === "running") {
      return;
    }
    previewState = "running";
    // The preview runs on the form as it is now, saved or not.
    previewSnapshot = serialize();
    var usedEdits = previewSnapshot !== snapshot;
    previewButton.setAttribute("aria-busy", "true");
    previewButton.setAttribute("aria-disabled", "true");
    var eye = previewButton.querySelector("svg");
    // SVG elements have no hidden property; the attribute is what CSS hides.
    eye.setAttribute("hidden", "");
    previewButton.insertAdjacentHTML("afterbegin", '<span class="spinner" aria-hidden="true"></span>');
    panel.hidden = false;
    panel.querySelector("[data-preview-wait]").hidden = false;
    panel.querySelector("[data-preview-result]").hidden = true;
    pStatus.className = "status-line";
    setBadge("neutral", "clock", "Queued");
    pStatus.textContent = "Waiting for a free run slot: 1 run is ahead of this preview.";
    setTimeout(function () {
      setBadge("info", "", "Running");
      pStatus.textContent = "Downloading ParishSoft data, then comparing with the group. This takes about 2 minutes.";
    }, 1500);
    setTimeout(function () {
      previewButton.removeAttribute("aria-busy");
      previewButton.removeAttribute("aria-disabled");
      previewButton.querySelector(".spinner").remove();
      eye.removeAttribute("hidden");
      previewDoneText = "Preview finished at " + now() + ".";
      markPreviewDone();
      panel.querySelector("[data-preview-wait]").hidden = true;
      panel.querySelector("[data-preview-result]").hidden = false;
      panel.querySelector("[data-preview-note]").textContent = usedEdits ?
        "Preview used your unsaved edits. Nothing in Google was changed." :
        "Preview used the saved rule. Nothing in Google was changed.";
      // Edits made while it ran mean the result is already out of date.
      refresh();
    }, 4000);
  });

  // ---- Tabs ------------------------------------------------------------

  var tabs = $all('[data-tabs] [role="tab"]');
  /**
   * Shows one tab's panel and keeps the current tab in the URL (#rule or
   * #history), so a reload shows the same view (UI-R-012). replaceState
   * leaves the back button alone and never scrolls.
   */
  function selectTab(tab) {
    tabs.forEach(function (t) {
      var on = t === tab;
      t.setAttribute("aria-selected", on ? "true" : "false");
      t.tabIndex = on ? 0 : -1;
      document.getElementById(t.getAttribute("aria-controls")).hidden = !on;
    });
    history.replaceState(null, "", "#" + tab.id.replace(/^tab-/, ""));
  }
  tabs.forEach(function (tab, i) {
    tab.addEventListener("click", function () {
      selectTab(tab);
    });
    // ARIA tabs: arrows move to the neighbour (wrapping), Home and End to the ends.
    tab.addEventListener("keydown", function (event) {
      var to = {
        ArrowRight: tabs[(i + 1) % tabs.length],
        ArrowLeft: tabs[(i - 1 + tabs.length) % tabs.length],
        Home: tabs[0],
        End: tabs[tabs.length - 1]
      }[event.key];
      if (to) {
        event.preventDefault();
        selectTab(to);
        to.focus();
      }
    });
  });
  /** Opens the tab the URL names (#rule or #history); other hashes are left alone. */
  function openLinkedTab() {
    var linked = document.getElementById("tab-" + location.hash.slice(1));
    if (linked && tabs.indexOf(linked) >= 0) {
      selectTab(linked);
    }
  }
  // A reload, or a link or typed URL ending in #history, opens that tab.
  openLinkedTab();
  window.addEventListener("hashchange", openLinkedTab);

  // ---- History: compare and revert -------------------------------------

  var fromSel = document.querySelector("[data-diff-from]");
  var toSel = document.querySelector("[data-diff-to]");
  var hStatus = document.querySelector("[data-history-status]");
  /** Fills the Compare selects with every revision. */
  function fillCompare() {
    [fromSel, toSel].forEach(function (sel) {
      sel.textContent = "";
      for (var r = revision; r >= 1; r -= 1) {
        var o = document.createElement("option");
        o.value = String(r);
        o.textContent = "Revision " + r + (r === revision ? " (current)" : "");
        sel.appendChild(o);
      }
    });
  }
  function compare(from, to) {
    fromSel.value = String(from);
    toSel.value = String(to);
    document.querySelector("[data-diff-title]").textContent = "Changes from revision " + from + " to revision " + to;
  }
  fillCompare();
  compare(11, 12);
  [fromSel, toSel].forEach(function (sel) {
    sel.addEventListener("change", function () {
      compare(fromSel.value, toSel.value);
    });
  });

  var revertDialog = document.querySelector("[data-revert-dialog]");
  var revertGo = revertDialog.querySelector("[data-revert-go]");
  var revertCancel = revertDialog.querySelector("[data-revert-cancel]");
  var revertStatus = revertDialog.querySelector("[data-revert-status]");
  var revertFrom = null;
  var revertTarget = 0;
  var revertRefused = false;

  /**
   * Starts or ends a write (a save or a revert). The page sends one write
   * at a time (UI-R-010): while one is in flight every Revert button is
   * unavailable, described by the History status line, which says why
   * (UI-R-013); Save waits for a revert through refresh(). kind is "",
   * "save" or "revert"; reason is the History status line's words.
   */
  function setWriting(kind, reason) {
    writing = kind;
    $all("[data-revert]").forEach(function (button) {
      if (kind) {
        button.setAttribute("aria-disabled", "true");
        button.setAttribute("aria-describedby", hStatus.id);
      } else {
        button.removeAttribute("aria-disabled");
        button.removeAttribute("aria-describedby");
      }
    });
    if (kind) {
      say(hStatus, kind === "revert" ? "busy" : "", reason);
    } else if (!hStatus.classList.contains("is-ok") && !hStatus.classList.contains("is-error")) {
      say(hStatus, "", "");
    }
  }

  document.querySelector("[data-revisions]").addEventListener("click", function (event) {
    var cmp = event.target.closest("[data-compare]");
    var rev = event.target.closest("[data-revert]");
    if (cmp) {
      var r = Number(cmp.getAttribute("data-compare"));
      compare(r - 1, r);
      document.querySelector("[data-diff-title]").focus();
    } else if (rev && rev.getAttribute("aria-disabled") !== "true") {
      revertFrom = rev;
      revertTarget = Number(rev.getAttribute("data-revert"));
      revertRefused = rev.hasAttribute("data-refuse");
      var dirty = isDirty();
      revertDialog.querySelector("[data-revert-title]").textContent = "Revert lectors@stexample.org to revision " + revertTarget + "?";
      revertDialog.querySelector("[data-revert-body]").textContent = "Sync saves revision " + revertTarget +
        "'s settings as a new revision " + (revision + 1) + ". The next run uses them." +
        (dirty ? " Your unsaved edits on the Rule tab are discarded." : "");
      revertGo.className = "btn " + (dirty ? "btn-danger" : "btn-primary");
      revertGo.textContent = goLabel(dirty);
      say(revertStatus, "", "");
      revertDialog.showModal();
      reserveSpinner(revertGo);
    }
  });

  /**
   * Sizes a shown button for its label plus the busy spinner, so going busy
   * doesn't widen it and wrap its row under the pointer (UI-R-011).
   */
  function reserveSpinner(button) {
    button.style.minWidth = "";
    button.insertAdjacentHTML("afterbegin", '<span class="spinner" aria-hidden="true"></span>');
    button.style.minWidth = button.getBoundingClientRect().width + "px";
    button.querySelector(".spinner").remove();
  }

  /** The Revert dialog's confirm words: a warning while edits would go. */
  function goLabel(dirty) {
    return dirty ? "Discard edits and revert" : "Revert to revision " + revertTarget;
  }
  /** True while the Revert dialog's request is out. */
  function revertWaiting() {
    return revertGo.getAttribute("aria-busy") === "true";
  }

  /**
   * Marks the Revert dialog as waiting for Sync (or ready again), like the
   * Runs page's Cancel dialog: the confirm button is busy, Cancel is
   * unavailable with the reason on the dialog's reserved status line, and
   * Escape is blocked (below).
   */
  function setRevertWaiting(waiting) {
    var label = revertGo.textContent;
    if (waiting) {
      revertGo.setAttribute("aria-busy", "true");
      revertGo.setAttribute("aria-disabled", "true");
      revertGo.innerHTML = '<span class="spinner" aria-hidden="true"></span>';
      revertGo.appendChild(document.createTextNode(label));
      revertCancel.setAttribute("aria-disabled", "true");
      revertCancel.setAttribute("aria-describedby", revertStatus.id);
      say(revertStatus, "", "Waiting for Sync. A sent revert can't be taken back.");
    } else {
      revertGo.removeAttribute("aria-busy");
      revertGo.removeAttribute("aria-disabled");
      revertGo.textContent = label;
      revertCancel.removeAttribute("aria-disabled");
      revertCancel.removeAttribute("aria-describedby");
    }
  }

  revertCancel.addEventListener("click", function () {
    if (revertCancel.getAttribute("aria-disabled") !== "true") {
      revertDialog.close();
    }
  });
  // Escape asks to close ("cancel"); while the request is out the dialog
  // stays open. The keydown is stopped too: Chrome ignores a cancelled
  // "cancel" on a second Escape with no click in between.
  revertDialog.addEventListener("cancel", function (event) {
    if (revertWaiting()) {
      event.preventDefault();
    }
  });
  revertDialog.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && revertWaiting()) {
      event.preventDefault();
    }
  });
  // However the dialog closes, focus returns to the Revert that opened it.
  revertDialog.addEventListener("close", function () {
    if (revertFrom) {
      revertFrom.focus();
    }
  });

  /**
   * Sends the revert. The dialog is modal, so nothing else on the page
   * (Save, the Rule tab's fields, other Reverts) can be used until Sync
   * answers; and no Revert opens it while a save runs (setWriting), so
   * only a second press of its own busy button is ignored here.
   */
  revertGo.addEventListener("click", function () {
    if (revertGo.getAttribute("aria-disabled") === "true") {
      return;
    }
    // The answer applies to the revision confirmed now.
    var target = revertTarget;
    var refused = revertRefused;
    revertingTo = target;
    setRevertWaiting(true);
    setWriting("revert", "Reverting to revision " + target + "… Revert is available again once it finishes.");
    refresh();
    setTimeout(function () {
      setWriting("", "");
      setRevertWaiting(false);
      if (refused) {
        // A refusal keeps the dialog open with the reason on its line.
        refresh();
        say(revertStatus, "error", "Not reverted: revision " + target + "'s report address office@stexample isn't a full email address. Pick a later revision, or edit the rule instead.");
        revertGo.focus();
        return;
      }
      recordRevision("Reverted to revision " + target);
      restoreRule();
      say(hStatus, "ok", "Reverted to revision " + target + ". Saved as revision " + revision + "; the next run uses it.");
      revertDialog.close();
    }, 900);
  });

  /**
   * Records a new current revision after a save or a revert: the History
   * row, the Compare selectors (showing the change it made) and the page
   * header all move to it.
   */
  function recordRevision(summaryText) {
    revision += 1;
    addCurrentRow(summaryText);
    fillCompare();
    compare(revision - 1, revision);
    document.querySelector("[data-rule-line]").textContent = "Rule for the Lectors group · Revision " + revision +
      ", saved today, " + now() + " by Pat Rivera";
  }

  /**
   * Puts the new current revision at the top of the list. The Current badge
   * and the unavailable Revert (with its visible reason, UI-R-013) move to
   * it, and the previous current revision becomes revertible.
   */
  function addCurrentRow(summaryText) {
    var rows = document.querySelector("[data-revisions]");
    var oldRevert = rows.querySelector("[data-current-revert]");
    oldRevert.removeAttribute("aria-disabled");
    oldRevert.removeAttribute("aria-describedby");
    oldRevert.removeAttribute("data-current-revert");
    oldRevert.setAttribute("data-revert", oldRevert.closest("tr").getAttribute("data-rev"));
    var row = document.createElement("tr");
    row.setAttribute("data-rev", String(revision));
    row.innerHTML = '<td class="num">' + revision + '</td><td class="nowrap"></td><td>Pat Rivera</td><td class="num">3</td><td></td><td class="actions-cell">' +
      '<button class="btn btn-icon" type="button" data-compare="' + revision + '">' + icon("diff") + "</button>" +
      '<button class="btn btn-icon" type="button" aria-disabled="true" aria-describedby="rev-current-reason" data-current-revert>' + icon("revert") + "</button></td>";
    var buttons = row.querySelectorAll("button");
    buttons[0].setAttribute("aria-label", "Compare revision " + revision + " with revision " + (revision - 1));
    buttons[1].setAttribute("aria-label", "Revert to revision " + revision);
    buttons[0].title = buttons[0].getAttribute("aria-label");
    buttons[1].title = buttons[1].getAttribute("aria-label");
    row.children[1].textContent = "Today, " + now();
    row.children[4].append(rows.querySelector("[data-current-badge]"), " " + summaryText);
    rows.prepend(row);
    var n = rows.children.length;
    document.querySelector("[data-rev-current-reason]").textContent = "Revision " + revision + " is the current one, so it can't be restored.";
    document.querySelector("[data-rev-page-reason]").textContent = "Showing 1–" + n + " of " + n + ": all revisions are on this page.";
  }

  /**
   * After a revert the Rule tab shows the restored settings, so unsaved
   * edits there are discarded as the dialog said. The prototype uses the
   * settings the page loaded with as the restored revision's.
   */
  function restoreRule() {
    clearErrors(false);
    list.innerHTML = loadedSources;
    form.reset();
    $all("[data-source]", list).forEach(function (source) {
      showVariant(source);
      showLeaders(source);
      $all("[data-chips]", source).forEach(recount);
    });
    renumber();
    say(form.querySelector("[data-sources-status]"), "", "");
    snapshot = serialize();
    say(status, "", "");
    refresh();
  }

  // ---- Leaving with unsaved changes ------------------------------------

  var leaveDialog = document.querySelector("[data-leave-dialog]");
  var leaveHref = null;
  var leaveFrom = null;
  // Set once the person chose Discard changes, so the browser's own prompt
  // does not ask a second time; the snapshot keeps the last save.
  var leaving = false;
  document.addEventListener("click", function (event) {
    var link = event.target.closest("a[href]");
    // In-page anchors, new tabs and the States section discard nothing.
    if (!link || !isDirty() || link.getAttribute("href").charAt(0) === "#" ||
        link.closest(".section") || event.ctrlKey || event.metaKey || event.shiftKey || link.target) {
      return;
    }
    event.preventDefault();
    leaveHref = link.href;
    leaveFrom = link;
    leaveDialog.showModal();
  });
  leaveDialog.querySelector("[data-leave-stay]").addEventListener("click", function () {
    leaveDialog.close();
  });
  leaveDialog.addEventListener("close", function () {
    if (leaveFrom) {
      leaveFrom.focus();
    }
  });
  leaveDialog.querySelector("[data-leave-go]").addEventListener("click", function () {
    leaving = true;
    leaveFrom = null;
    leaveDialog.close();
    window.location.href = leaveHref;
  });
  // Closing the tab or reloading can only use the browser's own prompt.
  window.addEventListener("beforeunload", function (event) {
    if (!leaving && isDirty()) {
      event.preventDefault();
      event.returnValue = "";
    }
  });

  /** Shows each source's chosen variant and leaders to match its fields. */
  function showAllVariants() {
    $all("[data-source]", list).forEach(function (source) {
      showVariant(source);
      showLeaders(source);
    });
  }
  showAllVariants();
  var loadedSources = list.innerHTML; // restored by a revert (restoreRule)
  // The saved rule is what the server rendered: the fields' defaults, not
  // their live values, which a reload or back/forward may have filled with
  // unsaved edits that must still count as changes (Save available, leave
  // guard on).
  snapshot = serialize(true);
  refresh();
  // UI-R-013/UI-R-014: re-check Save and the variants when the page comes
  // back from the back/forward cache, as its fields may differ from when
  // it left. The snapshot stays: it is still the last save, so edits
  // discarded on the way out still count as unsaved here. The leave guard
  // is back on, since the person is on the page again.
  window.addEventListener("pageshow", function (event) {
    if (event.persisted) {
      leaving = false;
      showAllVariants();
      refresh();
    }
  });
})();
