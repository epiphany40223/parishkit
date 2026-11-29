/*
 * Runs page prototype behaviour (#2436).
 *
 * Simulates what the portal does with real data: the live view polls the
 * run's progress about every 2 seconds and replaces the changed parts in
 * place (no reload, no Refresh button); polling pauses while the tab is
 * hidden and reads at once when it is shown; the log tail follows new lines
 * unless the reader scrolled up; Cancel asks first in a dialog that stays
 * open until Sync accepts or refuses the request, and once the run reports
 * Cancelled its Jobs rows and History row say so; Run now queues a run,
 * leaves that job's Run now unavailable with the reason in its row, and
 * reports the latest action on the status line under the Jobs table.
 *
 * Prototype only: "?cancel=refused" makes the first Cancel request fail,
 * to show a refusal on the dialog's status line.
 */
(function () {
  "use strict";

  var POLL_MS = 2000;
  var ICONS = "static/icons.svg#";
  // The run new Run now requests wait behind: the live run, then each run
  // queued here. Null once nothing is ahead (the live run was cancelled).
  var lastInLine = 1482;
  var BADGE = {
    running: '<span class="badge badge-info"><span class="spinner" aria-hidden="true"></span>Running</span>',
    cancelling: '<span class="badge badge-info"><span class="spinner" aria-hidden="true"></span>Cancelling…</span>',
    cancelled: '<span class="badge badge-neutral"><svg class="icon" aria-hidden="true"><use href="static/icons.svg#i-stop"/></svg>Cancelled</span>'
  };

  /** Sizes every progress bar from its aria-valuenow (CSP forbids inline styles). */
  function sizeBars() {
    document.querySelectorAll(".progress[aria-valuenow]").forEach(function (bar) {
      var max = Number(bar.getAttribute("aria-valuemax")) || 100;
      var now = Number(bar.getAttribute("aria-valuenow")) || 0;
      bar.firstElementChild.style.width = Math.min(100, (now / max) * 100) + "%";
    });
  }

  /** Formats a number of seconds as "2 min 41 s". */
  function duration(seconds) {
    var m = Math.floor(seconds / 60);
    var s = seconds % 60;
    return m ? m + " min " + s + " s" : s + " s";
  }

  /** True when an aria-disabled control should ignore a click. */
  function unavailable(button) {
    return button.getAttribute("aria-disabled") === "true";
  }

  /**
   * The live log tail. It follows new lines while the reader is at the
   * bottom; scrolling up pauses following, counts new lines and makes
   * Jump to latest available. The button never appears or moves.
   *
   * The live status line announces only the change between following and
   * paused. The running count of new lines sits beside it in a non-live
   * element, so it stays visible without being read out every poll.
   */
  function initTail(root) {
    var tail = root.querySelector("[data-tail]");
    var jump = root.querySelector("[data-tail-jump]");
    var status = root.querySelector("[data-tail-status]");
    var count = root.querySelector("[data-tail-count]");
    var following = true;
    var unseen = 0;

    /** True when the tail is scrolled to (or within a few pixels of) its end. */
    function atBottom() {
      return tail.scrollHeight - tail.scrollTop - tail.clientHeight < 8;
    }
    /** Shows the unannounced count of lines added while paused. */
    function showCount() {
      count.textContent = unseen ? unseen + (unseen === 1 ? " new line" : " new lines") + " below." : "";
    }
    /** Switches between following and paused; announces only that switch. */
    function setFollowing(value) {
      following = value;
      if (following) {
        unseen = 0;
        jump.setAttribute("aria-disabled", "true");
        status.textContent = "Following the latest lines.";
      } else {
        jump.removeAttribute("aria-disabled");
        status.textContent = "Paused while you read earlier lines.";
      }
      showCount();
    }
    tail.scrollTop = tail.scrollHeight;
    tail.addEventListener("scroll", function () {
      if (atBottom() !== following) {
        setFollowing(atBottom());
      }
    });
    jump.addEventListener("click", function () {
      if (unavailable(jump)) {
        return;
      }
      tail.scrollTop = tail.scrollHeight;
      setFollowing(true);
    });

    return {
      /** Adds one line, keeps the latest 200, and follows if following. */
      add: function (time, level, message) {
        var icon = { Info: "i-info", Warning: "i-warning", Error: "i-error", Debug: "i-dot" }[level];
        var line = document.createElement("p");
        line.className = "runs-line";
        line.innerHTML = "<time></time><span class=\"runs-level runs-level-" + level.toLowerCase() +
          "\"><svg class=\"icon\" aria-hidden=\"true\"><use href=\"static/icons.svg#" + icon +
          "\"/></svg>" + level + "</span><span></span>";
        line.firstChild.textContent = time;
        line.lastChild.textContent = message;
        tail.appendChild(line);
        while (tail.children.length > 200) {
          tail.removeChild(tail.firstChild);
        }
        if (following) {
          tail.scrollTop = tail.scrollHeight;
        } else {
          unseen += 1;
          showCount();
        }
      }
    };
  }

  /**
   * The run ended as Cancelled: each Jobs row still pointing at it (one
   * Run now hasn't queued since) shows Cancelled, and its Run now becomes
   * available again, described by the shared status line like the other
   * available Run now buttons. The emptied reason line keeps the height
   * it had (it may have wrapped), so the rows do not move. A job that ran
   * gets its duration.
   */
  function releaseJobs(run, ranFor) {
    document.querySelectorAll('.runs-jobs [data-in-run="' + run + '"]').forEach(function (reason) {
      var row = reason.closest("tr");
      var button = row.querySelector("[data-run-now]");
      var ran = row.querySelector("[data-job-duration]");
      reason.previousElementSibling.outerHTML = BADGE.cancelled;
      reason.style.minHeight = reason.getBoundingClientRect().height + "px";
      reason.textContent = "";
      reason.removeAttribute("id");
      reason.removeAttribute("data-in-run");
      if (ran) {
        ran.textContent = ranFor;
      }
      button.removeAttribute("aria-disabled");
      button.setAttribute("aria-describedby", "jobs-status");
    });
  }

  /** Runs the simulated live view of run 1482 and its Cancel flow. */
  function initLiveRun(root) {
    var tail = initTail(root);
    var step = root.querySelector("[data-step-live]");
    var queued = root.querySelector("[data-step-queued]");
    var bar = step.querySelector("[data-step-progress]");
    var cancel = root.querySelector("[data-cancel-open]");
    var dialog = document.getElementById("cancel-dialog");
    var keep = dialog.querySelector("[data-dialog-close]");
    var confirm = dialog.querySelector("[data-cancel-confirm]");
    var dialogStatus = dialog.querySelector("[data-cancel-status]");
    var refuseNext = /[?&]cancel=refused(&|$)/.test(window.location.search);
    var status = document.getElementById("live-status");
    var runElapsed = 161;
    var stepElapsed = 84;
    var done = 38;
    var added = 14;
    var removed = 3;
    var clock = new Date(2026, 10, 29, 13, 2, 45);
    var lastRead = Date.now();
    // Polls left until a cancelled run reports Cancelled; 0 while running.
    var stopping = 0;
    var ended = false;
    var groups = ["lectors-ldr", "liturgy", "men-of-faith", "music", "nursery", "rcia-team",
      "sacristans", "social-justice", "stewardship", "ushers", "welcome", "youth-ministry"];
    var timer;

    /** The simulated clock as "1:02:45 PM". */
    function time() {
      return clock.toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit", second: "2-digit" });
    }
    /**
     * One poll: advances the clock by the real time since the last read
     * (so a read after a hidden spell catches up), then the step's figures
     * and the log tail. While a cancel is stopping the run, the poll only
     * moves the clock until the run reports Cancelled.
     */
    function tick() {
      var seconds = Math.max(1, Math.round((Date.now() - lastRead) / 1000));
      lastRead = Date.now();
      runElapsed += seconds;
      stepElapsed += seconds;
      clock = new Date(clock.getTime() + seconds * 1000);
      if (stopping) {
        stopping -= 1;
        if (!stopping) {
          showCancelled();
        }
        return;
      }
      root.querySelector("[data-run-elapsed]").textContent = duration(runElapsed);
      step.querySelector("[data-step-elapsed]").textContent = duration(stepElapsed);
      step.querySelector("[data-step-rss]").textContent = (140 + Math.round(Math.random() * 18)) + " MB";
      step.querySelector("[data-step-cpu]").textContent = (22 + Math.round(Math.random() * 30)) + "%";
      if (done < 102) {
        var more = Math.min(102 - done, 2 + Math.round(Math.random() * 2));
        var group = groups[done % groups.length] + "@stexample.org";
        var add = Math.round(Math.random() * 3);
        done += more;
        added += add;
        bar.setAttribute("aria-valuenow", String(done));
        bar.setAttribute("aria-valuetext", done + " of 102 groups");
        step.querySelector("[data-step-count]").textContent = done + " of 102 groups";
        step.querySelector("[data-step-counts]").textContent = added + " added, " + removed + " removed";
        sizeBars();
        tail.add(time(), add ? "Info" : "Debug", add ? group + ": added " + add + ", removed 0" : group + ": no changes");
        if (done === 102) {
          step.querySelector("[data-step-phase]").textContent = "Writing the summary";
        }
      }
    }

    /**
     * Starts polling, after an immediate read when asked to catch up. That
     * read can finish a cancellation (showCancelled sets ended and stops
     * polling), so ended is checked again before scheduling more reads.
     */
    function startPolling(readNow) {
      if (ended || timer || document.hidden) {
        return;
      }
      if (readNow) {
        tick();
        if (ended) {
          return;
        }
      }
      timer = window.setInterval(tick, POLL_MS);
    }
    /** Stops polling until startPolling is called again. */
    function stopPolling() {
      window.clearInterval(timer);
      timer = null;
    }
    // Reads pause while the tab is hidden (UI-R-012) and resume with a read.
    document.addEventListener("visibilitychange", function () {
      if (document.hidden) {
        stopPolling();
      } else {
        startPolling(true);
      }
    });
    startPolling(false);

    /**
     * Marks the dialog's buttons as waiting for Sync (or ready again). While
     * the request is out, Cancel run is busy and Keep running is unavailable,
     * with the reason on the dialog's reserved status line.
     */
    function setWaiting(waiting) {
      if (waiting) {
        confirm.setAttribute("aria-busy", "true");
        confirm.setAttribute("aria-disabled", "true");
        confirm.innerHTML = '<span class="spinner" aria-hidden="true"></span>Cancel run';
        keep.setAttribute("aria-disabled", "true");
        keep.setAttribute("aria-describedby", dialogStatus.id);
        dialogStatus.classList.remove("is-error");
        dialogStatus.textContent = "Waiting for Sync. A sent cancel can't be taken back.";
      } else {
        confirm.removeAttribute("aria-busy");
        confirm.removeAttribute("aria-disabled");
        confirm.textContent = "Cancel run";
        keep.removeAttribute("aria-disabled");
        keep.removeAttribute("aria-describedby");
      }
    }

    /**
     * After Sync accepts: the live view shows Cancelling… at once; the
     * second poll after that reports Cancelled (see tick).
     */
    function showCancelling() {
      stopping = 2;
      cancel.setAttribute("aria-busy", "true");
      cancel.setAttribute("aria-disabled", "true");
      cancel.innerHTML = '<span class="spinner" aria-hidden="true"></span>Cancel run';
      root.querySelector("[data-run-state]").innerHTML = BADGE.cancelling;
      step.querySelector("[data-step-state]").innerHTML = BADGE.cancelling;
      status.textContent = "Cancelling…";
      tail.add(time(), "Info", "Pat Rivera asked to cancel run 1482");
    }

    /**
     * A poll found the run stopped: shows Cancelled in the live view, the
     * Jobs table and History, and stops polling for good. Focus stays put.
     */
    function showCancelled() {
      ended = true;
      stopPolling();
      cancel.removeAttribute("aria-busy");
      cancel.innerHTML = '<svg class="icon" aria-hidden="true"><use href="' + ICONS + 'i-stop"/></svg>Cancel run';
      root.querySelector("[data-run-state]").innerHTML = BADGE.cancelled;
      step.querySelector("[data-step-state]").innerHTML = BADGE.cancelled;
      step.querySelector("[data-step-phase]").textContent =
        "Stopped at " + done + " of 102 groups. Changes already made in Google stay.";
      queued.querySelector("[data-step-state]").innerHTML = BADGE.cancelled;
      queued.querySelector("[data-step-phase]").textContent = "Not started.";
      status.textContent = "Cancelled at " + time() + ". This run has ended.";
      tail.add(time(), "Info", "Google Groups sync stopped after " + duration(stepElapsed) + " (cancelled by Pat Rivera)");
      releaseJobs(1482, duration(stepElapsed));
      document.querySelectorAll('[data-run-outcome="1482"]').forEach(function (cell) {
        cell.innerHTML = BADGE.cancelled;
      });
      document.querySelectorAll('[data-run-duration="1482"]').forEach(function (cell) {
        cell.textContent = duration(runElapsed);
      });
      if (lastInLine === 1482) {
        lastInLine = null;
      }
    }

    cancel.addEventListener("click", function () {
      if (!unavailable(cancel)) {
        dialogStatus.classList.remove("is-error");
        dialogStatus.textContent = "";
        dialog.showModal();
      }
    });
    keep.addEventListener("click", function () {
      if (!unavailable(keep)) {
        dialog.close();
      }
    });
    // Escape fires "cancel"; while the request is out the dialog stays open.
    dialog.addEventListener("cancel", function (event) {
      if (unavailable(confirm)) {
        event.preventDefault();
      }
    });
    // Stop the key too: Chrome ignores a cancelled "cancel" on a second
    // Escape with no click in between.
    dialog.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && unavailable(confirm)) {
        event.preventDefault();
      }
    });
    // However the dialog closes, focus returns to Cancel run.
    dialog.addEventListener("close", function () {
      cancel.focus();
    });
    confirm.addEventListener("click", function () {
      if (unavailable(confirm)) {
        return;
      }
      setWaiting(true);
      window.setTimeout(function () {
        setWaiting(false);
        if (refuseNext) {
          // A refusal keeps the dialog open with the reason on its line.
          refuseNext = false;
          dialogStatus.classList.add("is-error");
          dialogStatus.innerHTML = '<svg class="icon" aria-hidden="true"><use href="' + ICONS +
            'i-error"/></svg>Not cancelled: Sync didn\'t answer. Try again.';
          confirm.focus();
          return;
        }
        dialogStatus.textContent = "";
        dialog.close();
        showCancelling();
      }, 800);
    });
  }

  /**
   * Run now: busy while the request is out. Once the job is queued, that
   * row shows Queued with a reason that stays accurate however the runs
   * ahead of it end ("Queued as run 1483."), and its Run now stays
   * unavailable, described by that reason. The shared status line under
   * the table only reports the latest action.
   */
  function initRunNow() {
    var status = document.getElementById("jobs-status");
    var next = 1483;
    document.querySelectorAll("[data-run-now]").forEach(function (button) {
      button.addEventListener("click", function () {
        if (unavailable(button)) {
          return;
        }
        var job = button.querySelector(".visually-hidden").textContent.replace(/^: /, "");
        var label = button.innerHTML;
        button.setAttribute("aria-busy", "true");
        button.setAttribute("aria-disabled", "true");
        button.innerHTML = '<span class="spinner" aria-hidden="true"></span>' + label;
        status.textContent = "Starting " + job + "…";
        window.setTimeout(function () {
          var run = next;
          var reasonId = "run-now-reason-" + run;
          next += 1;
          button.removeAttribute("aria-busy");
          button.innerHTML = label;
          button.closest("tr").cells[1].innerHTML = '<span class="badge badge-neutral"><svg class="icon" aria-hidden="true"><use href="' +
            ICONS + 'i-clock"/></svg>Queued</span><span class="cell-sub" id="' + reasonId + '">Queued as run ' + run + ".</span>";
          button.setAttribute("aria-describedby", reasonId);
          status.textContent = job + " is queued as run " + run + ". " +
            (lastInLine ? "It starts when run " + lastInLine + " finishes." : "It starts in a moment.");
          lastInLine = run;
          button.focus();
        }, 900);
      });
    });
  }

  sizeBars();
  initRunNow();
  document.querySelectorAll("[data-live-run]").forEach(initLiveRun);
})();
