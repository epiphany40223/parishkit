/*
 * The collection tables on a module's page (#2216 task 2.4; Sync UI spec,
 * "Collection table"; prototype table.js). The server renders each view
 * (search, the Show filter, sorting, paging: collection.html, table.html)
 * and every change; sync.js's in-place helper sends them and swaps the
 * table's region (UI-R-010), module-requests.js queues them with every
 * other request on the page, and config-form.js puts each answer's
 * address in the bar (UI-R-012). This script adds what the table needs
 * beyond them:
 *
 * - reads: typing in the search box reads after a short pause, a new Show
 *   choice or Rows per page at once, each from the first page (the page
 *   control is cleared; a sort heading clears it itself,
 *   data-inplace-resets). Every read goes through the page's coordinator
 *   (ParishKitRequests), which owns each request's life: when it goes,
 *   that a change calls it off and reads it again, that one with no
 *   answer puts the filter and Rows per page back to the view shown, and
 *   focus. A read whose words differ from what is typed when it answers
 *   is followed by another. The pause belongs to the table (its
 *   data-ct), not to one drawing of it: any newer read of the table, also
 *   one of a table an answer drew again, calls it off;
 * - selection of the current page only: its count, the page's tickbox
 *   (with its mixed state), and the bulk bar. Turn on is available when a
 *   selected row isn't on, Turn off when one isn't off (a stored value
 *   that is neither, which both repair, counts for both: data-ct-state,
 *   from storage.enabled_is), Delete when any is selected; otherwise the
 *   reason is on the bar's reserved line (UI-R-013), which also holds the
 *   last change's outcome and its Undo (UI-R-011). Rows still on the page
 *   after a read stay ticked, a row that leaves the view is unticked, and a
 *   change's answer starts with nothing ticked;
 * - while any request of the table is out its tickboxes are held (the
 *   request's hold, which the coordinator releases when it ends), so no
 *   tick changes under it; a read leaves every change available. While a
 *   change is out on the page, every other change is unavailable with
 *   "Wait for the current change to finish." (module-requests.js), and
 *   the acting button is busy (UI-R-023). After an update starts
 *   (UI-R-013), once the page shows settings no longer stored
 *   (config-form.js's reload lock), or for config that can't be changed
 *   (data-ct-lock), they are unavailable with that reason instead;
 * - Delete, for a row or the selection, asks first in the table's dialog
 *   (UI-R-032), which names what goes and stays open while its request is
 *   out (config-form.js's confirm dialogs); reads wait while it is open.
 *   Its answer focuses the table, and the outcome is said on the bar's
 *   line;
 * - the empty table's button clears the search, the filter or both;
 * - Check now: how the check stands is said on its line, and the table is
 *   read again once the service has answered (``followCheck``).
 *
 * Every listener is delegated, so swapped-in content works like the first.
 * The table's part of each request's life is its watch (``watched``),
 * which the coordinator calls when the request is actually sent and when
 * it ends. It runs on DOMContentLoaded after sync.js, module-requests.js
 * and config-form.js (all deferred, in that order). No dependencies, no
 * inline script (UI-S-001, UI-S-002).
 */
(function () {
  "use strict";

  var sync = null;
  var requests = null;
  // How long typing pauses before the search is read.
  var PAUSE_MS = 300;
  // Each table's pending pause, by its data-ct key: {timer, typed}. The
  // table's, not one drawing's, so a newer read of a table an answer drew
  // again calls off the pause its old drawing started (the latest choice
  // wins); the words typed go in a search box an answer draws meanwhile
  // (``keepTyped``).
  var pauses = {};

  /** Wires the page, when it has a collection table and its helpers. */
  function init() {
    sync = window.ParishKitSync;
    requests = window.ParishKitRequests;
    if (!sync || !requests || !document.querySelector("[data-ct]")) {
      return;
    }
    paintAll(document);
    followChecks(document);
    document.addEventListener("parishkit:drawn", onDrawn);
    document.addEventListener("change", onChange);
    document.addEventListener("input", onInput);
    document.addEventListener("click", onClick);
    requests.watch(watched);
    // Regions swapped in, then reasons given or lifted (an update starting
    // or ending, data-maintenance on <body>; the reload lock on a table
    // control).
    new MutationObserver(onMutations).observe(document.body, {
      subtree: true,
      childList: true,
      attributes: true,
      attributeFilter: ["data-unavailable", "data-maintenance"]
    });
    // UI-R-013: checked again from the back/forward cache, and on a page loaded
    // anew, where the browser may tick rows after this script ran (#4510).
    window.addEventListener("pageshow", function () {
      paintAll(document);
    });
  }

  /* ---- Finding things -------------------------------------------------- */

  /** The element ``id`` names in this table: ct-<what>-<collection>. */
  function part(section, what) {
    return document.getElementById("ct-" + what + "-" + section.getAttribute("data-ct"));
  }

  /** The table's region (the part every read and change answers with). */
  function region(section) {
    return document.getElementById("ct-" + section.getAttribute("data-ct"));
  }

  /** The view the region shows (its root: data-ct-status and friends). */
  function shown(section) {
    var where = region(section);
    return where ? where.querySelector(".ct-view") : null;
  }

  /** The tickboxes of the rows on this page. */
  function checks(section) {
    var where = region(section);
    return where ? Array.prototype.slice.call(where.querySelectorAll(".ct-check")) : [];
  }

  /** The ticked rows. */
  function ticked(section) {
    return checks(section).filter(function (box) {
      return box.checked;
    }).map(function (box) {
      return box.closest("tr");
    });
  }

  /* ---- Reads -------------------------------------------------------------- */

  /**
   * Reads the table as the toolbar now asks, from the first page (its page
   * control is cleared), through the page's coordinator
   * (module-requests.js: the latest read of a table wins).
   */
  function read(section) {
    unpause(section);
    var nav = part(section, "nav");
    if (section.isConnected && nav) {
      requests.choose(nav, section.getAttribute("data-ct-prefix") + "p", "");
      requests.read(nav);
    }
  }

  /** Calls off the table's pending pause, whichever drawing started it. */
  function unpause(section) {
    var key = section.getAttribute("data-ct");
    if (pauses[key]) {
      window.clearTimeout(pauses[key].timer);
    }
    delete pauses[key];
  }

  /**
   * After an answer drew the page region again (a Save's, a Revert's)
   * while a table's pause runs: the words typed, never read yet, go in
   * the new search box, and its page back to the first, as typing did.
   * So a read asked before the pause ends (Rows per page, a sort, Enter)
   * asks for them, as the pause's own read would.
   */
  function keepTyped(root) {
    root.querySelectorAll("[data-ct]").forEach(function (section) {
      var pending = pauses[section.getAttribute("data-ct")];
      var box = part(section, "search");
      var nav = part(section, "nav");
      if (pending && box && nav && box.value !== pending.typed) {
        box.value = pending.typed;
        requests.choose(nav, section.getAttribute("data-ct-prefix") + "p", "");
      }
    });
  }

  /**
   * Starts (again) the pause after typing, then reads. If an answer (a
   * Save's, a Revert's) drew the table again meanwhile, the words typed
   * go in the new search box and that table is read: they were never
   * read, and the new box shows what the old view asked.
   */
  function pause(section) {
    var search = part(section, "search");
    var typed = search ? search.value : "";
    unpause(section);
    var timer = window.setTimeout(function () {
      delete pauses[section.getAttribute("data-ct")];
      var now = section.isConnected ? section :
        document.querySelector('[data-ct="' + CSS.escape(section.getAttribute("data-ct")) + '"]');
      var box = now && part(now, "search");
      if (now !== section && box) {
        box.value = typed;
      }
      if (now) {
        read(now);
      }
    }, PAUSE_MS);
    pauses[section.getAttribute("data-ct")] = { timer: timer, typed: typed };
  }

  /**
   * After a swap: the toolbar shows the view the table shows, its
   * defaults (defaultChecked) included, which is what the coordinator
   * puts the filter back to after a read that never comes
   * (putBackShown), and the section takes the answer's lock (config can
   * stop or start being changeable; a change of state also brings the
   * reload lock).
   *
   * While a read of the table waits (``keep``), the Show filter is the
   * person's choice, which that read will ask for: it is left alone,
   * defaults too. Every answer drawn meanwhile (a change's, which calls
   * the read off, or one of another form's reads) shows the view the
   * page's address names, the one the defaults already hold, so there is
   * nothing to follow; and writing the checked attribute would be one
   * more way to move a radio the person's choice unchecked (an engine
   * may reset a radio from it until script or the person sets it).
   */
  function follow(section, view) {
    var status = view.getAttribute("data-ct-status");
    var nav = part(section, "nav");
    var keep = nav && requests.waiting(nav);
    section.querySelectorAll("[data-ct-filter]").forEach(function (radio) {
      if (!keep) {
        radio.defaultChecked = radio.value === status;
        radio.checked = radio.defaultChecked;
      }
    });
    var lock = view.getAttribute("data-ct-lock");
    if (lock) {
      section.setAttribute("data-ct-lock", lock);
    } else {
      section.removeAttribute("data-ct-lock");
    }
  }

  /* ---- Check now ---------------------------------------------------------- */

  /**
   * Says how the table's check stands (check_state.html) on its line,
   * which outlives every redraw. Once it is over, what read itself is
   * taken away, which ends its polling (sync.js); after one that came to
   * something every table that can show it is read again, in the view it
   * shows, for the notice, the counts and the rows: a check asks about
   * all that the module uses. "unsure": something got no clear answer.
   */
  function followCheck(section) {
    var where = part(section, "check");
    var check = where && where.querySelector("[data-ct-check]");
    var line = part(section, "check-status");
    if (!check || !line) {
      return;
    }
    var state = check.getAttribute("data-ct-check");
    var tone = { done: "ok", unsure: "warn", failed: "error" }[state];
    sync.say(line, check.textContent.trim(), tone || "working");
    if (tone) {
      where.replaceChildren();
    }
    if (state === "done" || state === "unsure") {
      document.querySelectorAll("[data-ct]").forEach(function (each) {
        if (part(each, "check")) {
          requests.read(part(each, "nav"));
        }
      });
    }
  }

  /** What a check's region drew when it read itself. */
  function onDrawn(event) {
    var section = event.target.closest("[data-ct]");
    if (section && event.target === part(section, "checking")) {
      followCheck(section);
    }
  }

  /** Follows the checks that were out when the page (or ``root``) was drawn. */
  function followChecks(root) {
    root.querySelectorAll("[data-ct]").forEach(followCheck);
  }

  /* ---- The bulk bar (UI-R-013) ------------------------------------------- */

  /**
   * Why every change on the table is unavailable now, as [words, kind], or
   * null: an update installing, a change out, the page showing settings
   * no longer stored, or config that can't be changed (the server's).
   */
  function blocked(section) {
    var update = document.body.getAttribute("data-maintenance");
    if (update) {
      return [update, "lock"];
    }
    if (requests.writing()) {
      return [requests.WAIT, ""];
    }
    var main = document.querySelector(".cf-main");
    var reload = main && main.getAttribute("data-cf-reload-reason");
    if (reload) {
      return [reload, ""];
    }
    var lock = section.getAttribute("data-ct-lock");
    return lock ? [lock, ""] : null;
  }

  /**
   * Gives a control the table's own prerequisite reason (sync.js's
   * "prerequisite", with ``words``) or takes it away. Every other reason
   * (a change out, the reload lock) is sync.js's own, so the control is
   * available only when none holds (UI-R-013). Only a change is written:
   * the table repaints on every data-unavailable change.
   */
  function available(el, yes, words) {
    if (!el) {
      return;
    }
    el.setAttribute("data-reason-prerequisite", words);
    // The server renders the bar's actions aria-disabled with no reason
    // (none is ticked yet): taking the reason away lifts that too.
    var drawn = el.getAttribute("aria-disabled") === "true" && !el.hasAttribute("data-unavailable");
    if (yes && (drawn || sync.hasReason(el, "prerequisite"))) {
      sync.removeReason(el, "prerequisite");
    } else if (!yes && !sync.hasReason(el, "prerequisite")) {
      sync.addReason(el, "prerequisite");
    }
  }

  /** Whether some row of ``rows`` isn't in ``state`` (on, off). */
  function someNot(rows, state) {
    return rows.some(function (row) {
      return row.getAttribute("data-ct-state") !== state;
    });
  }

  /**
   * Brings the bar in line with the ticks and the table's state: the
   * count, the page's tickbox, each action's availability, and the reason
   * on the reserved line. Turn on needs a ticked row that isn't on, Turn
   * off one that isn't off, Delete any (prototype table.js).
   *
   * The table's own reasons (the ticks, an update installing, which
   * sync.js gives no type=button control, config that can't be changed)
   * are each action's prerequisite; a change out ("wait",
   * module-requests.js) and the reload lock ("reload", config-form.js)
   * are reasons of their own. All share the reserved line, which this
   * owns (data-reason-owner): what this says there is drawn as its
   * reason, and the paint that every reason change brings says the bar's
   * (``blocked``, then the ticks) last. sync.js never draws an action's
   * reasons on the outcome line beside it.
   */
  function paint(section) {
    var reason = part(section, "reason");
    if (!reason) {
      return; // damaged config: no actions at all
    }
    var noun = section.getAttribute("data-ct-noun");
    var nouns = section.getAttribute("data-ct-nouns");
    var boxes = checks(section);
    var rows = ticked(section);
    var count = part(section, "selected");
    var counted = rows.length + " selected" +
      (rows.length && rows.length === boxes.length ? ", all on this page" : "");
    // Written only when it changes: every reason change on the table
    // repaints it, and WebKit, drawing a rewritten count in the same
    // frame as a line's new icon, laid the page out a line shorter for a
    // moment, so a page scrolled to its end moved up behind an open
    // dialog (UI-R-011; review r13).
    if (count.textContent !== counted) {
      count.textContent = counted;
    }
    var page = part(section, "page");
    if (page) {
      page.checked = rows.length > 0 && rows.length === boxes.length;
      page.indeterminate = rows.length > 0 && rows.length < boxes.length;
    }
    var turnOn = someNot(rows, "on");
    var turnOff = someNot(rows, "off");
    var stop = blocked(section);
    var own = owned(section);
    var on = part(section, "on");
    var view = shown(section);
    var text = "";
    if (!rows.length) {
      text = view ? view.getAttribute("data-ct-idle") : "";
    } else if (on && !turnOn) {
      text = rows.length === 1 ? "The selected " + noun + " is already on." :
        "The selected " + nouns + " are already on.";
    } else if (on && !turnOff) {
      text = rows.length === 1 ? "The selected " + noun + " is already off." :
        "The selected " + nouns + " are already off.";
    }
    var said = stop || [text, ""];
    var words = own ? own[0] : text;
    available(on, !own && turnOn, words);
    available(part(section, "off"), !own && turnOff, words);
    available(part(section, "delete"), !own && rows.length > 0, words);
    // Each action's description is sync.js's (its ``describe``): the
    // reason line's words while it is unavailable, its change's working
    // words while it is busy, nothing while it is available.
    section.querySelectorAll("[data-ct-delete], [data-ct-undo]").forEach(function (button) {
      available(button, !own, words);
    });
    var lock = reason.querySelector(".icon") !== null;
    if (reason.textContent !== said[0] || lock !== (said[1] === "lock")) {
      sync.say(reason, said[0], said[1]);
    }
  }

  /**
   * The table's own reason every change on it is unavailable for, as
   * [words, kind], or null: an update installing, or config that can't
   * be changed (the server's). A change out and the reload lock are
   * sync.js reasons of each action (``blocked`` has them all, for words).
   */
  function owned(section) {
    var update = document.body.getAttribute("data-maintenance");
    if (update) {
      return [update, "lock"];
    }
    var lock = section.getAttribute("data-ct-lock");
    return lock ? [lock, ""] : null;
  }

  /** Paints every table inside ``root``. */
  function paintAll(root) {
    root.querySelectorAll("[data-ct]").forEach(paint);
  }

  /**
   * Turns the ticked rows on or off: one request, one revision (the bulk
   * form; each row's token goes with its tickbox). Its working words name
   * what changes, counted from the selection.
   */
  function turn(section, button, on) {
    var form = part(section, "bulk");
    var rows = ticked(section).filter(function (row) {
      return row.getAttribute("data-ct-state") !== (on ? "on" : "off");
    });
    if (!form || !rows.length) {
      return;
    }
    var noun = rows.length === 1 ? section.getAttribute("data-ct-noun") : section.getAttribute("data-ct-nouns");
    form.querySelector("[data-ct-action]").value = on ? "on" : "off";
    form.setAttribute("data-inplace-working",
      (on ? "Turning on " : "Turning off ") + rows.length + " " + noun + "…");
    sync.submit(form, button); // the request carries the button: busy, never waiting
  }

  /* ---- Delete (UI-R-032) -------------------------------------------------- */

  /**
   * Opens the table's Delete dialog for ``rows`` (a row's, or the
   * selection's): it names what goes, carries each record's token, and
   * returns focus to ``opener`` if it is closed without deleting
   * (sync.js). A read out is called off while it is open
   * (module-requests.js): its answer would replace the dialog.
   */
  function askDelete(section, rows, opener) {
    var dialog = region(section).querySelector("[data-ct-dialog]");
    if (!dialog || !rows.length) {
      return;
    }
    var noun = section.getAttribute("data-ct-noun");
    var nouns = section.getAttribute("data-ct-nouns");
    var one = rows.length === 1;
    var name = rows[0].getAttribute("data-ct-label");
    dialog.querySelector("[data-ct-dialog-title]").textContent =
      one ? "Delete " + name + "?" : "Delete " + rows.length + " " + nouns + "?";
    dialog.querySelector("[data-ct-dialog-body]").textContent = one ?
      "Sync stops using this " + noun + ". The deletion is saved as a new revision, so Undo or History can put it back." :
      "Sync stops using these " + nouns + ". The deletion is saved as one new revision, so Undo or History can put them back.";
    var list = dialog.querySelector("[data-ct-dialog-list]");
    var holder = dialog.querySelector("[data-ct-dialog-ids]");
    list.textContent = "";
    holder.textContent = "";
    list.hidden = one;
    rows.forEach(function (row) {
      var id = row.getAttribute("data-ct-row");
      var item = document.createElement("li");
      item.textContent = row.getAttribute("data-ct-label");
      list.appendChild(item);
      holder.appendChild(hidden("ids", id));
      holder.appendChild(hidden("base-" + id, row.querySelector("[data-ct-base]").value));
    });
    var go = dialog.querySelector("[data-ct-dialog-go]");
    go.textContent = one ? "Delete " + noun : "Delete " + rows.length + " " + nouns;
    clearLine(go);
    // sync.js's dialog: closing gives focus back to ``opener`` by sync.js's
    // focus rule (returnFocus).
    sync.openDialog(dialog, opener);
  }

  /** A hidden input. */
  function hidden(name, value) {
    var input = document.createElement("input");
    input.type = "hidden";
    input.name = name;
    input.value = value;
    return input;
  }

  /**
   * Clears an earlier outcome from the dialog's line. A reason its button
   * has (an update installing) stays drawn there (UI-R-013), as for
   * config-form.js's Revert.
   */
  function clearLine(go) {
    sync.say(sync.statusLine(go), "");
  }

  /* ---- Events ------------------------------------------------------------- */

  /** Ticks, the page's tickbox, the Show filter and Rows per page. */
  function onChange(event) {
    var target = event.target;
    var section = target.closest && target.closest("[data-ct]");
    if (!section) {
      return;
    }
    if (target.hasAttribute("data-ct-page")) {
      checks(section).forEach(function (box) {
        box.checked = target.checked;
      });
      paint(section);
    } else if (target.classList.contains("ct-check")) {
      paint(section);
    } else if (target.hasAttribute("data-ct-filter") || target.hasAttribute("data-ct-rows")) {
      read(section);
    }
  }

  /**
   * Typing in the search box reads once the typing pauses. New words are
   * a new search, so the page goes back to the first at once: Enter
   * before the pause ends reads the form as it is (its default button),
   * and that read calls the pause off.
   */
  function onInput(event) {
    var target = event.target;
    if (target.hasAttribute && target.hasAttribute("data-ct-search")) {
      var section = target.closest("[data-ct]");
      var nav = part(section, "nav");
      if (nav) {
        requests.choose(nav, section.getAttribute("data-ct-prefix") + "p", "");
      }
      pause(section);
    }
  }

  /** The bar's actions, a row's Delete, Undo, the empty table's button and
      the notice's Show broken. */
  function onClick(event) {
    var target = event.target.closest ? event.target : event.target.parentElement;
    var button = target && target.closest("button");
    var section = button && button.closest("[data-ct]");
    if (!section) {
      return;
    }
    var off = button.getAttribute("aria-disabled") === "true";
    var kind = button.getAttribute("data-ct-bulk");
    if (kind && !off) {
      if (kind === "delete") {
        askDelete(section, ticked(section), button);
      } else {
        turn(section, button, kind === "on");
      }
    } else if (button.hasAttribute("data-ct-delete") && !off) {
      askDelete(section, [button.closest("tr")], button);
    } else if (button.hasAttribute("data-ct-undo") && !off) {
      sync.submit(button.form, button);
    } else if (button.hasAttribute("data-ct-clear")) {
      clear(section, button.getAttribute("data-ct-clear"));
    } else if (button.hasAttribute("data-ct-broken")) {
      // All of them, so without a search. Focus goes to what was set: the
      // answer redraws the notice.
      var broken = section.querySelector('[data-ct-filter][value="broken"]');
      part(section, "search").value = "";
      broken.checked = true;
      broken.focus();
      read(section);
    }
  }

  /**
   * The empty table's button: clears the search ("search"), the Show
   * filter ("filter") or both ("all"), and reads. Focus goes to what was
   * reset (the search box when both were), as the button goes with the
   * empty row.
   */
  function clear(section, mode) {
    var search = part(section, "search");
    if (mode !== "filter") {
      search.value = "";
    }
    var all = section.querySelector('[data-ct-filter][value="all"]');
    if (mode !== "search" && all) {
      all.checked = true;
    }
    (mode === "filter" && all ? all : search).focus();
    read(section);
  }

  /**
   * The table's part of each of its requests (the coordinator's watch,
   * module-requests.js), called when it is actually sent and when it
   * ends. Sent: its tickboxes are held until it ends, so no tick changes
   * under it (the focused one comes back, the coordinator's); a read
   * notes the words it sent and the ticks to put back after its answer; a
   * change starts its answer with nothing ticked and shows its button
   * working. Ended: the button stops working, a read that got no answer
   * forgets its ticks (they never left), and the bar is painted again.
   */
  var watched = {
    test: function (form) {
      return !!form.closest("[data-ct]");
    },
    onStart: function (request) {
      var section = request.form.closest("[data-ct]");
      request.data.section = section;
      var boxes = checks(section).concat(part(section, "page") || []);
      request.hold({ querySelectorAll: function () { return boxes; } });
      if (request.write) {
        section.pkTicked = null;
      } else {
        unpause(section); // Enter in the search box, or any newer read
        var search = part(section, "search");
        section.pkSent = search ? search.value : "";
        section.pkTicked = ticked(section).map(function (row) {
          return row.getAttribute("data-ct-row");
        });
      }
      paint(section);
    },
    onAnswer: function (request) {
      ended(request);
      if (request.form.closest(".ct-check-bar")) {
        followCheck(request.data.section);
      }
    },
    onFail: function (request) {
      if (!request.write) {
        request.data.section.pkTicked = null;
      }
      ended(request);
    },
    onCalledOff: function (request) {
      ended(request);
    }
  };

  /**
   * A request of the table ended: the bar follows (sync.js stopped the
   * acting button working; focus is the coordinator's).
   */
  function ended(request) {
    if (request.data.section.isConnected) {
      paint(request.data.section);
    }
  }

  /**
   * One batch of changes to the page, in order: regions swapped in first,
   * then reasons given or lifted.
   */
  function onMutations(records) {
    var repaint = [];
    records.forEach(function (record) {
      if (record.type === "childList") {
        swapped(record);
      }
    });
    records.forEach(function (record) {
      if (record.type !== "attributes") {
        return;
      }
      if (record.target === document.body) {
        repaint = Array.prototype.slice.call(document.querySelectorAll("[data-ct]"));
        return;
      }
      var section = record.target.closest && record.target.closest("[data-ct]");
      if (section && repaint.indexOf(section) < 0 && !record.target.matches("form")) {
        repaint.push(section);
      }
    });
    repaint.forEach(paint);
  }

  /**
   * After a table's region is swapped in: the toolbar follows it; a read's
   * rows that were ticked and are still on the page are ticked again;
   * search words typed since the last read was sent are read. The
   * answer's focus (the table, after a Delete or Undo: its
   * data-inplace-focus) is the coordinator's. A swap of the whole page
   * region (a Save) brings new tables, painted afresh.
   */
  function swapped(record) {
    var target = record.target;
    if (!record.addedNodes.length || !target.classList) {
      return;
    }
    if (target.id === "cf-region") {
      keepTyped(target);
      paintAll(target);
      followChecks(target);
      return;
    }
    if (!target.classList.contains("ct-region")) {
      return;
    }
    var section = target.closest("[data-ct]");
    var view = shown(section);
    if (!view) {
      return;
    }
    follow(section, view);
    (section.pkTicked || []).forEach(function (id) {
      var row = target.querySelector('tr[data-ct-row="' + CSS.escape(id) + '"]');
      var box = row && row.querySelector(".ct-check");
      if (box) {
        box.checked = true;
      }
    });
    section.pkTicked = null;
    paint(section);
    // Words typed while the read was out (exactly as typed: the server's
    // folding of spaces is not the browser's).
    var search = part(section, "search");
    if (search && !(section.getAttribute("data-ct") in pauses) && section.pkSent !== undefined && search.value !== section.pkSent) {
      pause(section);
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
