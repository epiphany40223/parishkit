/*
 * ParishKit family behaviour (#2517): the script beside parishkit.css.
 *
 * A family component's behaviour ships here, beside the family
 * stylesheet, so every product gets it without copying it (ui-conventions,
 * "family layer"). Product scripts (Sync: sync.js) hold only the product's
 * shell and its own components. Prototype version:
 *
 * - the Appearance switch (UI-V-001 to UI-V-003), wherever the product
 *   puts it;
 * - ARIA tabs ([data-tabs]): arrow keys, Home and End, the current tab in
 *   the URL;
 * - rows of section links and tabs (.tabs), kept with the current one in
 *   view;
 * - three helpers product scripts call, on window.ParishKit: dialog()
 *   (a native dialog held open while its request is out, focus back to
 *   its opener), showErrorSummary() and errorLink() (the error summary),
 *   and sortHeaders() (sortable table headings).
 *
 * Product scripts never wire these behaviours themselves; a static test
 * (tests/sync/test_prototype_family_script.py) trips if one does.
 */
(function () {
  "use strict";

  var ParishKit = window.ParishKit = window.ParishKit || {};

  /**
   * Family dialog (ui-conventions "Dialogs"). Wires a native <dialog>:
   *
   * - open(opener) shows it modally and remembers the control that opened
   *   it (by default the focused element);
   * - while options.held() is true (its request is out) Escape does not
   *   close it: both "cancel" and the key are stopped, since Chrome
   *   ignores a cancelled "cancel" on a second Escape with no click
   *   between;
   * - however it closes, focus goes back to the opener (Safari does not
   *   focus a clicked button, so this is explicit), or to
   *   options.fallback when the opener has gone or is hidden;
   *   close(false) closes it without moving focus, for a flow that moves
   *   focus itself or leaves the page.
   */
  ParishKit.dialog = function (dialog, options) {
    options = options || {};
    var opener = null;
    var giveBack = true;
    /** Says whether the dialog's request is out. */
    function held() {
      return options.held ? options.held() : false;
    }
    dialog.addEventListener("cancel", function (event) {
      if (held()) {
        event.preventDefault();
      }
    });
    dialog.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && held()) {
        event.preventDefault();
      }
    });
    dialog.addEventListener("close", function () {
      var back = giveBack;
      giveBack = true;
      if (!back) {
        return;
      }
      var target = opener && document.contains(opener) && !opener.closest("[hidden]") ? opener : options.fallback;
      if (target) {
        target.focus();
      }
    });
    return {
      open: function (from) {
        opener = from || document.activeElement;
        dialog.showModal();
      },
      close: function (returnFocus) {
        giveBack = returnFocus !== false;
        dialog.close();
      }
    };
  };

  /**
   * Family error summary (ui-conventions "Error summary"): shows a filled
   * summary, clearing any kept-but-cleared look, and focuses it.
   */
  ParishKit.showErrorSummary = function (summary) {
    summary.classList.remove("is-cleared");
    summary.hidden = false;
    summary.focus();
  };

  /**
   * One error summary entry's link: its words, and focus to the field on
   * activation (an in-page jump alone would scroll without focusing).
   */
  ParishKit.errorLink = function (field, words) {
    var a = document.createElement("a");
    a.href = "#" + (field.id || "");
    a.textContent = words;
    a.addEventListener("click", function (event) {
      event.preventDefault();
      field.focus();
    });
    return a;
  };

  /**
   * Family sortable headings (ui-conventions "Tables"): each th[data-sort-key]
   * in root holds a .sort button. Pressing one sorts by it, ascending, or
   * flips the direction when it is already the key; aria-sort and the icon
   * (iconBase + "sort", "sort-up" or "sort-down") follow on every heading.
   * onSort(key, dir) is told the new order (dir 1 or -1) and redraws.
   */
  ParishKit.sortHeaders = function (root, iconBase, current, onSort) {
    var key = current.key;
    var dir = current.dir;
    var heads = root.querySelectorAll("th[data-sort-key]");
    heads.forEach(function (th) {
      th.querySelector(".sort").addEventListener("click", function () {
        var chosen = th.getAttribute("data-sort-key");
        dir = key === chosen ? -dir : 1;
        key = chosen;
        heads.forEach(function (other) {
          var use = other.querySelector("use");
          if (other === th) {
            other.setAttribute("aria-sort", dir === 1 ? "ascending" : "descending");
            use.setAttribute("href", iconBase + (dir === 1 ? "sort-up" : "sort-down"));
          } else {
            other.removeAttribute("aria-sort");
            use.setAttribute("href", iconBase + "sort");
          }
        });
        onSort(key, dir);
      });
    });
  };

  /**
   * Wires the Appearance radio group: Light, Dark or Device. The choice is
   * the signed-in administrator's preference: it applies at once, then is
   * saved to the account in place (the form's action, CSRF token included),
   * so it follows them to every computer. One save is in flight at a time
   * (UI-R-010): a choice made while saving waits, and only the latest one
   * is sent when the current save settles. A failed save puts the last
   * saved choice back and says so on the group's status line, unless a
   * newer choice is already waiting to be sent. Without a form action (the
   * static prototype) the choice lasts for this page only.
   */
  function initAppearance() {
    var root = document.documentElement;
    var form = document.querySelector("[data-appearance]");
    if (!form) {
      return;
    }
    var radios = form.querySelectorAll('input[name="appearance"]');
    var status = form.querySelector("[data-appearance-status]");
    // Enter on a radio would submit the form natively (implicit
    // submission) and leave the page; every change already saves in place.
    form.addEventListener("submit", function (event) {
      event.preventDefault();
    });
    var NAMES = { light: "Light", dark: "Dark", device: "Match this device" };
    var saved = null; // The choice the account holds, as far as we know.
    var saving = false; // True while a save request is in flight.
    var waiting = null; // The latest choice made during a save, if any.

    /** Returns the choice now on the page. */
    function current() {
      return root.getAttribute("data-theme") || "device";
    }
    /** Shows a choice on the page and in the radios. */
    function apply(value) {
      if (value === "light" || value === "dark") {
        root.setAttribute("data-theme", value);
      } else {
        root.removeAttribute("data-theme");
      }
      radios.forEach(function (radio) {
        radio.checked = radio.value === value;
      });
    }
    /** Writes the status line, with the family spinner while working. */
    function say(text, working) {
      status.textContent = "";
      if (working) {
        var spinner = document.createElement("span");
        spinner.className = "spinner";
        spinner.setAttribute("aria-hidden", "true");
        status.appendChild(spinner);
      }
      status.appendChild(document.createTextNode(text));
    }
    /**
     * Saves one choice, then, once it settles, sends the choice that was
     * made meanwhile (if it differs from what is now saved) or reports.
     */
    function save(value) {
      saving = true;
      say("Saving…", true);
      var body = new FormData(form);
      body.set("appearance", value);
      // redirect: "manual" so an ended session's redirect to sign-in is a
      // failure (an opaque redirect, not ok) instead of a followed 200; the
      // endpoint answers a real save with 204.
      fetch(form.getAttribute("action"), { method: "POST", body: body, credentials: "same-origin", redirect: "manual" })
        .then(function (response) {
          if (response.status !== 204) {
            throw new Error(String(response.status));
          }
          return true;
        })
        .catch(function () {
          return false;
        })
        .then(function (ok) {
          saving = false;
          if (ok) {
            saved = value;
          }
          var next = waiting;
          waiting = null;
          if (next !== null && next !== saved) {
            save(next);
          } else if (ok || next !== null) {
            say("Saved.");
          } else {
            // Nothing newer was chosen, so the page goes back to the
            // choice the account still holds.
            apply(saved);
            say("Couldn't save " + NAMES[value] + ", so " + NAMES[saved] + " is back. Try again.");
          }
        });
    }

    saved = current();
    apply(saved);
    radios.forEach(function (radio) {
      radio.addEventListener("change", function () {
        apply(radio.value);
        if (!form.getAttribute("action")) {
          return;
        }
        if (saving) {
          waiting = radio.value;
          return;
        }
        save(radio.value);
      });
    });
  }

  /**
   * A row of section links (family tabs) scrolls sideways on a narrow
   * screen. Scroll the row itself, never the page, so the current link is
   * in view: on the last section of a long row it would otherwise be off
   * the edge. Measured with client rectangles, so the row's positioning
   * does not matter. The current link is looked up each time, since an
   * ARIA tab row changes its selected tab in place. Checked again only
   * when the window's width changes (a phone's toolbar showing or hiding
   * changes only its height), and only when the link is out of view, so a
   * row the person scrolled by hand stays where they left it.
   */
  function initTabRows() {
    var EDGE = 16; // px of room left beside the current link
    var rows = document.querySelectorAll(".tabs");
    var width = window.innerWidth;
    /** Scrolls each row just enough to show its current link. */
    function reveal() {
      rows.forEach(function (row) {
        var current = row.querySelector('[aria-current="page"], [aria-selected="true"]');
        if (!current) {
          return;
        }
        var box = row.getBoundingClientRect();
        var link = current.getBoundingClientRect();
        if (link.right > box.right) {
          row.scrollLeft += link.right - box.right + EDGE;
        } else if (link.left < box.left) {
          row.scrollLeft -= box.left - link.left + EDGE;
        }
      });
    }
    if (rows.length) {
      reveal();
      window.addEventListener("resize", function () {
        if (window.innerWidth !== width) {
          width = window.innerWidth;
          reveal();
        }
      });
    }
  }

  /**
   * ARIA tabs: each [data-tabs] row of role="tab" buttons shows one panel.
   * The current tab is kept in the URL (#<id without "tab-">), so a reload
   * shows the same view (UI-R-012); replaceState leaves the back button
   * alone and never scrolls. Arrows move to the neighbour (wrapping), Home
   * and End to the ends. A link or typed URL naming a tab opens it.
   */
  function initTabs() {
    document.querySelectorAll("[data-tabs]").forEach(function (row) {
      var tabs = Array.prototype.slice.call(row.querySelectorAll('[role="tab"]'));
      /** Shows one tab's panel and writes it into the URL. */
      function select(tab) {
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
          select(tab);
        });
        tab.addEventListener("keydown", function (event) {
          var to = {
            ArrowRight: tabs[(i + 1) % tabs.length],
            ArrowLeft: tabs[(i - 1 + tabs.length) % tabs.length],
            Home: tabs[0],
            End: tabs[tabs.length - 1]
          }[event.key];
          if (to) {
            event.preventDefault();
            select(to);
            to.focus();
          }
        });
      });
      /** Opens the tab the URL names; other hashes are left alone. */
      function openLinked() {
        var linked = document.getElementById("tab-" + location.hash.slice(1));
        if (linked && tabs.indexOf(linked) >= 0) {
          select(linked);
        }
      }
      openLinked();
      window.addEventListener("hashchange", openLinked);
    });
  }

  initAppearance();
  initTabs();
  initTabRows();
})();
