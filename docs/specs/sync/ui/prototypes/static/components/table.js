/*
 * Collection table behaviour (#2436), prototype version.
 *
 * The server renders every record of the collection (a module holds at
 * most a few hundred), so search, the Show filter, sorting and paging all
 * run in place over the rendered rows: no reload, no jump to the top.
 * Selection is limited to the rows on the current page; rows that leave
 * the page are unticked, so a bulk action never touches a row the
 * operator cannot see. Bulk actions and Delete apply at once (each is one
 * saved revision) and report on the reserved line under the bulk bar,
 * with Undo. In the prototype the server round trip is a short timer.
 *
 * One write lock covers every write: while a bulk action or a Delete is
 * in flight, the bulk actions and every row's Delete are unavailable, with
 * the reason on the bulk bar's reason line, so a later response can never
 * overwrite an earlier one's result and its Undo.
 */
(function () {
  "use strict";

  var root = document.querySelector("[data-rules]");
  if (!root) {
    return;
  }

  var ICON = 'static/icons.svg#i-';
  var BADGES = {
    on: ["badge-success", "ok", "On"],
    off: ["badge-neutral", "off", "Off"],
    broken: ["badge-danger", "link-broken", "Broken"]
  };
  // Sorting by Status puts the rows that need attention first.
  var STATUS_RANK = { broken: 0, on: 1, off: 2 };

  var body = root.querySelector("[data-rules-body]");
  var rows = Array.prototype.slice.call(body.querySelectorAll("tr[data-group]"));
  var emptyRow = root.querySelector("[data-rules-empty]");
  var search = root.querySelector("[data-rule-search]");
  var filters = root.querySelectorAll("[data-rule-filter]");
  var selectPage = root.querySelector("[data-select-page]");
  var selectAll = root.querySelector("[data-select-all]");
  var countEl = root.querySelector("[data-bulk-count]");
  var reasonEl = root.querySelector("[data-bulk-reason]");
  var statusEl = root.querySelector("[data-bulk-status]");
  var bulk = {};
  root.querySelectorAll("[data-bulk]").forEach(function (b) {
    bulk[b.getAttribute("data-bulk")] = b;
  });
  var pageSize = root.querySelector("[data-page-size]");
  var prev = root.querySelector('[data-page="prev"]');
  var next = root.querySelector('[data-page="next"]');
  var showing = root.querySelector("[data-showing]");
  var region = root.querySelector(".table-wrap");
  var dialog = document.getElementById("delete-dialog");
  var notice = document.querySelector("[data-broken-notice]");
  var showBroken = document.querySelector("[data-show-broken]");

  var state = { query: "", filter: "all", key: "group", dir: 1, size: 25, page: 0 };
  var shown = [];
  // The write lock: true while any write (bulk action or Delete) is out.
  var busy = false;
  var WAIT = "Wait for the current change to finish.";
  var EMPTY = "Add a rule to use these actions.";

  function isOn(el) {
    return el.getAttribute("aria-disabled") !== "true";
  }

  function setAvailable(el, available) {
    if (available) {
      el.removeAttribute("aria-disabled");
    } else {
      el.setAttribute("aria-disabled", "true");
    }
  }

  function statusOf(row) {
    if (row.dataset.enabled !== "true") {
      return "off";
    }
    return row.dataset.broken === "true" ? "broken" : "on";
  }

  /** Returns true when a row passes the search box and the Show filter. */
  function matches(row) {
    if (state.query && row.dataset.search.indexOf(state.query) === -1) {
      return false;
    }
    if (state.filter === "broken") {
      return row.dataset.broken === "true";
    }
    if (state.filter === "off") {
      return row.dataset.enabled !== "true";
    }
    return true;
  }

  /** Compares two rows by the current sort column, then by group. */
  function compare(a, b) {
    var x;
    var y;
    switch (state.key) {
      case "members":
        x = Number(a.dataset.members);
        y = Number(b.dataset.members);
        break;
      case "status":
        x = STATUS_RANK[statusOf(a)];
        y = STATUS_RANK[statusOf(b)];
        break;
      case "sources":
        x = a.dataset.sources;
        y = b.dataset.sources;
        break;
      case "changed":
        x = a.dataset.changed;
        y = b.dataset.changed;
        break;
      default:
        x = a.dataset.group;
        y = b.dataset.group;
    }
    if (x !== y) {
      return (x < y ? -1 : 1) * state.dir;
    }
    return a.dataset.group < b.dataset.group ? -1 : 1;
  }

  function checkbox(row) {
    return row.querySelector(".rules-check");
  }

  function selected() {
    return shown.filter(function (row) {
      return checkbox(row).checked;
    });
  }

  /**
   * Fills the empty row with why the table is empty and the next step,
   * worded as in states.html. Filtered-empty names everything that
   * hides rows (the search, the Show filter or both) and the total; when
   * both are on, its one action clears both, so a single click gets back
   * to every rule.
   */
  function describeEmpty() {
    var title = emptyRow.querySelector("[data-empty-title]");
    var text = emptyRow.querySelector("[data-empty-text]");
    var action = emptyRow.querySelector("[data-empty-action]");
    var total = plural(rows.length) + " in all. ";
    var which = { broken: "No broken rules", off: "No rules that are off" }[state.filter];
    action.hidden = false;
    if (rows.length === 0) {
      title.textContent = "No Google Group rules yet";
      text.textContent = "Each rule keeps one Google Group in step with ParishSoft ministries. " +
        "Select Add rule to create one.";
      action.hidden = true;
    } else if (state.query && which) {
      title.textContent = which + " match “" + search.value.trim() + "”";
      text.textContent = total + "Select Show all rules to clear the search and show every rule.";
      action.textContent = "Show all rules";
      action.dataset.mode = "all";
    } else if (state.query) {
      title.textContent = "No rules match “" + search.value.trim() + "”";
      text.textContent = total + "Search looks at group addresses, group names and ministry names.";
      action.textContent = "Clear search";
      action.dataset.mode = "search";
    } else {
      title.textContent = which;
      text.textContent = state.filter === "broken"
        ? "Every rule's ministries and groups are still in ParishSoft and Google."
        : "Every rule runs on the module's schedule.";
      action.textContent = "Show all rules";
      action.dataset.mode = "filter";
    }
  }

  /** Redraws the table in place: filter, sort, page, empty row, pager. */
  function render() {
    var matched = rows.filter(matches).sort(compare);
    var size = state.size || matched.length || 1;
    var pages = Math.max(1, Math.ceil(matched.length / size));
    state.page = Math.min(state.page, pages - 1);
    var start = state.page * size;
    shown = matched.slice(start, start + size);
    var onPage = new Set(shown);

    matched.forEach(function (row) {
      body.appendChild(row);
    });
    rows.forEach(function (row) {
      row.hidden = !onPage.has(row);
      if (row.hidden) {
        checkbox(row).checked = false;
      }
    });
    body.appendChild(emptyRow);
    emptyRow.hidden = matched.length > 0;
    if (!matched.length) {
      describeEmpty();
    }

    var filtered = state.query || state.filter !== "all";
    showing.textContent = matched.length
      ? "Showing " + (start + 1) + "–" + (start + shown.length) + " of " + matched.length +
        (filtered ? " (" + rows.length + " in all)" : "")
      : "No rules shown";
    setAvailable(prev, state.page > 0);
    setAvailable(next, state.page < pages - 1);
    updateSelection();
  }

  /** Syncs the header box, the count and the bulk buttons with the ticks. */
  function updateSelection() {
    var sel = selected();
    var anyOff = sel.some(function (r) { return r.dataset.enabled !== "true"; });
    var anyOn = sel.some(function (r) { return r.dataset.enabled === "true"; });
    // With every shown rule ticked the count says so, and is Select all's
    // reason for being unavailable (UI-R-013).
    var allTicked = shown.length > 0 && sel.length === shown.length;
    countEl.textContent = allTicked
      ? sel.length + " selected, all shown"
      : sel.length + " selected";
    selectPage.checked = sel.length > 0 && sel.length === shown.length;
    selectPage.indeterminate = sel.length > 0 && sel.length < shown.length;
    setAvailable(selectAll, shown.length > 0 && sel.length < shown.length);
    // Select all names why it is unavailable: with nothing shown, the
    // reason line says why (no rules, or none match); with every shown rule
    // ticked, the count says so (UI-R-013).
    if (!shown.length) {
      selectAll.setAttribute("aria-describedby", reasonEl.id);
    } else if (allTicked) {
      selectAll.setAttribute("aria-describedby", countEl.id);
    } else {
      selectAll.removeAttribute("aria-describedby");
    }
    lockRowDeletes();
    if (busy) {
      Object.keys(bulk).forEach(function (k) { setAvailable(bulk[k], false); });
      reasonEl.textContent = WAIT;
      return;
    }
    setAvailable(bulk.on, anyOff);
    setAvailable(bulk.off, anyOn);
    setAvailable(bulk.delete, sel.length > 0);
    var reason = "";
    if (!sel.length) {
      reason = !rows.length ? EMPTY
        : shown.length ? "Select rules to turn them on or off, or to delete them."
        : "No rules match, so there is nothing to select.";
    } else if (!anyOff) {
      reason = sel.length === 1 ? "The selected rule is already on." : "The selected rules are already on.";
    } else if (!anyOn) {
      reason = sel.length === 1 ? "The selected rule is already off." : "The selected rules are already off.";
    }
    reasonEl.textContent = reason;
  }

  /**
   * Makes every row's Delete unavailable while a write is out, described
   * by the bulk bar's reason line, and available again afterwards.
   */
  function lockRowDeletes() {
    body.querySelectorAll("[data-delete-row]").forEach(function (button) {
      setAvailable(button, !busy);
      if (busy) {
        button.setAttribute("aria-describedby", reasonEl.id);
      } else {
        button.removeAttribute("aria-describedby");
      }
    });
  }

  /**
   * Rewrites the broken-rules notice for the current count. At zero it
   * becomes a quiet success line without its button; Undo can bring the
   * warning back. It sits above the table, never under the pointer.
   */
  function syncNotice(broken) {
    if (!notice || !showBroken) {
      return;
    }
    // The notice sits above the table: keep its height while the page is
    // open, so the shorter success line never pulls the rows up under the
    // pointer (UI-R-011). CSSOM writes are allowed under the strict CSP.
    if (!notice.style.minHeight) {
      notice.style.minHeight = notice.offsetHeight + "px";
    }
    notice.querySelector("[data-broken-count]").textContent =
      broken === 1 ? "1 rule uses" : broken + " rules use";
    notice.querySelector("[data-broken-some]").hidden = broken === 0;
    notice.querySelector("[data-broken-none]").hidden = broken > 0;
    notice.className = "notice rules-notice " + (broken ? "notice-warning" : "notice-success");
    notice.querySelector("[data-broken-icon]").setAttribute("href", ICON + (broken ? "warning" : "ok"));
    if (broken && !showBroken.isConnected) {
      notice.appendChild(showBroken);
    } else if (!broken) {
      showBroken.remove();
    }
  }

  /** Recounts the Show filter, the data line and the notice after changes. */
  function recount() {
    var broken = rows.filter(function (r) { return r.dataset.broken === "true"; }).length;
    var off = rows.filter(function (r) { return r.dataset.enabled !== "true"; }).length;
    root.querySelector('[data-count="all"]').textContent = rows.length;
    root.querySelector('[data-count="broken"]').textContent = broken;
    root.querySelector('[data-count="off"]').textContent = off;
    var total = document.querySelector("[data-rule-total]");
    total.textContent = rows.length + (rows.length === 1 ? " rule" : " rules");
    syncNotice(broken);
  }

  function setBadge(row) {
    var b = BADGES[statusOf(row)];
    var badge = row.querySelector("[data-status-badge]");
    badge.className = "badge " + b[0];
    badge.innerHTML = '<svg class="icon" aria-hidden="true"><use href="' + ICON + b[1] + '"/></svg>' + b[2];
  }

  /** Writes a result on the reserved line, with an Undo button. */
  function report(text, undo) {
    statusEl.innerHTML = '<svg class="icon rules-ok-icon" aria-hidden="true"><use href="' + ICON + 'ok"/></svg>';
    statusEl.appendChild(document.createTextNode(text));
    if (undo) {
      var button = document.createElement("button");
      button.type = "button";
      button.className = "btn btn-quiet btn-sm";
      button.textContent = "Undo";
      button.addEventListener("click", function () {
        // Undo is a write too; a newer write replaces this line anyway.
        if (busy) {
          return;
        }
        undo();
        region.focus();
      });
      statusEl.appendChild(button);
    }
  }

  /** Shows a button as working (spinner and aria-busy); returns a reset. */
  function working(button) {
    var html = button.innerHTML;
    var label = button.textContent;
    busy = true;
    button.setAttribute("aria-busy", "true");
    button.innerHTML = '<span class="spinner" aria-hidden="true"></span>';
    button.appendChild(document.createTextNode(label));
    updateSelection();
    return function () {
      busy = false;
      button.removeAttribute("aria-busy");
      button.innerHTML = html;
    };
  }

  function plural(n) {
    return n === 1 ? "1 rule" : n + " rules";
  }

  /** Turns the selected rules on or off, as one saved change. */
  function turn(on) {
    var targets = selected().filter(function (r) {
      return (r.dataset.enabled === "true") !== on;
    });
    var done = working(on ? bulk.on : bulk.off);
    statusEl.textContent = (on ? "Turning on " : "Turning off ") + plural(targets.length) + "…";
    setTimeout(function () {
      function apply(value) {
        targets.forEach(function (r) {
          r.dataset.enabled = String(value);
          setBadge(r);
        });
        recount();
      }
      apply(on);
      selected().forEach(function (r) { checkbox(r).checked = false; });
      done();
      render();
      report(
        on ? "Turned on " + plural(targets.length) + ". They run at 2:00 PM."
           : "Turned off " + plural(targets.length) + ". They stay off until you turn them on.",
        function () {
          apply(!on);
          render();
          report((on ? "Turned off " : "Turned on ") + plural(targets.length) + " again.");
        }
      );
    }, 800);
  }

  // ---- Delete -------------------------------------------------------------

  var pending = null;
  var opener = null;
  var confirmBtn = dialog.querySelector("[data-delete-confirm]");
  var deleteStatus = dialog.querySelector("[data-delete-status]");
  var deleteError = dialog.querySelector("[data-delete-error]");

  /** Opens the delete dialog for one row or for the selected rows. */
  function askDelete(targets, from) {
    pending = targets;
    opener = from;
    var one = targets.length === 1;
    var addr = targets[0].dataset.group;
    dialog.querySelector("[data-delete-title]").textContent =
      one ? "Delete the rule for " + addr + "?" : "Delete " + targets.length + " rules?";
    dialog.querySelector("[data-delete-what]").textContent = one ? addr : "these groups";
    dialog.querySelector("[data-delete-it]").textContent = one ? "the rule" : "the rules";
    var list = dialog.querySelector("[data-delete-list]");
    list.textContent = "";
    list.hidden = one;
    targets.forEach(function (r) {
      var li = document.createElement("li");
      li.textContent = r.dataset.group;
      list.appendChild(li);
    });
    confirmBtn.textContent = one ? "Delete rule" : "Delete " + targets.length + " rules";
    deleteStatus.textContent = "";
    deleteError.textContent = "";
    dialog.showModal();
  }

  var cancelBtn = dialog.querySelector("[data-delete-cancel]");

  function deleting() {
    return confirmBtn.getAttribute("aria-busy") === "true";
  }

  /**
   * Shows the dialog as waiting for Sync, as the Runs and History dialogs
   * do: the confirm button is busy, and Cancel is unavailable, described by
   * the dialog's status line, which says why (UI-R-013, UI-R-023).
   */
  function setDeleteWaiting(waiting, label, count) {
    if (waiting) {
      confirmBtn.setAttribute("aria-busy", "true");
      confirmBtn.setAttribute("aria-disabled", "true");
      confirmBtn.innerHTML = '<span class="spinner" aria-hidden="true"></span>';
      confirmBtn.appendChild(document.createTextNode(label));
      cancelBtn.setAttribute("aria-disabled", "true");
      cancelBtn.setAttribute("aria-describedby", deleteStatus.id);
      // The spinner sits on the button, the words on the dialog's reserved
      // line (shared with a refusal, so it is cleared first).
      deleteError.textContent = "";
      deleteStatus.textContent = (count === 1 ? "Deleting the rule…" : "Deleting " + count + " rules…") +
        " A sent delete can't be taken back.";
    } else {
      confirmBtn.removeAttribute("aria-busy");
      confirmBtn.removeAttribute("aria-disabled");
      confirmBtn.textContent = label;
      cancelBtn.removeAttribute("aria-disabled");
      cancelBtn.removeAttribute("aria-describedby");
      deleteStatus.textContent = "";
    }
  }

  dialog.addEventListener("close", function () {
    var target = opener && document.contains(opener) && !opener.closest("[hidden]") ? opener : region;
    target.focus();
  });
  // Escape asks to close ("cancel"); while the delete is out the dialog
  // stays open. The keydown is stopped too: Chrome ignores a cancelled
  // "cancel" on a second Escape with no click in between.
  dialog.addEventListener("cancel", function (event) {
    if (deleting()) {
      event.preventDefault();
    }
  });
  dialog.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && deleting()) {
      event.preventDefault();
    }
  });
  cancelBtn.addEventListener("click", function () {
    if (isOn(cancelBtn)) {
      dialog.close();
    }
  });

  confirmBtn.addEventListener("click", function () {
    if (deleting()) {
      return;
    }
    // Another write started after the dialog opened: refuse, in the
    // dialog, rather than let the two responses overwrite each other.
    if (busy) {
      deleteError.textContent = WAIT;
      return;
    }
    var targets = pending;
    var label = confirmBtn.textContent;
    busy = true;
    updateSelection();
    setDeleteWaiting(true, label, targets.length);
    setTimeout(function () {
      // A refusal (for example a newer change by someone else) would be
      // written to [data-delete-error] here, leaving the dialog open.
      busy = false;
      setDeleteWaiting(false, label);
      rows = rows.filter(function (r) { return targets.indexOf(r) === -1; });
      targets.forEach(function (r) {
        checkbox(r).checked = false;
        r.remove();
      });
      recount();
      render();
      dialog.close();
      var what = targets.length === 1 ? "the rule for " + targets[0].dataset.group : plural(targets.length);
      report("Deleted " + what + ".", function () {
        targets.forEach(function (r) {
          rows.push(r);
          body.appendChild(r);
        });
        recount();
        render();
        report("Restored " + what + ".");
      });
    }, 700);
  });

  // ---- Wiring -------------------------------------------------------------

  search.addEventListener("input", function () {
    state.query = search.value.trim().toLowerCase();
    state.page = 0;
    render();
  });

  /**
   * Sets the Show filter, ticks its radio and keeps it in the address
   * (?status=broken|off), so a link such as the Dashboard's broken-rules
   * alert opens the filtered view and a reload shows the same view
   * (UI-R-012).
   */
  function setFilter(value) {
    state.filter = value;
    state.page = 0;
    filters.forEach(function (radio) {
      radio.checked = radio.value === value;
    });
    var url = new URL(window.location.href);
    if (value === "all") {
      url.searchParams.delete("status");
    } else {
      url.searchParams.set("status", value);
    }
    history.replaceState(null, "", url);
  }

  filters.forEach(function (radio) {
    radio.addEventListener("change", function () {
      setFilter(radio.value);
      render();
    });
  });

  root.querySelectorAll("th[data-sort-key]").forEach(function (th) {
    th.querySelector(".sort").addEventListener("click", function () {
      var key = th.getAttribute("data-sort-key");
      state.dir = state.key === key ? -state.dir : 1;
      state.key = key;
      state.page = 0;
      root.querySelectorAll("th[data-sort-key]").forEach(function (other) {
        var use = other.querySelector("use");
        if (other === th) {
          other.setAttribute("aria-sort", state.dir === 1 ? "ascending" : "descending");
          use.setAttribute("href", ICON + (state.dir === 1 ? "sort-up" : "sort-down"));
        } else {
          other.removeAttribute("aria-sort");
          use.setAttribute("href", ICON + "sort");
        }
      });
      render();
    });
  });

  pageSize.addEventListener("change", function () {
    state.size = pageSize.value === "all" ? 0 : Number(pageSize.value);
    state.page = 0;
    render();
  });
  prev.addEventListener("click", function () {
    if (isOn(prev)) {
      state.page -= 1;
      render();
    }
  });
  next.addEventListener("click", function () {
    if (isOn(next)) {
      state.page += 1;
      render();
    }
  });

  body.addEventListener("change", function (event) {
    if (event.target.classList.contains("rules-check")) {
      updateSelection();
    }
  });
  selectPage.addEventListener("change", function () {
    shown.forEach(function (r) { checkbox(r).checked = selectPage.checked; });
    updateSelection();
  });
  selectAll.addEventListener("click", function () {
    if (!isOn(selectAll)) {
      return;
    }
    shown.forEach(function (r) { checkbox(r).checked = true; });
    updateSelection();
  });

  bulk.on.addEventListener("click", function () {
    if (isOn(bulk.on) && !busy) {
      turn(true);
    }
  });
  bulk.off.addEventListener("click", function () {
    if (isOn(bulk.off) && !busy) {
      turn(false);
    }
  });
  bulk.delete.addEventListener("click", function () {
    if (isOn(bulk.delete) && !busy) {
      askDelete(selected(), bulk.delete);
    }
  });
  body.addEventListener("click", function (event) {
    var button = event.target.closest("[data-delete-row]");
    if (button && isOn(button) && !busy) {
      askDelete([button.closest("tr")], button);
    }
  });

  // The empty row's action clears what hides the rows: the search
  // ("search"), the Show filter ("filter") or both ("all"). Focus goes to
  // the control that was reset (the search box when both were), because
  // the button itself disappears with the empty row.
  emptyRow.querySelector("[data-empty-action]").addEventListener("click", function (event) {
    var mode = event.currentTarget.dataset.mode;
    if (mode !== "search") {
      setFilter("all");
    }
    if (mode !== "filter") {
      search.value = "";
      state.query = "";
    }
    state.page = 0;
    (mode === "filter" ? filters[0] : search).focus();
    render();
  });

  if (showBroken) {
    showBroken.addEventListener("click", function () {
      setFilter("broken");
      render();
    });
  }

  /**
   * Run now: queues a run of the module's job; the answer goes on the
   * reserved line under the button. As on the Runs page, once the job is
   * queued Run now stays unavailable, described by that line ("Queued as
   * run N."), so repeated clicks never queue more runs (UI-R-010).
   */
  var runNow = document.querySelector("[data-run-now]");
  var runStatus = document.querySelector("[data-run-status]");
  runNow.addEventListener("click", function () {
    if (!isOn(runNow)) {
      return;
    }
    var html = runNow.innerHTML;
    runNow.setAttribute("aria-busy", "true");
    runNow.setAttribute("aria-disabled", "true");
    runNow.setAttribute("aria-describedby", runStatus.id);
    runNow.innerHTML = '<span class="spinner" aria-hidden="true"></span>Run now';
    runStatus.textContent = "Starting a run…";
    setTimeout(function () {
      runNow.removeAttribute("aria-busy");
      runNow.innerHTML = html;
      runStatus.textContent = "Queued as run 1483. It starts within a minute.";
    }, 700);
  });

  // Open the view the address names, if it is one of the Show filters.
  var wanted = new URLSearchParams(window.location.search).get("status");
  if (wanted === "broken" || wanted === "off") {
    setFilter(wanted);
  }
  render();
})();
