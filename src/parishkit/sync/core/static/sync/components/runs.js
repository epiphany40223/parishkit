/*
 * The Runs page (#2214): adds to the log what is logged, and counts how long
 * each running step has run. On the Past runs page, its filters.
 *
 * The server sends the moment a step started (<time data-runs-since>), as an
 * answer that held the elapsed time would differ at every read (UI spec,
 * "Self-updating regions"). No live region holds it, so nothing is announced.
 */
(function () {
  "use strict";

  /** ``seconds`` in words, as jobs/views.py's ``took`` has them. */
  function words(seconds) {
    var minutes = Math.floor(seconds / 60);
    var hours = Math.floor(minutes / 60);
    if (hours) {
      return hours + " h " + (minutes % 60) + " min";
    }
    return minutes ? minutes + " min " + (seconds % 60) + " s" : seconds + " s";
  }

  /** Writes how long each running step has run by now. A browser's clock that
   * is behind the server's never shows less than nothing. */
  function count() {
    document.querySelectorAll("time[data-runs-since]").forEach(function (el) {
      var since = new Date(el.getAttribute("datetime")).getTime();
      el.textContent = words(Math.max(0, Math.floor((Date.now() - since) / 1000)));
    });
  }

  /**
   * The log: adds what is logged to its end, by passive reads of its own
   * (ParishKitSync.passive), and keeps the newest line in view. It lets go
   * of the end while the person has scrolled up or has text selected in it,
   * until they are back at the end or press Jump to latest.
   */
  function initLog() {
    var sync = window.ParishKitSync;
    var box = document.getElementById("runs-log");
    var lines = box.querySelector("[data-runs-after]");
    var whole = document.getElementById("runs-log-whole");
    var jump = document.getElementById("runs-log-jump");
    var line = document.getElementById("runs-log-line");
    var count = document.getElementById("runs-log-below");
    var most = Number(box.getAttribute("data-runs-most"));
    var following = true;
    var below = 0; // lines added since it let go
    var left = false; // there were too many, and none is asked for again
    var trouble = "";
    var seen = ""; // the sizes when the end was last shown

    /** Whether the end is in view, or nearly. */
    function atEnd() {
      return box.scrollHeight - box.scrollTop - box.clientHeight < 8;
    }

    /** The sizes that decide where the end is. */
    function sizes() {
      return [box.clientWidth, box.clientHeight, box.scrollHeight].join();
    }

    /** Whether the person has text of it selected, wherever that began. */
    function selecting() {
      var selection = window.getSelection();
      return !selection.isCollapsed && selection.getRangeAt(0).intersectsNode(box);
    }

    /** Says whether it follows, and how many lines are below. */
    function tell() {
      var words = following ? "Following the latest lines." : "Paused while you read.";
      sync.say(line, trouble || words, trouble ? "warn" : "");
      tellBelow();
    }

    /** Says how many lines are below. */
    function tellBelow() {
      var many = left ? "Many" : below;
      count.textContent = many ? many + (many === 1 ? " new line below." : " new lines below.") : "";
    }

    /** Shows the end, without the lines that are over the limit. */
    function showEnd() {
      while (lines.children.length > most) {
        lines.firstElementChild.remove();
      }
      box.scrollTop = box.scrollHeight;
      seen = sizes();
    }

    /** Follows the end, or lets go of it. */
    function follow(now) {
      following = now;
      sync.quiet(jump, now); // the line says why
      var ask = now && left;
      if (now) {
        below = 0;
        left = false;
        showEnd();
      }
      tell();
      if (ask) {
        again();
      }
    }

    /** Adds the lines of an answer. Returns whether there were any. */
    function add(html) {
      var answer = document.createElement("template");
      answer.innerHTML = html;
      var fresh = answer.content.querySelector("[data-runs-after]");
      if (whole.getAttribute("href") !== fresh.getAttribute("data-runs-whole")) {
        whole.setAttribute("href", fresh.getAttribute("data-runs-whole"));
      }
      lines.setAttribute("data-runs-busy", fresh.getAttribute("data-runs-busy"));
      var added = fresh.children.length;
      if (following && added && selecting()) {
        follow(false);
      }
      // No line is removed above what the person reads, so these would be
      // too many; or the answer, full, may have left some out.
      left = !following && added > 0 && (added >= most || lines.children.length + added > 3 * most);
      if (left) {
        tellBelow();
        return false;
      }
      lines.setAttribute("data-runs-after", fresh.getAttribute("data-runs-after"));
      if (!added) {
        return false;
      }
      var none = document.getElementById("runs-log-none");
      if (none) {
        none.remove();
      }
      sync.enhance(fresh);
      lines.append.apply(lines, Array.from(fresh.children));
      if (following) {
        showEnd();
      } else {
        below += added;
        tellBelow();
      }
      return true;
    }

    sync.quiet(jump, true); // here, or the line's words would be taken for its reason
    showEnd();
    /** Goes to the end again if it was there before the window was resized, a
     * phone turned or the text enlarged. Returns whether that was so. */
    function resized() {
      var moved = following && seen !== sizes();
      if (moved) {
        showEnd();
      }
      return moved;
    }
    var watch = new ResizeObserver(resized);
    watch.observe(box);
    watch.observe(lines);
    box.addEventListener("scroll", function () {
      // The browser scrolls it too as its size changes, and says so first.
      if (!resized() && atEnd() !== following) {
        follow(atEnd());
      }
    });
    jump.addEventListener("click", function () {
      if (!following) {
        window.getSelection().removeAllRanges();
        follow(true);
      }
    });
    var again = sync.passive({
      region: "runs-log",
      address: function () {
        return "?after=" + lines.getAttribute("data-runs-after");
      },
      answered: add,
      busy: function () {
        return lines.getAttribute("data-runs-busy") === "yes";
      },
      trouble: function (words) {
        trouble = words;
        tell();
      }
    });
  }

  /**
   * The past runs: a filter applies as it is changed, and the address is
   * that of what is shown, so that a reload shows the same. What is shown is
   * always what the filters say in the end, whichever answers come late.
   */
  function initPast(region) {
    var sync = window.ParishKitSync;
    var filters = document.getElementById("history-filters");
    var sent = ""; // the filters that were sent last
    var own = false; // whether the region's next change is their answer

    /** The filters as they are now. */
    function chosen() {
      return new URLSearchParams(new FormData(filters)).toString();
    }
    /** Sends them, unless they are out: then again once that has ended. */
    function apply() {
      if (!sync.hasReason(filters, "busy")) {
        sent = chosen();
        filters.requestSubmit();
      }
    }
    filters.addEventListener("change", apply);
    filters.addEventListener("parishkit:ended", function (event) {
      own = event.detail.swapped;
      // The same ones aren't sent again, or a failure would have no end.
      if (chosen() !== sent) {
        apply();
      }
    });
    new MutationObserver(function () {
      var query = region.querySelector("[data-runs-query]").getAttribute("data-runs-query");
      window.history.replaceState(window.history.state, "", window.location.pathname + (query ? "?" + query : ""));
      if (own) {
        own = false;
        return;
      }
      // Newer or Older. The filters may say something else: they changed
      // since it was pressed, or couldn't be applied.
      if (region.getBoundingClientRect().top < 0) {
        region.scrollIntoView();
      }
      var shown = new URLSearchParams(query);
      var differs = Array.from(new FormData(filters)).some(function (pair) {
        return pair[1] !== (shown.get(pair[0]) || "");
      });
      if (differs) {
        apply();
      }
    }).observe(region, { childList: true });
  }

  document.addEventListener("DOMContentLoaded", function () {
    var past = document.getElementById("history");
    if (past) {
      initPast(past);
    }
    if (document.getElementById("runs-log")) {
      initLog();
    }
    count();
  });
  document.addEventListener("parishkit:drawn", count);
  window.setInterval(count, 1000);
})();
