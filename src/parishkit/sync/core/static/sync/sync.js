/*
 * ParishKit Sync page behaviour shared by every page (#2436, #2212).
 *
 * - The Appearance switch and the sign-in button's working state.
 * - The in-place helper of docs/specs/sync/ui/spec.md, "The in-place
 *   helper": controls marked data-inplace act without leaving the page
 *   (UI-R-010), controls are unavailable with a reason while an update
 *   installs (UI-R-013), and a session that ended is reported in place
 *   without losing edits.
 * - Regions that update themselves (data-poll; UI-R-012, #2460), and the
 *   same passive reads for a page script (ParishKitSync.passive).
 * - Show/Hide on secret fields (data-secret-toggle) and the credential
 *   page's Reveal (data-reveal-secret), which clears a revealed value
 *   when the page is left and after a timeout.
 * - Native dialogs opened by a button (data-dialog-open) or by the
 *   server's answer (data-dialog-show), times shown in the browser's time
 *   zone (data-local-time, UI-R-018), progress bars sized from their aria
 *   values, and the control a page asks to focus on load
 *   (data-initial-focus).
 *
 * The navigation drawer below 60rem is the family's shared shell.js
 * (UI-R-007; docs/specs/ui-conventions/spec.md, "The shell"), which the
 * pages load before this file.
 *
 * No dependencies and no build step (UI-S-002). Pages carry no inline
 * script (UI-S-001): the values this file needs (the icon sprite's address,
 * the sign-in address) travel as data attributes on <body>.
 *
 * The server side of the helper is parishkit.sync.inplace. The contract:
 *   request  X-ParishKit-Inplace: 1     on every submission the helper sends;
 *            X-ParishKit-Region: <id>   the region the control updates;
 *            X-ParishKit-Read: passive  on the state re-check and on a
 *                                       data-poll region's reads (GET),
 *                                       never on a POST (UI-S-003);
 *            X-ParishKit-Account: mark  on every POST, the page's own mark:
 *                                       the server refuses it, doing
 *                                       nothing, for another account;
 *   response X-ParishKit-Region: <id>   echoed when the body is that
 *                                       region's HTML, which replaces the
 *                                       region's content;
 *            X-ParishKit-Account: mark  whose session the answer was made
 *                                       for, compared with the page's own
 *                                       mark before anything is done with
 *                                       it (``send``);
 *            X-ParishKit-Status: text   optional words for the control's
 *                                       status line, percent-encoded by
 *                                       the server (headers carry only
 *                                       Latin-1), decoded here;
 *            application/json           a refusal: {"error": code,
 *                                       "message": text}; 401 signed_out
 *                                       ends the page's reads.
 */
(function () {
  "use strict";

  /**
   * Wires the Appearance radio group: Light, Dark or Device. The choice is
   * the signed-in administrator's preference: it applies at once, then is
   * saved to the account in place (the form's action, CSRF token included),
   * so it follows them to every computer (UI-V-002, UI-V-003). One save is
   * in flight at a time (UI-R-010): a choice made while saving waits, and
   * only the latest one is sent when the current save settles. A failed
   * save puts the last saved choice back and says so on the group's status
   * line, unless a newer choice is already waiting to be sent. Without a
   * form action the choice lasts for this page only.
   *
   * The save follows the in-place helper's session rules: it carries the
   * in-place marker, so refusals arrive as JSON; after the session ended it
   * asks for a fresh token first and sends nothing while still signed out;
   * a 403 "out of date" (the token went stale because someone signed in
   * again in another tab) refreshes the token and sends once more, never
   * twice; a 401 ends the session on the page.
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
    /**
     * Saves one choice, then, once it settles, sends the choice that was
     * made meanwhile (if it differs from what is now saved) or reports.
     */
    /** One POST of ``value`` with the form's current token. */
    function attempt(value) {
      var body = new FormData(form);
      body.set("appearance", value);
      var headers = {};
      headers[INPLACE_HEADER] = "1";
      // redirect: "manual" so any redirect is a failure (an opaque
      // response, not 204) instead of a followed 200; the endpoint answers
      // a real save with 204.
      return send(form.getAttribute("action"), { method: "POST", body: body, headers: headers, credentials: "same-origin", redirect: "manual" });
    }
    /** Resolves to whether ``response`` is a saved choice. */
    function saved_(response) {
      return response.status === 204;
    }
    function save(value) {
      saving = true;
      say(status, "Saving…", "working");
      var first = ended
        ? refreshCsrf().then(function (ok) { return ok ? attempt(value) : null; })
        : attempt(value);
      // Resolves to "saved", "ended" (the session is over: nothing was or
      // could be saved) or "failed".
      first
        .then(function (response) {
          if (!response) {
            return "ended"; // still signed out, or signed in differently
          }
          if (saved_(response)) {
            return "saved";
          }
          return jsonOf(response).then(function (data) {
            if (response.status === 401 && data && data.error === "signed_out") {
              sessionEnded();
              return "ended";
            }
            if (response.status === 403 && data && data.error === "out_of_date") {
              return refreshCsrf().then(function (refreshed) {
                if (!refreshed) {
                  return ended ? "ended" : "failed";
                }
                return attempt(value).then(function (again) {
                  return !again ? "ended" : saved_(again) ? "saved" : "failed";
                });
              });
            }
            return "failed";
          });
        })
        .catch(function () {
          return "failed";
        })
        .then(function (outcome) {
          saving = false;
          var ok = outcome === "saved";
          if (ok) {
            saved = value;
          }
          var next = waiting;
          waiting = null;
          if (next !== null && next !== saved) {
            save(next);
          } else if (ok || next !== null) {
            say(status, "Saved.");
          } else {
            // Nothing newer was chosen, so the page goes back to the
            // choice the account still holds, and the line says why
            // (UI-V-003): the session ended, or something else went wrong.
            apply(saved);
            if (outcome === "ended") {
              say(status, otherAccount ? OTHER_ACCOUNT_SAVE : "Not saved: your session ended. " + NAMES[saved] + " is back; sign in again in the new tab, then choose again.", "error");
            } else {
              say(status, "Couldn't save " + NAMES[value] + ", so " + NAMES[saved] + " is back. Try again.", "error");
            }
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
   * The sign-in button's working state (Sync UI spec, "Sign-in": signing
   * in, with the button working; UI-R-023). The form is an ordinary POST
   * that leaves for the provider, so there is nothing to report: once
   * pressed, the button shows the spinner and its data-working words until
   * the page is left, and a second press sends nothing. Coming back from the
   * provider through the back/forward cache restores the button.
   */
  function initSignIn() {
    var form = document.querySelector("form[data-signin]");
    var button = form && form.querySelector("button[type=submit]");
    if (!button) {
      return;
    }
    var label = button.textContent;
    form.addEventListener("submit", function (event) {
      if (button.getAttribute("aria-busy") === "true") {
        event.preventDefault();
        return;
      }
      button.setAttribute("aria-busy", "true");
      button.textContent = "";
      var spinner = document.createElement("span");
      spinner.className = "spinner";
      spinner.setAttribute("aria-hidden", "true");
      button.appendChild(spinner);
      button.appendChild(document.createTextNode(button.getAttribute("data-working") || "Signing in…"));
    });
    window.addEventListener("pageshow", function (event) {
      if (event.persisted) {
        button.removeAttribute("aria-busy");
        button.textContent = label;
      }
    });
  }

  /**
   * A native POST form marked data-fresh-csrf (Sign out) submits with a
   * token for the session the browser has now. Signing in again in another
   * tab rotates the CSRF secret, so the token rendered into this page would
   * be refused and Sign out would leave the person signed in. That must
   * work whoever is signed in by now, so unlike every other form this one
   * takes another account's token too (``refreshCsrf``). When the form is
   * submitted, the token is refreshed (the same shared refresh the
   * in-place helper uses) and the form then submits natively, once; a
   * refresh that fails (no session any more) still submits, and the server
   * lands on the sign-in page. form.submit() fires no submit event, so this
   * cannot loop.
   */
  function initFreshTokenForms() {
    document.querySelectorAll("form[data-fresh-csrf]").forEach(function (form) {
      form.addEventListener("submit", function (event) {
        if (event.defaultPrevented || !document.body.getAttribute("data-csrf-url")) {
          return;
        }
        event.preventDefault();
        refreshCsrf().then(function () {
          form.submit();
        });
      });
    });
  }

  /* ---- The in-place helper ------------------------------------------- */

  var INPLACE_HEADER = "X-ParishKit-Inplace";
  var REGION_HEADER = "X-ParishKit-Region";
  var READ_HEADER = "X-ParishKit-Read";
  var ACCOUNT_HEADER = "X-ParishKit-Account";
  var STATUS_HEADER = "X-ParishKit-Status";
  // How long a save may take before its status line says so (spec: 5 s).
  var STILL_SAVING_MS = 5000;

  // Words for a refusal the server states only by code; a "message" in
  // the server's answer wins over these.
  var REFUSALS = {
    out_of_date: "This page is out of date. Reload the page, then try again.",
    setup_unfinished: "Setup isn't finished. Finish setup, then try again.",
    not_found: "This no longer exists; someone may have deleted it.",
    maintenance: "Changes are paused while Sync is being updated or repaired."
  };
  var NO_ANSWER = "The server didn't answer. Check the page, then try again in a moment.";
  // A request still out when the page came back from the back/forward
  // cache: its answer will never be shown (``lose``).
  var LOST = "This didn't finish while you were away. Check the page, then try again.";
  var UNEXPECTED = "Sync couldn't finish this. Reload the page, then try again.";
  var SESSION_ENDED_SAVE = "Not saved: your session ended. Sign in again in the new tab, then select Save.";
  var SIGN_IN_FIRST = "Not saved: sign in again first.";
  // The browser is signed in as another person, or as the same one with a
  // new account or after the site's key changed: true of each.
  var OTHER_ACCOUNT = "You are signed in differently now. Reload this page.";
  var OTHER_ACCOUNT_SAVE = "Not saved: you are signed in differently now. Reload this page.";
  // The same outcome inside an open dialog, around its own sign-in link.
  var DIALOG_SESSION_ENDED = "Not saved: your session ended.";
  var DIALOG_THEN_SAVE = ", then select Save.";

  // Why a control or form is unavailable (UI-R-013), as tokens in its
  // data-unavailable attribute, highest priority first: "busy" (its request
  // is out), "maintenance" (an update installs), "held" (another request
  // on the page is out whose answer this one's would undo), "choosing" (a
  // picker's panel is open; picker.js), "reload" (the
  // page shows what is no longer stored, until it is reloaded) and
  // "prerequisite" (the server rendered it unavailable with a reason of
  // its own). The last four take their words from the control's
  // data-reason-<reason>. Each is added and removed on its own;
  // recompute() derives what the page shows.
  // "wait": another change on the page is out (a module page's request
  // queue, module-requests.js), with WAIT's words unless the control has
  // its own data-reason-wait. "asking": a request that changes nothing (a
  // picker's) has been out for a second, with ASKING's words. "quiet", the
  // lowest, has no words and no line: another control says why (``quiet``).
  var REASONS = ["busy", "maintenance", "held", "choosing", "wait", "reload", "prerequisite", "asking", "quiet"];
  var WAIT = "Wait for the current change to finish.";
  var ASKING = "Wait for Sync to answer.";
  // The reasons that come and go around an outcome without replacing it.
  var AROUND = ["wait", "asking", "quiet"];

  // The maintenance watch: while the page shows an update installing, the
  // state is re-read passively every 10 s, backing off to 30 s, until it
  // ends or the session ends.
  var WATCH_FAST_MS = 10000;
  var WATCH_SLOW_MS = 30000;
  var watchTimer = null;
  var watchDelay = WATCH_FAST_MS;

  var ended = false; // True once a request learned the session ended.
  var otherAccount = false; // True while ended since signed in differently (``send``).
  var sends = 0; // how many requests ``send`` sent
  var ownAnswered = 0; // the latest of them answered for the page's own account
  var inflight = []; // each in-place request out: the function that ends it (``lose``)
  var LINE_ID = "unavailable-reason-";
  var lineCounter = 0;
  // Each control's made reason line (``ensureLine``), kept here rather
  // than only in the aria-describedby id that names it: that description
  // goes when the control's last reason does (``describe``), and the line
  // must still be found then to clear it, and again to reuse it
  // (UI-R-011).
  var invented = new WeakMap();

  /** Returns a sprite icon: <svg class="icon"><use href="icons.svg#i-name">. */
  function icon(name) {
    var svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("class", "icon");
    svg.setAttribute("aria-hidden", "true");
    var use = document.createElementNS("http://www.w3.org/2000/svg", "use");
    use.setAttribute("href", (document.body.getAttribute("data-icons") || "") + "#i-" + name);
    svg.appendChild(use);
    return svg;
  }

  /* ---- Status lines (UI-R-010, UI-R-013, UI-R-022) ---------------------- */

  /*
   * A status line shows two things, each with one owner: the reason its
   * controls are unavailable (their reason sets, below) and the last
   * outcome said on it (``say``: an action's result, a working state).
   * The outcome is stored on the line itself (data-outcome, and its kind
   * in data-outcome-kind) and ``render`` alone draws the line from both,
   * whenever either changes: the outcome, then the highest reason's words
   * after it. So a reason that comes and goes never erases an outcome, and
   * no script copies drawn words around. A line whose reasons a page
   * script says itself is marked data-reason-owner: what the script says
   * there (through ``say``) is drawn as the line's reason, and its
   * controls' own reasons only make them unavailable. Scripts outside
   * this file write a line only through ``say`` (window.ParishKitSync.say),
   * never its textContent.
   *
   * Every line has one shape, two parts, both in its markup from the
   * start (data-line-parts; ``partOf``; ``makeLine`` for a line sync.js
   * makes): the outcome part, the polite live region (role="status"),
   * and the reason part, which is not live. An outcome is news,
   * announced; a reason is a description, read when its control is
   * reached (UI-R-013), never announced. The line itself is not live, and
   * the icon or spinner is the line's own, beside both. A line without
   * its parts is never drawn: ``draw`` says so on the console, which the
   * browser tests fail on, as it does for reason words that would land
   * in a live region (``render``). A request's working words are its
   * news, drawn as its outcome.
   *
   * A control is described by exactly the words that say why it is
   * unavailable now (``describe``): its line's outcome part while the
   * line shows a request's working words, its reason part while it shows
   * another reason's, and nothing at all while it is available or the
   * part is empty.
   */

  // Where a line's reason words may never be: in a live region.
  var LIVE = '[role="status"], [aria-live]:not([aria-live="off"])';

  /** A line's part, "outcome" or "reason", or null when it has none. */
  function partOf(line, which) {
    return line.hasAttribute("data-line-parts") ? line.querySelector('[data-line-part="' + which + '"]') : null;
  }

  /** The line ``el`` is: itself, or the line whose part it is. */
  function lineFor(el) {
    return el && el.hasAttribute && el.hasAttribute("data-line-part") ? el.closest("[data-line-parts]") : el;
  }

  /** The ids of a line's two parts (none for a missing line). */
  function partIds(line) {
    return line ? [line.id + "-outcome", line.id + "-reason"] : [];
  }

  /**
   * A new status line in the one shape (see above): a <p> with ``id``,
   * its outcome part (the live region) and its reason part, empty.
   */
  function makeLine(id) {
    var line = document.createElement("p");
    line.className = "status-line";
    line.id = id;
    line.setAttribute("data-line-parts", "");
    var words = document.createElement("span");
    words.className = "status-words";
    [["outcome", true], ["reason", false]].forEach(function (pair) {
      var part = document.createElement("span");
      part.id = id + "-" + pair[0];
      part.setAttribute("data-line-part", pair[0]);
      if (pair[1]) {
        part.setAttribute("role", "status");
      }
      words.appendChild(part);
    });
    line.appendChild(words);
    return line;
  }

  /** The icon or spinner for a kind (UI-R-022, UI-R-023), or null. */
  function markOf(kind) {
    if (kind === "working") {
      var spinner = document.createElement("span");
      spinner.className = "spinner";
      spinner.setAttribute("aria-hidden", "true");
      return spinner;
    }
    var name = { ok: "ok", warn: "warning", error: "error", signin: "error", lock: "lock" }[kind];
    return name ? icon(name) : null;
  }

  /**
   * Fills ``el`` with words: plain text, or, for "signin" (the
   * session-ended outcome inside an open dialog), the words around the
   * sign-in link (saySignInHere).
   */
  function fill(el, text, kind) {
    el.textContent = "";
    if (kind !== "signin") {
      el.appendChild(document.createTextNode(text));
      return;
    }
    var words = document.createElement("span");
    words.appendChild(document.createTextNode(DIALOG_SESSION_ENDED + " "));
    words.appendChild(signInLink());
    words.appendChild(document.createTextNode(DIALOG_THEN_SAVE));
    el.appendChild(words);
  }

  /**
   * Fills a line's part unless it already shows exactly that (as drawn
   * here last, or as the server drew it), so a live region doesn't
   * announce the same words again.
   */
  function fillOnce(el, text, kind) {
    var key = kind + "\u0000" + text;
    if (el.pkDrawn === key && el.textContent === el.pkDrawnText) {
      return;
    }
    if (el.pkDrawn === undefined && kind !== "signin" && !el.firstElementChild && el.textContent === text) {
      el.pkDrawn = key; // the server's words, already these
      el.pkDrawnText = text;
      return;
    }
    fill(el, text, kind);
    el.pkDrawn = key;
    el.pkDrawnText = el.textContent;
  }

  /**
   * Puts the icon or spinner for ``kind`` before a line's parts, unless
   * the one it has is already that kind's: a spinner made again would
   * start its turn again, and an icon would be drawn twice for nothing.
   */
  function markLine(line, kind) {
    var key = kind === "signin" ? "error" : kind || "";
    var marks = Array.prototype.filter.call(line.children, function (child) {
      return child.matches(".icon, .spinner");
    });
    if (line.pkMarkKind === key && marks.length === (line.pkMark ? 1 : 0) &&
        (!line.pkMark || marks[0] === line.pkMark)) {
      return;
    }
    marks.forEach(function (child) {
      child.remove();
    });
    line.pkMark = markOf(key);
    line.pkMarkKind = key;
    if (line.pkMark) {
      line.insertBefore(line.pkMark, line.firstChild);
    }
  }

  /**
   * Draws a line's words (``lineParts``): the outcome in its outcome
   * part, the reason's words in its reason part (after a space when both
   * have words), the family spinner while working or the outcome's icon
   * otherwise before both (UI-R-022, UI-R-023), the colour class
   * following the kind. Each part, and the mark, is drawn only when its
   * own words or kind change, so a reason coming or going never makes the
   * outcome be announced again. A line without its two parts is a bug in
   * the page's markup: nothing is drawn, and the console says so. The
   * only code that changes a status line's content.
   */
  function draw(line, parts) {
    var said = partOf(line, "outcome");
    var why = partOf(line, "reason");
    if (!said || !why) {
      console.error("ParishKitSync: a status line without its two parts: " +
        (line.id || line.outerHTML.slice(0, 120)) + " (draw it with data-line-parts, as makeLine does)");
      return;
    }
    line.classList.remove("status-ok", "status-warn", "status-error");
    var colour = { ok: "status-ok", warn: "status-warn", error: "status-error", signin: "status-error" }[parts.kind];
    if (colour) {
      line.classList.add(colour);
    }
    fillOnce(said, parts.said, parts.kind === "signin" ? "signin" : "");
    fillOnce(why, parts.said && parts.why ? " " + parts.why : parts.why, "");
    markLine(line, parts.kind);
  }

  /** The kind a drawn line shows, from its classes (an outcome the server drew). */
  function drawnKind(line) {
    return line.classList.contains("status-error") ? "error" :
      line.classList.contains("status-warn") ? "warn" :
        line.classList.contains("status-ok") ? "ok" : "";
  }

  /**
   * A line's last outcome, {text, kind}. A line no script has said
   * anything on yet keeps what the server drew in its outcome part as its
   * outcome (what the server drew in its reason part is a reason's); a
   * line with a hint (``hint``) has none. ``line`` may be one of a
   * line's parts.
   */
  function outcomeOf(line) {
    line = lineFor(line);
    if (!line.hasAttribute("data-outcome") && line.hasAttribute("data-hint")) {
      line.setAttribute("data-outcome", "");
      line.setAttribute("data-outcome-kind", "");
    } else if (!line.hasAttribute("data-outcome")) {
      var said = partOf(line, "outcome");
      line.setAttribute("data-outcome", said ? said.textContent.trim() : "");
      line.setAttribute("data-outcome-kind", said ? drawnKind(line) : "");
    }
    return { text: line.getAttribute("data-outcome"), kind: line.getAttribute("data-outcome-kind") || "" };
  }

  /**
   * Says an outcome on a status line (its words and kind: "working",
   * "ok", "warn", "error", "lock" or none), replacing the last; "" clears
   * it. The line is drawn again with its controls' reason after it
   * (``render``). A missing line is ignored, so a control without one
   * still works; one of a line's parts stands for the line.
   */
  function say(line, text, kind) {
    line = lineFor(line);
    if (!line) {
      return;
    }
    line.setAttribute("data-outcome", text || "");
    line.setAttribute("data-outcome-kind", (text || kind === "signin") && kind ? kind : "");
    line.pkSaid = true; // a script's words, not the server's (``keepOutcomes``)
    render(line);
  }

  /**
   * Sets a line's hint (its words and kind, "warn" or none; "" removes
   * it): what the line says about its controls as they are now when it
   * has nothing else to say, no outcome and no reason's words. A hint is
   * no outcome: setting it replaces nothing said (an outcome stays until
   * the next one, or a change of the reason shown), and it is never moved
   * or cleared with one. Drawn only on a line with nothing else, it never
   * makes the line longer than its outcome, so nothing below it moves.
   * Settings' provider form says this way whether Save signs everyone
   * out; a field's help line (the Logs page's From) declares its hint in
   * the page (data-hint), its reason's words replacing it while the field
   * is unavailable.
   */
  function hint(line, text, kind) {
    line = lineFor(line);
    if (!line) {
      return;
    }
    outcomeOf(line); // what the line drew before stays its outcome
    line.setAttribute("data-hint", text || "");
    line.setAttribute("data-hint-kind", text && kind ? kind : "");
    render(line);
  }

  /** Moves the outcome said on ``from`` to ``to`` (words and kind); ``from`` keeps none. */
  function moveOutcome(from, to) {
    if (!from || !to) {
      return;
    }
    var outcome = outcomeOf(from);
    say(from, "");
    say(to, outcome.text, outcome.kind);
  }

  /** The words for a reason's kind: an update's lock, or a request working. */
  function reasonKind(reason) {
    return reason === "busy" ? "working" : reason === "maintenance" ? "lock" : "";
  }

  /**
   * The other line that says ``control``'s reason already, or null: the one
   * it names (data-reason-also), while that shows the very words its own
   * line would. So two controls side by side that wait for the same thing
   * say it once in view: its own line leaves the words out (``reasonOn``)
   * and keeps its room, and the control is described by the other's.
   */
  function alsoSaidOn(control) {
    var line = lineFor(document.getElementById(control.getAttribute("data-reason-also") || ""));
    var top = line && topReason(reasonsOf(control));
    var words = top && top !== "busy" ? reasonText(control, top) : "";
    return words && lineParts(line).why === words ? line : null;
  }

  /**
   * The highest reason among the controls whose reason line ``line`` is
   * (REASONS order), as {reason, words}, the words of the first such
   * control that has them; or null. One that another line says
   * (``alsoSaidOn``) isn't among them.
   */
  function reasonOn(line) {
    var best = null;
    document.querySelectorAll("[data-unavailable]").forEach(function (el) {
      if (el.tagName === "FORM" || reasonLineOf(el) !== line || alsoSaidOn(el)) {
        return;
      }
      var top = topReason(reasonsOf(el));
      var words = reasonText(el, top);
      if (!best || REASONS.indexOf(top) < REASONS.indexOf(best.reason) || (top === best.reason && !best.words && words)) {
        best = { reason: top, words: words };
      }
    });
    return best;
  }

  /**
   * What ``line`` shows, as {said, why, kind, busy}: ``said`` its
   * outcome, or its working words while its request is out ("busy",
   * which replace the outcome; ``busy`` is then true), or its hint
   * (``hint``) when it has neither an outcome nor a reason's words;
   * ``why`` its controls' highest other reason's words; ``kind`` the
   * outcome's, else the reason's. The session-ended outcome shows only
   * itself. On a line a page script owns (data-reason-owner), what the
   * script says is its reason, drawn as ``why``. ``line`` may be one of
   * a line's parts.
   */
  function lineParts(line) {
    line = lineFor(line);
    var outcome = outcomeOf(line);
    if (line.hasAttribute("data-reason-owner")) {
      return { said: "", why: outcome.text, kind: outcome.kind, busy: false };
    }
    var parts = { said: outcome.text, why: "", kind: outcome.kind, busy: false };
    var reason = outcome.kind === "signin" ? null : reasonOn(line);
    if (reason && reason.words) {
      if (reason.reason === "busy") {
        parts.said = reason.words;
        parts.kind = "working";
        parts.busy = true;
      } else {
        parts.why = reason.words;
        parts.kind = parts.said ? parts.kind : reasonKind(reason.reason);
      }
    } else if (!parts.said && line.getAttribute("data-hint")) {
      parts.said = line.getAttribute("data-hint");
      parts.kind = line.getAttribute("data-hint-kind") || "";
    }
    return parts;
  }

  /** A line's words as one text: the outcome, then the reason's words. */
  function lineWords(parts) {
    return parts.said && parts.why ? parts.said + " " + parts.why : parts.said || parts.why;
  }

  /**
   * The text and kind ``line`` (or one of its parts) shows, both parts
   * together: its outcome, then its controls' highest reason's words
   * (``lineParts``).
   */
  function lineText(line) {
    var parts = lineParts(line);
    return { text: lineWords(parts), kind: parts.kind };
  }

  /**
   * Draws ``line`` (or the line whose part it is) from its outcome and
   * its controls' reasons (``lineParts``, ``draw``), then describes its
   * controls by what it now shows (``describe``). Reason words that would
   * be drawn inside a live region are said on the console: the page's
   * markup must keep the line's reason part out of every live region.
   */
  function render(line) {
    line = lineFor(line);
    if (!line) {
      return;
    }
    var parts = lineParts(line);
    var holder = partOf(line, "reason") || line;
    if (parts.why && holder.closest(LIVE)) {
      console.error("ParishKitSync: reason words in a live region on " + (line.id || line.outerHTML.slice(0, 120)) +
        " (keep its reason part out of every live region)");
    }
    draw(line, parts);
    document.querySelectorAll("[data-unavailable], [aria-describedby]").forEach(function (el) {
      if (el.tagName !== "FORM" && (reasonLineOf(el) === line || el.pkWorkingLine === line)) {
        describe(el);
      }
    });
    if (line.id) {
      // What these say depends on what this one shows (``alsoSaidOn``).
      document.querySelectorAll('[data-reason-also="' + line.id + '"]').forEach(function (el) {
        render(reasonLineOf(el));
      });
    }
  }

  // A polite live region, visually hidden, that repeats an outcome a
  // moment after it was drawn on a line an answer just put on the page:
  // a screen reader may not announce a live region's first words (the
  // line is new), so the announcement waits, never the words on the line.
  var announcer = null;

  /** Announces ``line``'s outcome a moment from now (see ``announcer``); never its reason. */
  function announce(line) {
    line = lineFor(line);
    if (!line) {
      return;
    }
    if (!announcer) {
      announcer = document.createElement("div");
      announcer.className = "visually-hidden";
      announcer.setAttribute("role", "status");
      announcer.id = "pk-announcer";
      document.body.appendChild(announcer);
    }
    window.setTimeout(function () {
      var said = partOf(line, "outcome");
      announcer.textContent = line.isConnected && said ? said.textContent : "";
    }, 50);
  }

  /**
   * The line a control's markup links it to: the first line, or line's
   * part, its aria-describedby names as the page drew it. Remembered by id
   * the first time it is found, since the control's description changes
   * with its reasons (``describe``) and may name no line at all.
   */
  function linkOf(control) {
    if (!control.pkLineId) {
      (control.getAttribute("aria-describedby") || "").split(" ").some(function (id) {
        var named = id ? lineFor(document.getElementById(id)) : null;
        if (named && named.hasAttribute("data-line-parts")) {
          control.pkLineId = named.id;
        }
        return !!control.pkLineId;
      });
    }
    return control.pkLineId ? document.getElementById(control.pkLineId) : null;
  }

  /**
   * The status line a control names: data-inplace-status (a line, or one
   * of its parts), else the line its markup describes it by (``linkOf``).
   */
  function statusLineOf(control) {
    var id = control.getAttribute("data-inplace-status");
    return id ? lineFor(document.getElementById(id)) : linkOf(control);
  }

  /**
   * The line a control's reasons are said on: the one it declares
   * (data-reason-line), else its status line (``statusLineOf``), else
   * the line sync.js made for it (``ensureLine``).
   */
  function reasonLineOf(control) {
    var id = control.getAttribute("data-reason-line");
    if (id) {
      return lineFor(document.getElementById(id));
    }
    var line = statusLineOf(control) || invented.get(control) || null;
    return line && line.isConnected ? line : null;
  }

  /**
   * The control's reason line, made after it (``makeLine``) if it has
   * none. A page that declares its lines (data-lines-declared on an
   * ancestor, the module pages) or a control that names one
   * (data-reason-line) never gets a made line: a line that isn't there is
   * a bug in the page's markup, said on the console (which the browser
   * tests fail on), and the control is unavailable without words rather
   * than growing a line nobody removes (UI-R-011). A made line stays,
   * emptied, when the control's last reason goes, and is used again.
   */
  function ensureLine(control) {
    var line = reasonLineOf(control);
    if (!line && (control.hasAttribute("data-reason-line") || control.closest("[data-lines-declared]"))) {
      console.error("ParishKitSync: no status line for " + (control.id || control.outerHTML.slice(0, 120)) +
        " (declare it with data-reason-line)");
      return null;
    }
    if (!line) {
      line = makeLine(LINE_ID + (lineCounter += 1));
      control.insertAdjacentElement("afterend", line);
      invented.set(control, line);
    }
    return line;
  }

  /**
   * Gives ``control`` exactly the description that says why it is
   * unavailable now (UI-R-013), in its aria-describedby, ahead of the
   * descriptions that are its page's own (a field's help, a paragraph):
   *
   * - while its line shows a request's working words (its own, or a
   *   control's on the same line), the line's outcome part, which has
   *   them; a control whose reason line a page script owns is described
   *   by the outcome part of its own request's line (``pkWorkingLine``)
   *   while that request is out;
   * - while it has another reason (one sync.js keeps, or one the server
   *   drew, aria-disabled with no data-unavailable), its line's reason
   *   part, or that of the line that says it already (``alsoSaidOn``);
   * - nothing while it is available, or "quiet", or the part is empty.
   *
   * A line's parts are never named by a control otherwise, so a screen
   * reader never reads an empty or stale description. A control whose
   * description names its whole line (a field's help line, data-hint)
   * keeps that, which already says both.
   */
  function describe(control) {
    if (control.tagName === "FORM") {
      return;
    }
    var link = linkOf(control); // first, before its description changes
    var own = reasonLineOf(control);
    var line = alsoSaidOn(control) || own;
    var working = control.pkWorkingLine && control.pkWorkingLine.isConnected ? control.pkWorkingLine : null;
    var top = topReason(reasonsOf(control)) ||
      (control.getAttribute("aria-disabled") === "true" ? "drawn" : null);
    var ids = (control.getAttribute("aria-describedby") || "").split(" ").filter(Boolean);
    // The parts this may name or take away: of every line the control
    // has (its reason line, its request's, the one its markup names) and
    // the part it named last.
    var mine = [control.pkDescribed].concat(partIds(own), partIds(line), partIds(working), partIds(link));
    var want = null;
    if (top && top !== "quiet") {
      if (top === "busy" && working && (!line || line.hasAttribute("data-reason-owner"))) {
        want = partOf(working, "outcome");
      } else if (line && ids.indexOf(line.id) < 0) {
        want = partOf(line, lineParts(line).busy ? "outcome" : "reason");
      }
    }
    if (want && !want.textContent.trim()) {
      want = null;
    }
    // A part the page's markup itself names (an Undo described by the
    // outcome it undoes) stays the page's own.
    var drawn = control.pkDrawnIds || (control.pkDrawnIds = ids.slice());
    var keep = ids.filter(function (id) {
      return mine.indexOf(id) < 0 || (drawn.indexOf(id) >= 0 && !/-reason$/.test(id) && id !== control.pkDescribed);
    });
    control.pkDescribed = want && keep.indexOf(want.id) < 0 ? want.id : null;
    if (control.pkDescribed) {
      keep.unshift(want.id);
    }
    if (keep.join(" ") === ids.join(" ")) {
      return;
    }
    if (keep.length) {
      control.setAttribute("aria-describedby", keep.join(" "));
    } else {
      control.removeAttribute("aria-describedby");
    }
  }

  /** The region a control updates: its own data-inplace-region, else its form's. */
  function regionOf(control, form) {
    var id = control.getAttribute("data-inplace-region") || (form && form.getAttribute("data-inplace-region")) || "";
    return id ? document.getElementById(id) : null;
  }

  /** The status header's words; the server percent-encodes them. */
  function statusWords(response) {
    var raw = response.headers.get(STATUS_HEADER) || "";
    try {
      return decodeURIComponent(raw);
    } catch (error) {
      return raw;
    }
  }

  /* ---- Unavailability (UI-R-013) -------------------------------------- */

  /** The reasons an element is unavailable, as a list. */
  function reasonsOf(el) {
    return (el.getAttribute("data-unavailable") || "").split(/\s+/).filter(Boolean);
  }

  /** Whether ``reason`` is one of ``el``'s reasons. */
  function hasReason(el, reason) {
    return reasonsOf(el).indexOf(reason) >= 0;
  }

  /** The highest-priority reason of a list (REASONS order), or null. */
  function topReason(reasons) {
    return REASONS.filter(function (reason) {
      return reasons.indexOf(reason) >= 0;
    })[0] || reasons[0] || null;
  }

  /**
   * Stores the list back; no reasons means no attribute. A change of the
   * reason the control shows is the person's next step on it (it is
   * working, its prerequisite changed, an update started or ended), so
   * the outcome on its reason line goes, as it always has. A reason that
   * changes nothing shown (one of lower priority than the one shown,
   * added or taken away) leaves the outcome, as does the wait of another
   * change on the page (module-requests.js), which comes and goes around
   * an outcome without replacing it, and a quiet reason, which says
   * nothing. Returns whether anything changed.
   */
  function setReasons(el, reasons, reason) {
    var before = el.getAttribute("data-unavailable") || "";
    var shown = topReason(reasonsOf(el));
    if (reasons.length) {
      el.setAttribute("data-unavailable", reasons.join(" "));
    } else {
      el.removeAttribute("data-unavailable");
    }
    var changed = before !== (el.getAttribute("data-unavailable") || "");
    var moved = changed && AROUND.indexOf(reason) < 0 && shown !== topReason(reasons);
    var line = moved && el.tagName !== "FORM" ? reasonLineOf(el) : null;
    if (line && !line.hasAttribute("data-reason-owner")) {
      line.setAttribute("data-outcome", "");
      line.setAttribute("data-outcome-kind", "");
    }
    return changed;
  }

  /** Adds one reason (others untouched) and shows the result. */
  function addReason(el, reason) {
    var reasons = reasonsOf(el);
    if (reasons.indexOf(reason) < 0) {
      reasons.push(reason);
      setReasons(el, reasons, reason);
    }
    if (reason === "busy" && el.tagName === "FORM" && !busyForms.has(el)) {
      busyForms.add(el);
      rereadAll(); // nothing reads by itself while a request is out
    }
    recompute(el);
  }

  /** Removes one reason (others untouched) and shows the result. */
  function removeReason(el, reason) {
    setReasons(el, reasonsOf(el).filter(function (other) {
      return other !== reason;
    }), reason);
    if (reason === "busy" && busyForms.delete(el)) {
      rereadAll(); // once the last request ends, each reads again
    }
    recompute(el);
  }

  /** The words for one of ``el``'s reasons. */
  function reasonText(el, reason) {
    if (reason === "maintenance") {
      return document.body.getAttribute("data-maintenance") || REFUSALS.maintenance;
    }
    if (reason === "busy") {
      return el.getAttribute("data-reason-busy") || "Saving…";
    }
    if (reason === "wait") {
      return el.getAttribute("data-reason-wait") || WAIT;
    }
    if (reason === "asking") {
      return ASKING;
    }
    return el.getAttribute("data-reason-" + reason) || "";
  }

  /**
   * Remembers a server-rendered prerequisite's words, once, so they come
   * back after a higher-priority reason lifts: the words the server drew
   * in its reason line's reason part (never its outcome part's).
   */
  function rememberPrerequisite(el) {
    if (hasReason(el, "prerequisite") && !el.hasAttribute("data-reason-prerequisite")) {
      var line = reasonLineOf(el);
      var why = line ? partOf(line, "reason") : null;
      el.setAttribute("data-reason-prerequisite", why ? why.textContent.trim() : "");
    }
  }

  /**
   * Derives what the page shows from an element's reasons: aria-disabled
   * while any reason holds, with the highest-priority one (REASONS order)
   * in data-shown-reason, and its reason line drawn again (``render``),
   * where that reason's words follow the line's outcome, and the control
   * described by them (``describe``). With no reason left, the control is
   * available, with no description of its unavailability. A form only
   * carries its tokens.
   */
  function recompute(el) {
    if (el.tagName === "FORM") {
      return;
    }
    var top = topReason(reasonsOf(el));
    if (!top) {
      el.removeAttribute("aria-disabled");
      el.removeAttribute("data-shown-reason");
      render(reasonLineOf(el));
    } else {
      el.setAttribute("aria-disabled", "true");
      el.setAttribute("data-shown-reason", top);
      // A quiet control says nothing: no line is made for it.
      render(top === "quiet" ? reasonLineOf(el) : ensureLine(el));
    }
    describe(el); // also when it has no line to draw
  }

  /**
   * Makes ``el`` unavailable (``on``) or lifts that, with no words and no
   * line of its own (the "quiet" reason, the lowest): for a control whose
   * reason another says, such as the wizard's ways off a step while its
   * primary says "Saving…". Its other reasons, the server's included,
   * stay as they are.
   */
  function quiet(el, on) {
    if (on) {
      addReason(el, "quiet");
    } else {
      removeReason(el, "quiet");
    }
  }

  /**
   * Prepares every element inside ``root`` that the server rendered
   * unavailable: the words drawn in its reason line's reason part are its
   * reason's (the line has no outcome yet), then the line is drawn from
   * its reasons. Then every control the markup describes by a line's
   * part gets the description it has now (``describe``): none while it
   * is available.
   */
  function initUnavailability(root) {
    root.querySelectorAll("[data-unavailable]").forEach(function (el) {
      rememberPrerequisite(el);
      var line = el.tagName === "FORM" ? null : reasonLineOf(el);
      if (line && !line.hasAttribute("data-outcome")) {
        line.setAttribute("data-outcome", "");
        line.setAttribute("data-outcome-kind", "");
      }
      recompute(el);
    });
    root.querySelectorAll("[aria-describedby]").forEach(describe);
  }

  /**
   * Every control put on the page later gets the description it has now
   * too (``describe``), however it came: an answer's region (which
   * ``initUnavailability`` prepares as well) or a page script's own
   * markup, whose aria-describedby may name a line's part it has no
   * reason to be described by yet. So no control is ever described by an
   * empty part or one that no longer explains it, wherever it came from
   * (UI-R-013; Sync UI spec, "Status lines").
   */
  function initDescriptions() {
    new MutationObserver(function (records) {
      records.forEach(function (record) {
        record.addedNodes.forEach(function (node) {
          if (node.nodeType !== 1) {
            return;
          }
          if (node.hasAttribute("aria-describedby")) {
            describe(node);
          }
          node.querySelectorAll("[aria-describedby]").forEach(describe);
        });
      });
    }).observe(document.body, { childList: true, subtree: true });
  }

  /* ---- Regions --------------------------------------------------------- */

  /** Keeps a data-inplace-hold region at least as tall as it is now (``swap``). */
  function holdHeight(region) {
    if (region.hasAttribute("data-inplace-hold")) {
      region.style.minHeight = region.getBoundingClientRect().height + "px";
    }
  }

  /**
   * Prepares content the server just sent, now inside ``root``: what it is
   * is noted for the regions that read themselves (``noteShown``, first,
   * while it is still as the server sent it), its controls get the page's
   * current unavailability, its times and bars are drawn.
   */
  function prepare(root) {
    noteShown(root);
    initUnavailability(root);
    gateAll();
    if (document.body.getAttribute("data-maintenance")) {
      lockWithin(root);
    }
    enhance(root);
  }

  /**
   * Shows an action's answer: the region's content is replaced by the
   * server's rendering, new controls get the page's current unavailability
   * (an update installing), then focus goes to the refused form's error
   * summary if there is one (UI-R-015), else to an outcome the answer
   * marks data-inplace-focus (when the acting control is gone, such as a
   * notice that has nothing left to ask), else back to the acting control
   * by its id (UI-R-010), without scrolling.
   *
   * A region marked data-inplace-hold never shrinks: it keeps the height
   * it had, so an answer shorter than what it replaces (the escrow notice
   * once confirmed) moves nothing below it under the pointer (UI-R-011).
   * The height is set through the CSSOM, which the CSP allows (UI-S-001
   * forbids only style attributes in markup).
   *
   * An answer may also carry another region's new content, as
   * <template data-inplace-also="<id>">, when the action changed what that
   * region shows too (a binding changes the Credentials page's stored
   * list): it replaces that region's content, and the template goes.
   *
   * An answer may also bring a dialog back open (data-dialog-show, see
   * showMarkedDialogs): an out-of-date refusal that keeps the person's
   * choice in the dialog they were using. Its error summary then takes
   * focus, since everything outside a modal dialog is inert.
   *
   * A <details> with a key that the person opened or closed stays so.
   *
   * Where a page script owns focus after its requests (``owned``, see
   * ``focusOwned``), nothing is focused here: the target is returned for
   * the owner to honour.
   */
  function swap(region, html, focusId, owned) {
    holdHeight(region);
    var fresh = document.createElement("template");
    fresh.innerHTML = html;
    keepOpen(region, fresh.content); // the rest is drawn whatever it says
    region.replaceChildren(fresh.content);
    var roots = [region];
    region.querySelectorAll("template[data-inplace-also]").forEach(function (template) {
      var other = document.getElementById(template.getAttribute("data-inplace-also"));
      if (other) {
        other.replaceChildren(template.content);
        roots.push(other);
      }
      template.remove();
    });
    roots.forEach(prepare);
    var shown = showMarkedDialogs(region);
    var summary = (shown || region).querySelector(".error-summary");
    // A dialog shown without a summary keeps the focus showModal gave it.
    var target = summary || (shown ? null : region.querySelector("[data-inplace-focus]") || byFocusKey(focusId));
    if (target) {
      if (summary && !summary.hasAttribute("tabindex")) {
        summary.setAttribute("tabindex", "-1");
      }
      if (!owned) {
        refocus(target); // the control may be outside the region, still focused
      }
    }
    return target;
  }

  /* ---- Times, progress bars, dialogs ----------------------------------- */

  /**
   * Shows every <time data-local-time> inside ``root`` in the browser's
   * time zone and locale (UI-R-018): the server stores and sends UTC
   * (``datetime``) and a fallback text of the same shape, never labelled
   * UTC. "compact" (table cells) adds the year only when it is not this
   * year; "full" always has it; "seconds" is "compact" with the seconds
   * (the Logs and Audit pages). Run on load and after every swap.
   *
   * Making a formatter is slow, so one serves every time of a run that has
   * the same options. None is kept for the next run: it would go on in the
   * zone and locale it was made for, should the browser's change meanwhile.
   */
  function localTimes(root) {
    var now = new Date();
    var formats = {};
    root.querySelectorAll("time[data-local-time]").forEach(function (el) {
      var when = new Date(el.getAttribute("datetime"));
      if (isNaN(when.getTime())) {
        return;
      }
      var options = { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" };
      if (el.getAttribute("data-local-time") === "full" || when.getFullYear() !== now.getFullYear()) {
        options.year = "numeric";
      }
      if (el.getAttribute("data-local-time") === "seconds") {
        options.second = "2-digit";
      }
      var key = Object.keys(options).join();
      formats[key] = formats[key] || new Intl.DateTimeFormat(undefined, options);
      el.textContent = formats[key].format(when);
    });
  }

  /**
   * Sizes each progress bar's fill from its aria-valuenow and
   * aria-valuemax, through the CSSOM (UI-S-001 forbids style attributes).
   */
  function sizeBars(root) {
    root.querySelectorAll(".progress[aria-valuenow]").forEach(function (bar) {
      var max = Number(bar.getAttribute("aria-valuemax")) || 0;
      var value = Number(bar.getAttribute("aria-valuenow")) || 0;
      if (bar.firstElementChild) {
        bar.firstElementChild.style.width = (max > 0 ? Math.min(100, (value / max) * 100) : 0) + "%";
      }
    });
  }

  /** What the page and every swapped region get: local times and bars. */
  function enhance(root) {
    localTimes(root);
    sizeBars(root);
  }

  /**
   * Opens every <dialog data-dialog-show> inside ``root`` (showModal), as
   * if the button its data-opened-by names had opened it: the server marks
   * a dialog this way when its answer must leave it open, such as the
   * Credentials page's binding dialog after an out-of-date refusal, which
   * comes back with the person's choice kept (UI-R-004). The kept choice
   * is a choice marked data-dialog-checked: it is checked here as the live
   * state only, so the markup default (``checked``, what the server holds
   * now) is what closing restores (initDialogs). The marks are removed once
   * used, so the dialog then behaves like any other. Returns the last
   * dialog opened, or null.
   */
  function showMarkedDialogs(root) {
    var shown = null;
    root.querySelectorAll("dialog[data-dialog-show]").forEach(function (dialog) {
      dialog.removeAttribute("data-dialog-show");
      dialog.querySelectorAll("[data-dialog-checked]").forEach(function (choice) {
        choice.removeAttribute("data-dialog-checked");
        choice.checked = true;
      });
      if (!dialog.open) {
        dialog.showModal();
        shown = dialog;
      }
    });
    return shown;
  }

  /**
   * The modal dialog open on the page, or null, found from the page
   * itself (dialog:modal; dialog[open] where a browser lacks :modal), so
   * a dialog any script opened with a bare showModal() is found too. The
   * one answer to "is a modal open?" (module-requests.js pauses reads
   * while one is).
   */
  function modalDialog() {
    try {
      return document.querySelector("dialog:modal");
    } catch (error) {
      return document.querySelector("dialog[open]");
    }
  }

  /** Whether a dialog's request is out (its form is busy). */
  function dialogBusy(dialog) {
    var form = dialog.querySelector("form");
    return !!form && hasReason(form, "busy");
  }

  /* ---- Focus taken away, and given back: one rule ---------------------- */

  /** Whether focus can rest on ``el``: on the page, drawn, not inert, not disabled. */
  function focusable(el) {
    return !!el && el.nodeType === 1 && el.isConnected && !el.closest("[inert]") && !el.disabled &&
      el.getClientRects().length > 0;
  }

  // Each move of focus the page sees (focus arriving anywhere, a press
  // anywhere), counted: a hold that took focus notes the count, and any
  // move since means focus is no longer what the hold left (``regainFocus``).
  var focusMoves = 0;

  /**
   * THE RULE for giving back focus that something of ours took away (Sync
   * UI spec, "Focus taken away"; UI-R-010). Two things take it: a hold
   * (holdFields) that makes the focused control inert, so the browser
   * drops focus to the body or leaves it on the inert control; and a
   * modal dialog, which has focus while it is open. Its callers: a dialog
   * closing (``initDialogs``) and the page coming back from the
   * back/forward cache, which loses every request out and then applies
   * ``regainFocus`` to every hold that was out (``holdsOut``: each hold
   * through holdFields, ParishKitSync.hold included, whatever page script
   * made it). Page scripts point here; none gives focus back from a
   * dialog's close or a lost request itself.
   *
   * - What was taken is recorded as it is taken, never inferred later:
   *   the hold notes the control it made inert (``held.took``), and
   *   ``openDialog`` (or a data-dialog-open button) notes the element
   *   focused just before showModal (``dialog.pkFocusBefore``) next to the
   *   control to return to (data-opened-by, data-return-focus).
   * - Focus goes back only while it is still adrift: on nothing (null,
   *   the body), on something that can't hold it (inert, hidden, gone,
   *   inside the dialog now closed), or where the browser itself put it
   *   back (``leftAt``: the element focused before the dialog opened, or
   *   the opener; engines differ in when and whether they do). Focus on
   *   any other live element was put there by someone (the person, a
   *   page script's error summary, an answer's focus target) and stays.
   * - It goes back to the control with the recorded focus key (by
   *   ``byFocusKey``, so a control redrawn meanwhile is found), or, with
   *   no key, to the element recorded, and only if that can take focus
   *   now (``focusable``); else focus is left alone, with no fallback.
   *
   * Returns whether focus moved.
   */
  function returnFocus(key, recorded, leftAt) {
    var active = document.activeElement;
    var adrift = !active || active === document.body || !focusable(active) ||
      (leftAt || []).indexOf(active) >= 0;
    if (!adrift) {
      return false;
    }
    var target = key ? byFocusKey(key) : recorded;
    if (!focusable(target) || target === active) {
      return false;
    }
    target.focus({ preventScroll: true });
    return document.activeElement === target;
  }

  /**
   * Gives back the focus a hold (``held``, from holdFields) took, after
   * its request was lost to the back/forward cache and the hold let go
   * (``returnFocus``): only when the hold took it and nothing moved focus
   * since (a press, focus arriving anywhere). Applied once per hold.
   */
  function regainFocus(held) {
    var took = held && held.took;
    if (!took) {
      return false;
    }
    held.took = null;
    if (took.moves !== focusMoves) {
      return false;
    }
    return returnFocus(took.key, took.el);
  }

  /**
   * Opens ``dialog`` (showModal) for ``opener``, for a page script that
   * opens one itself: the dialog will give focus back to ``opener`` (its
   * focus key, data-return-focus) when it closes, by the rule above, and
   * the element focused now is recorded for it.
   */
  function openDialog(dialog, opener) {
    dialog.setAttribute("data-return-focus", focusKey(opener));
    dialog.pkReturnTo = opener || null;
    dialog.pkFocusBefore = document.activeElement;
    dialog.showModal();
  }

  /**
   * Native dialogs a button opens (UI-R-032's dialogs, and the Credentials
   * page's binding dialog): a button marked data-dialog-open="<id>" opens
   * that <dialog> with showModal (unless it is unavailable, UI-R-013), and
   * the dialog remembers it (data-opened-by). A data-dialog-close button
   * or Escape closes it, except while its form's request is out (UI-R-010:
   * the answer is awaited, never abandoned: its Cancel is unavailable with
   * the request's working words, see submitInPlace, and a dialog closed
   * anyway opens again). Every close of a dialog marked data-opened-by
   * or data-return-focus puts its forms back as the server sent them, so
   * Cancel discards the choice (a choice an answer kept, see
   * showMarkedDialogs, too), removes what only that showing needed
   * (data-dialog-transient, such as an out-of-date notice) and clears the
   * outcomes on its status lines (a line showing a control's reason keeps
   * it), so reopening shows what the server holds. Only the focus step is
   * conditional: focus goes back to the opener by the focus rule
   * (``returnFocus``), so focus a script put elsewhere first (settings.js's
   * follow(), an error summary) stays. A dialog inside a region that an
   * answer replaces goes with it; submitInPlace then focuses the opener
   * itself, and says the outcome on its line. A page script that opens a
   * dialog itself does so with ``openDialog`` (data-return-focus, the
   * opener's focus key, and what had focus recorded): the module pages'
   * confirm dialogs, Settings' administrator dialogs (data-confirm,
   * settings.js), the wizard's leave dialog. The opener is named by focus
   * key (``focusKey``), so a control redrawn meanwhile is found. Every
   * one's Cancel is data-dialog-close (the wizard's Stay closes it
   * itself). Listeners are delegated (and "cancel" and "close", which do
   * not bubble, captured), so swapped-in dialogs work too.
   */
  function initDialogs() {
    document.addEventListener("click", function (event) {
      var target = event.target.closest ? event.target : event.target.parentElement;
      var opener = target && target.closest("[data-dialog-open]");
      if (opener) {
        var dialog = document.getElementById(opener.getAttribute("data-dialog-open"));
        if (!dialog || dialog.open || reasonsOf(opener).length || opener.getAttribute("aria-disabled") === "true") {
          return;
        }
        dialog.setAttribute("data-opened-by", focusKey(opener));
        dialog.pkReturnTo = opener;
        dialog.pkFocusBefore = document.activeElement;
        dialog.showModal();
        return;
      }
      var closer = target && target.closest("[data-dialog-close]");
      var open = closer && closer.closest("dialog");
      if (open && !dialogBusy(open)) {
        open.close();
      }
    });
    document.addEventListener("cancel", function (event) {
      if (event.target.tagName === "DIALOG" && dialogBusy(event.target)) {
        event.preventDefault();
      }
    }, true);
    document.addEventListener("close", function (event) {
      var dialog = event.target;
      if (dialog.tagName !== "DIALOG") {
        return;
      }
      if (dialogBusy(dialog) && dialog.isConnected) {
        // Closed while its request is out (a browser closes a modal on a
        // second Escape whatever "cancel" said, or a script did): it
        // opens again, so the outcome lands where the person sees it.
        if (!dialog.open) {
          dialog.showModal();
        }
        return;
      }
      var key = dialog.getAttribute("data-opened-by");
      if (key === null) {
        key = dialog.getAttribute("data-return-focus");
      }
      if (key === null) {
        return;
      }
      dialog.querySelectorAll("form").forEach(function (form) {
        form.reset();
      });
      dialog.querySelectorAll("[data-dialog-transient]").forEach(function (el) {
        el.remove();
      });
      dialog.querySelectorAll(".status-line").forEach(function (line) {
        say(line, ""); // its controls' reasons stay drawn
      });
      // Only the focus step is conditional (``returnFocus``): focus a
      // script put somewhere since (follow()'s, an error summary's) stays.
      var before = dialog.pkFocusBefore || null;
      dialog.pkFocusBefore = null;
      var opener = key ? byFocusKey(key) : dialog.pkReturnTo;
      returnFocus(key, dialog.pkReturnTo, [before, opener]);
    }, true);
  }

  /**
   * Focuses the control a page marks data-initial-focus, once, on load:
   * the Credentials page's row that a module page linked to. A page that
   * arrives with a dialog marked data-dialog-show opens it instead, and
   * its error summary takes focus.
   */
  function initialFocus() {
    var shown = showMarkedDialogs(document);
    var target = shown ? shown.querySelector(".error-summary") : document.querySelector("[data-initial-focus]");
    if (target) {
      target.focus();
    }
  }

  /* ---- The session ------------------------------------------------------ */

  /**
   * Sends one request: the one place Sync's scripts call fetch, so that no
   * answer is drawn or acted on before this looked whose it is. Its mark
   * (X-ParishKit-Account) is compared with the page's own (data-account on
   * <body>); resolves to
   *
   * - the response, when both are the same;
   * - null when it was made for another account: the browser was signed in
   *   differently since. The page ends (``signedInDifferently``), and the
   *   caller says what wasn't done. ``theirs`` is given that response, for
   *   the one caller that needs it, and its result is resolved instead.
   *
   * Rejects, as with no answer, when an answer with content (a success, or
   * a region's HTML) has no mark. A refusal made before the server knew who
   * asks (an ended session, a stale token, a proxy's error) needs none:
   * callers show its words only. A page without a mark of its own
   * (signed-out pages, setup) checks nothing.
   *
   * It rejects too, and the page goes on, when another account's answer is
   * older news: a request sent later was answered for the page's own.
   *
   * A POST carries the page's mark, for the server to refuse it before it
   * changes anything as another account: the answer would come too late.
   */
  function send(url, options, theirs) {
    var own = document.body.getAttribute("data-account");
    var order = ++sends;
    if (own && options.method === "POST") {
      options.headers[ACCOUNT_HEADER] = own;
    }
    return fetch(url, options).then(function (response) {
      var mark = response.headers.get(ACCOUNT_HEADER);
      if (!own || mark === own) {
        ownAnswered = Math.max(ownAnswered, order);
        return response;
      }
      if (mark && order < ownAnswered) {
        throw new Error("An old answer for another account: " + url);
      }
      if (mark) {
        signedInDifferently();
        return theirs ? theirs(response) : null;
      }
      if (response.ok || response.headers.has(REGION_HEADER)) {
        throw new Error("An answer without its account's mark: " + url);
      }
      return response;
    });
  }

  /**
   * Ends the page because an answer came for another account than its own
   * (``send``). Should the page's own account be back later, the page goes
   * on, as after any sign-in (``sessionResumed``).
   */
  function signedInDifferently() {
    if (otherAccount) {
      return;
    }
    otherAccount = true;
    var link = document.createElement("a");
    link.href = window.location.href;
    link.appendChild(document.createTextNode("Reload this page"));
    link.addEventListener("click", function (event) {
      event.preventDefault(); // an address with a #fragment would only scroll
      window.location.reload();
    });
    endPage(OTHER_ACCOUNT, "Your unsaved changes here were not saved.", link);
  }

  /** Reports that the session ended (``endPage``). */
  function sessionEnded() {
    if (!ended) {
      endPage("Your session ended. Sign in again to continue.",
        "Your unsaved changes are still here; save them after you sign in.", signInLink());
    }
  }

  /**
   * For a page script whose ``read`` resolved null: why, to follow "Not
   * shown: " or the like; ``after`` is what to do when the session ended.
   */
  function endedWords(after) {
    return otherAccount
      ? "you are signed in differently now. Reload this page."
      : "your session ended." + (after ? " " + after : "");
  }

  /**
   * Ends the page: the maintenance watch and every passive read stop
   * (``rereadAll``), and a warning joins the end of the page content, pinned
   * to the bottom of the window so nothing above it moves (UI-R-011), in
   * place of an earlier one. It says ``heading``, when the page stopped
   * with ``more`` after it, and has ``link``, the way on. Edits stay where
   * they are.
   */
  function endPage(heading, more, link) {
    ended = true;
    stopWatch();
    rereadAll();
    removeEndNotice();
    var when = new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
    var notice = document.createElement("div");
    notice.className = "notice notice-warning session-notice";
    notice.setAttribute("role", "status");
    notice.appendChild(icon("lock"));
    var body = document.createElement("div");
    body.className = "notice-body";
    var title = document.createElement("p");
    title.className = "notice-title";
    title.textContent = heading;
    var detail = document.createElement("p");
    detail.textContent = "This page stopped updating at " + when + ". " + more;
    body.appendChild(title);
    body.appendChild(detail);
    notice.appendChild(body);
    link.className = "notice-action";
    notice.appendChild(link);
    (document.querySelector(".page") || document.body).appendChild(notice);
  }

  /** Takes away the warning that the page has ended, if it shows. */
  function removeEndNotice() {
    document.querySelectorAll(".session-notice").forEach(function (notice) {
      notice.remove();
    });
  }

  /** The session-ended sign-in action: a link that opens a new tab. */
  function signInLink() {
    var link = document.createElement("a");
    link.href = document.body.getAttribute("data-sign-in-url") || "/sign-in/";
    link.target = "_blank";
    link.rel = "noopener";
    link.appendChild(document.createTextNode("Sign in again (opens a new tab)"));
    link.appendChild(icon("external"));
    return link;
  }

  /**
   * Says on a status line inside an open modal dialog that the session
   * ended, with the sign-in link right there: the page's own warning
   * (sessionEnded) sits behind the dialog, where showModal makes it inert
   * and out of reach, and closing the dialog to reach it would put the
   * person's choices back (initDialogs). The dialog's reserved line is
   * tall enough for these words and the link (UI-R-011).
   */
  function saySignInHere(line) {
    say(line, "", "signin");
  }

  /**
   * The opposite of endPage(), called only when the server has just proved
   * there is a session again, of the page's own account (the token endpoint
   * or the state read answered 200, through ``send``): the warning goes,
   * and the regions read themselves again.
   */
  function sessionResumed() {
    if (!ended) {
      return;
    }
    ended = false;
    otherAccount = false;
    rereadAll();
    removeEndNotice();
  }

  /** Whether a response is a JSON refusal; its data is passed to ``then``. */
  function jsonOf(response) {
    var type = response.headers.get("Content-Type") || "";
    return type.indexOf("application/json") === 0 ? response.clone().json() : Promise.resolve(null);
  }

  /**
   * Fetches a fresh CSRF token for the session the browser now has and
   * writes it into every form on the page. Signing in again (in another
   * tab) rotates the CSRF secret, so a form opened before holds a stale
   * token and its save would be refused; the cookie is HttpOnly, so the
   * token has to be asked for. A 200 proves the session is back
   * (sessionResumed); a 401 means it is still ended. Resolves to whether a
   * token was obtained. Another account's token goes only into the forms
   * that must work whoever is signed in (data-fresh-csrf, Sign out): in any
   * other it would let this page save as that account.
   */
  function refreshCsrf() {
    var url = document.body.getAttribute("data-csrf-url");
    if (!url) {
      return Promise.resolve(false);
    }
    var headers = {};
    headers[INPLACE_HEADER] = "1";
    /** Writes an answer's token into the page's forms; resolves to it, if any. */
    function write(response, selector) {
      return jsonOf(response).then(function (data) {
        if (response.status === 401 && data && data.error === "signed_out") {
          sessionEnded();
        }
        if (!response.ok || !data || !data.token) {
          return null;
        }
        document.querySelectorAll(selector + 'input[name="csrfmiddlewaretoken"]').forEach(function (input) {
          input.value = data.token;
        });
        return data.token;
      });
    }
    return send(url, { headers: headers, credentials: "same-origin", redirect: "manual", cache: "no-store" }, function (theirs) {
      return write(theirs, "form[data-fresh-csrf] ").then(function () { return null; });
    })
      .then(function (response) {
        return response && write(response, "");
      })
      .then(function (token) {
        if (token) {
          sessionResumed();
        }
        return !!token;
      })
      .catch(function () {
        return false;
      });
  }

  /**
   * Wraps one continuation of a request (building or sending it, or a
   * callback on its answer) so that it runs only while ``isLive()`` holds:
   * a request called off, lost when the page came back from the
   * back/forward cache, or replaced by a newer one is never sent and never
   * completes, whatever arrives late. Returns ``dead`` otherwise. Every
   * continuation of submitInPlace's and Reveal's requests goes through it
   * (tests/sync/test_request_continuations.py holds sync.js to that).
   */
  function whileLive(isLive, fn, dead) {
    return function () {
      return isLive() ? fn.apply(null, arguments) : dead;
    };
  }

  /**
   * Sends a POST (``request``: a function that builds it from its form as
   * it is now and returns ``send``'s promise), or resolves null when it must
   * not be sent or its answer is another account's; shared by
   * submitInPlace and Reveal. After the session ended, a fresh token is
   * required first: without one (still signed out, or signed in
   * differently) nothing is sent and the edits stay. A 403 "out of date" is the
   * CSRF check refusing a stale token (a sign-in in another tab rotated
   * the secret): the token is refreshed and the request sent once more;
   * if the refresh finds the session ended instead, that, not the stale
   * 403, is the outcome.
   */
  function sendFresh(request) {
    var first = ended
      ? refreshCsrf().then(function (ok) { return ok ? request() : null; })
      : new Promise(function (resolve) {
        resolve(request()); // a request that can't be built fails like one unanswered
      });
    return first.then(function (response) {
      if (!response || response.status !== 403) {
        return response;
      }
      return jsonOf(response).then(function (data) {
        if (!data || data.error !== "out_of_date") {
          return response;
        }
        return refreshCsrf().then(function (refreshed) {
          return refreshed ? request() : ended ? null : response;
        });
      });
    });
  }

  /**
   * One GET the person asked for that is not a form submission (the Logs
   * page's Newer records and export check, logs.js): the in-place marker,
   * so a refusal comes back as JSON, and the region header when
   * ``regionId`` is given. It is not a passive read (UI-S-003): the person
   * acted. A 401 signed_out ends the session on the page (sessionEnded)
   * and resolves null, as another account's answer does (``send``;
   * ``endedWords`` has the words); any other resolves the response, for the
   * caller to show. Rejects on a network error. Form submissions, GETs
   * included, go through submitInPlace instead.
   */
  function read(url, regionId) {
    var headers = {};
    headers[INPLACE_HEADER] = "1";
    if (regionId) {
      headers[REGION_HEADER] = regionId;
    }
    return send(url, { headers: headers, credentials: "same-origin", redirect: "manual", cache: "no-store" })
      .then(function (response) {
        return response && jsonOf(response).then(function (data) {
          if (response.status === 401 && data && data.error === "signed_out") {
            sessionEnded();
            return null;
          }
          return response;
        });
      });
  }

  /** The words and kind for a refusal the server answered with JSON. */
  function refusalWords(status, data, action) {
    if (status === 401 && data.error === "signed_out") {
      sessionEnded();
      return { text: action ? SESSION_ENDED_SAVE : "Your session ended.", kind: "error" };
    }
    var text = data.message || REFUSALS[data.error] || UNEXPECTED;
    return { text: text, kind: data.error === "maintenance" ? "lock" : "error" };
  }

  /* ---- Actions ---------------------------------------------------------- */

  // The inputs that take typing, so read-only rather than inert while held.
  var TYPED = /^(text|email|password|search|url|tel|number)$/;
  // How many holds (holdFields) keep each element's property set, by
  // element: {property: count}. Requests out together (a module's switch
  // and a page of its History) may hold the same field; only the last
  // release clears it.
  var holdCounts = new WeakMap();
  // Every hold not yet released (holdFields, whoever asked for it): the
  // page coming back from the back/forward cache gives back the focus
  // each took, by the focus rule (``regainFocus``), once its request is
  // lost and its hold let go. One owner for that, on every page.
  var holdsOut = [];

  /**
   * Holds the fields inside ``container`` while a request is out (UI-R-010):
   * the answer replaces them, so an edit made meanwhile would be neither
   * sent nor kept. The one copy for every page: the Credentials page's
   * dialogs (submitInPlace), and through window.ParishKitSync.hold
   * Settings' sections (settings.js) and the module pages
   * (config-form.js).
   *
   * Text fields become read-only, so focus stays and a screen reader says
   * why typing does nothing. Other fields (choices, lists) become inert
   * WITH their labels: a click on an inert choice's label would still
   * check it. Both still go with the form, unlike disabled ones, so a
   * request re-sent after a token refresh carries the same values. The
   * submitter and hidden inputs are left alone.
   *
   * ``options.buttons`` also holds the container's buttons (a section's
   * Copy, Show and row actions); ``options.skipDialogs`` leaves anything
   * inside a <dialog> in the container alone (a row's dialog has its own
   * request). Returns what was changed, for release().
   *
   * Holds are counted per element and property (holdCounts): requests out
   * together may hold the same field, and the first answered must not let
   * it go while the other is still out. The first hold sets the property
   * and the last release clears it. A property already set before any
   * hold through here (the page's own read-only field, an inert dialog
   * opener) is someone else's: never counted, never cleared.
   */
  function holdFields(container, submitter, options) {
    options = options || {};
    var held = [];
    /** Holds ``property`` on ``el`` (counted), remembering it for release. */
    function hold(el, property) {
      var counts = holdCounts.get(el);
      if (!counts) {
        counts = {};
        holdCounts.set(el, counts);
      }
      if (!counts[property]) {
        if (el[property]) {
          return; // set by something else: not a hold's to clear
        }
        el[property] = true;
        counts[property] = 0;
      }
      counts[property] += 1;
      held.push([el, property]);
    }
    var before = document.activeElement;
    var selector = options.buttons ? "input, select, textarea, button" : "input, select, textarea";
    container.querySelectorAll(selector).forEach(function (el) {
      if (el === submitter || el.type === "hidden" || (options.skipDialogs && el.closest("dialog"))) {
        return;
      }
      if (el.tagName === "TEXTAREA" || (el.tagName === "INPUT" && TYPED.test(el.type))) {
        hold(el, "readOnly");
        return;
      }
      hold(el, "inert");
      Array.prototype.forEach.call(el.labels || [], function (label) {
        hold(label, "inert");
      });
    });
    // The focused control made inert: this hold took focus (the browser
    // drops it to the body, or leaves it on the inert control), noted now
    // for ``regainFocus``, with the focus moves seen so far.
    if (before && before !== document.body && held.some(function (pair) {
      return pair[1] === "inert" && pair[0].contains(before);
    })) {
      held.took = { key: focusKey(before), el: before, moves: focusMoves };
    }
    holdsOut.push(held);
    return held;
  }

  /**
   * Undoes holdFields, whatever the outcome (a swapped-out field is gone
   * anyway): each of its holds ends, and a property is cleared when no
   * other hold still keeps it. Releasing the same holds again, or a hold
   * the helper never counted, does nothing (a count never goes below 0).
   */
  function release(held) {
    if (held.pkReleased) {
      return;
    }
    held.pkReleased = true;
    if (holdsOut.indexOf(held) >= 0) {
      holdsOut.splice(holdsOut.indexOf(held), 1);
    }
    held.forEach(function (pair) {
      var counts = holdCounts.get(pair[0]);
      if (!counts || !counts[pair[1]]) {
        return; // no matching hold
      }
      counts[pair[1]] -= 1;
      if (!counts[pair[1]]) {
        delete counts[pair[1]];
        pair[0][pair[1]] = false;
      }
    });
  }

  // The control a pointer last clicked (refocus), until a key, another
  // click, or refocus of that control uses it up. Refocusing another
  // element (a form a page script submitted for the button) leaves it: the
  // script gives its button focus back itself afterwards, and the note
  // is what lets that refocus blur the button first.
  var pointerControl = null;

  /**
   * Puts focus back on ``el`` (UI-R-010: focus stays on or returns to the
   * control), so that the keyboard carries on from there. A control
   * clicked with the mouse may already be the active element, and then
   * focus() does nothing; WebKit at least then leaves the keyboard's
   * starting point behind (Shift+Tab stays on the button, Tab leaves a
   * dialog). So when a pointer clicked it, it is blurred first and focus
   * really arrives. Pressed with the keyboard, or clicked by assistive
   * technology, it is not blurred: focus is already where the user left
   * it, and a blur would make a screen reader read the control and its
   * status line (the outcome) again. Only that control's note is used up:
   * refocusing something else (a form a page script submitted for a
   * button, which gives the button focus back itself when the request
   * ends) leaves it for the control.
   */
  function refocus(el) {
    if (document.activeElement === el && pointerControl === el) {
      el.blur();
    }
    if (pointerControl === el) {
      pointerControl = null;
    }
    el.focus({ preventScroll: true });
  }

  /**
   * Notes which control a pointer clicked, for refocus. A click's detail
   * counts pointer presses: it is 0 for a click from the keyboard or from
   * assistive technology, which clears the note, as any key does. Also
   * counts every move of focus (``focusMoves``, for ``regainFocus``).
   */
  function initPointerControls() {
    ["focusin", "pointerdown"].forEach(function (type) {
      document.addEventListener(type, function () {
        focusMoves += 1;
      }, true);
    });
    document.addEventListener("click", function (event) {
      var target = event.target;
      pointerControl = event.detail > 0 && target.closest ? target.closest("button, input, select, a, summary") : null;
    }, true);
    document.addEventListener("keydown", function () {
      pointerControl = null;
    }, true);
  }

  /**
   * A control's stable key, which outlives a redraw of it: its id, else
   * its data-focus-key (a row's links, which have no id: the templates
   * key them by row, such as "row-<id>-edit"); "" for neither.
   */
  function focusKey(el) {
    return el ? el.id || el.getAttribute("data-focus-key") || "" : "";
  }

  /** The control on the page now with ``key`` (``focusKey``), or null. */
  function byFocusKey(key) {
    if (!key) {
      return null;
    }
    return document.getElementById(key) ||
      document.querySelector('[data-focus-key="' + CSS.escape(key) + '"]');
  }

  /**
   * Whether a page script owns focus after ``form``'s requests
   * (data-focus-owned on an ancestor: a module's page, whose coordinator
   * is the one code that gives focus back when a request ends). Then
   * sync.js moves no focus for them: the form's "parishkit:ended" says
   * where it would have gone (detail.focus: an error summary, the
   * answer's data-inplace-focus, or the acting control by its id), and
   * the owner decides.
   */
  function focusOwned(form) {
    return !!form.closest("[data-focus-owned]");
  }

  /**
   * Submits ``form`` for ``actor``: a control that acts for the form
   * without being its submitter (a button outside it, such as a
   * collection table's Turn on, which works on the ticked rows' form).
   * The request carries it, through the submit event's whole dispatch:
   * the actor is busy while the request is out exactly as a submitter is
   * (its busy reason, aria-busy and the spinner; UI-R-023), an
   * unavailable actor sends nothing, and a page script that follows its
   * requests finds it (``actorOf``, during the event). Afterwards no
   * trace of it is left on the form.
   */
  function submit(form, actor) {
    form.pkActor = actor || null;
    try {
      form.requestSubmit();
    } finally {
      form.pkActor = null;
    }
  }

  /** The control a submission of ``form`` is being made for (``submit``), or null. */
  function actorOf(form) {
    return form.pkActor || null;
  }

  /**
   * Sends one data-inplace form submission with fetch and shows its result
   * in place (UI-R-010): the form and its submitter are busy (one request
   * at a time, never re-sent), the status line reads "Saving…" and, after
   * five seconds, "Still saving…"; the answer replaces the region named by
   * data-inplace-region, fills the status line and puts focus back on the
   * control. A reason that still holds when the request ends (an update
   * started meanwhile) stays on the line instead of the outcome. A form in
   * a dialog, or one marked data-inplace-hold-fields (a page's whole form,
   * such as the Credentials page's Add and Replace), keeps its fields
   * unchanged until the answer (holdFields). When the answer removed the
   * acting control and the button that opened its dialog (a Delete took
   * their row away), the outcome goes on the line of what the answer
   * focuses (data-inplace-focus, with its data-inplace-status).
   *
   * A page that coordinates its requests (a module's page,
   * module-requests.js) follows each one to its end: when it ends, after
   * its answer is shown, the form gets "parishkit:ended" (not bubbling),
   * whose detail says whether the answer replaced the region (``swapped``)
   * or not (a refusal, no answer). Before sending, such a page may give
   * the form a ``pkTell(line, text, kind)`` that writes the words this
   * request puts on the form's own status line (working, the outcome, the
   * line cleared when it is called off) in place of ``say``, to keep a
   * newer outcome another request left there; it is taken once, for this
   * request.
   */
  function submitInPlace(form, submitter) {
    if (hasReason(form, "busy")) {
      return;
    }
    var tell = typeof form.pkTell === "function" ? form.pkTell : say;
    form.pkTell = null;
    var priorEnded = ended; // Whether the session was already known to be over.
    var control = submitter || form;
    var owned = focusOwned(form);
    // The control acting for the request (see ``submit``): the submitter,
    // else a control the page named, busy while it is out (UI-R-023).
    var actor = submitter || actorOf(form);
    var region = regionOf(control, form);
    // A control in a dialog that the answer replaces (the dialog is inside
    // the region it updates) hands the outcome and focus to the control
    // that opened the dialog (data-dialog-open), which outlives the swap.
    var dialog = control.closest("dialog");
    var opener = dialog && region && region.contains(dialog) ? dialog.getAttribute("data-opened-by") || "" : "";
    var line = statusLineOf(control);
    var working = control.getAttribute("data-inplace-working") || form.getAttribute("data-inplace-working") || "Saving…";
    var still = "Still " + working.charAt(0).toLowerCase() + working.slice(1);
    var action = (submitter && submitter.getAttribute("formaction")) || form.getAttribute("action") || window.location.href;
    var method = ((submitter && submitter.getAttribute("formmethod")) || form.getAttribute("method") || "get").toUpperCase();
    // Every request can be aborted: a read (GET) called off while it is
    // out (form.pkAbort is ``abort`` until it ends), any request lost when
    // the page comes back from the back/forward cache (``lose``; a POST
    // whose body hasn't gone yet then never goes).
    var controller = window.AbortController ? new AbortController() : null;
    var aborted = false; // called off or lost: nothing of it runs again
    if (controller && method === "GET") {
      form.pkAbort = abort;
    }

    /**
     * This request's continuations (``whileLive``): each runs only while
     * the request is neither called off nor lost, so an answer, a body or
     * a token refresh that arrives late does nothing at all (``dead``,
     * null for ``request``: nothing is sent).
     */
    function live(fn, dead) {
      return whileLive(function () {
        return !aborted;
      }, fn, dead);
    }

    /**
     * Calls this read off, for a page that coordinates its requests (a
     * module's page, module-requests.js: a change goes first, a newer
     * read of the same form goes instead). The request is aborted and its
     * answer, if one still comes, is never shown; it ends at once, so the
     * form may send again in the same turn. Nothing is said: its line is
     * cleared. First the form gets a "parishkit:calledoff" event, as a
     * call-off is not a refusal: a script that puts controls back after a
     * refused or unanswered request leaves them as they are, since they
     * already ask for the view that will be read instead.
     */
    function abort() {
      if (aborted) {
        return;
      }
      aborted = true;
      controller.abort();
      form.dispatchEvent(new CustomEvent("parishkit:calledoff", { bubbles: true }));
      done();
      tell(line, "");
    }

    /**
     * Tells the page this request ended, its answer shown (see above);
     * ``target`` is where focus would go (``focusOwned``).
     */
    function finished(swapped, target) {
      form.dispatchEvent(new CustomEvent("parishkit:ended", { detail: { swapped: swapped, focus: target || null } }));
    }

    /** Puts focus back on the acting control, unless a page script owns focus. */
    function giveBack() {
      if (!owned) {
        refocus(control);
      }
    }

    /**
     * Builds the request from the form as it is now (the CSRF token may
     * have been refreshed since the last attempt) and sends it; a request
     * called off or lost meanwhile (a token refresh still out) sends
     * nothing.
     */
    var request = live(function () {
      var url = action;
      var body = new FormData(form);
      if (submitter && submitter.name) {
        body.append(submitter.name, submitter.value);
      }
      var options = { method: method, credentials: "same-origin", redirect: "manual", headers: {} };
      if (controller) {
        options.signal = controller.signal;
      }
      // The marker goes on every submission, region or not, so the server
      // answers a refusal (session ended, maintenance, out of date) with
      // JSON rather than a redirect or a page.
      options.headers[INPLACE_HEADER] = "1";
      if (region) {
        options.headers[REGION_HEADER] = region.id;
      }
      if (method === "GET") {
        // A URL object keeps a #fragment in the action from swallowing the
        // query; the fragment itself is not sent.
        var target = new URL(url, window.location.href);
        target.search = new URLSearchParams(body).toString();
        target.hash = "";
        url = target.toString();
      } else {
        options.body = body;
      }
      return send(url, options);
    }, null);

    /**
     * Sets the busy words on the submitter (or the form's line) and shows
     * them; an actor that isn't the submitter has them too, for its own
     * line if it draws one.
     */
    function working_(text) {
      closers.forEach(function (record) {
        record.el.setAttribute("data-reason-busy", text);
        addReason(record.el, "busy");
      });
      if (actor) {
        actor.setAttribute("data-reason-busy", text);
        render(reasonLineOf(actor));
      }
      if (!submitter) {
        tell(line, text, "working");
      }
    }

    addReason(form, "busy");
    // A dialog's Cancel (data-dialog-close) waits for its request: busy,
    // its reason line the dialog's line meanwhile, whose outcome part has
    // the request's working words and so describes it (``describe``,
    // UI-R-013). Its own reason line comes back when the request ends
    // (``done``), and with no reason left, no description.
    var closers = dialog && line ? Array.prototype.map.call(dialog.querySelectorAll("[data-dialog-close]"), function (closer) {
      var record = { el: closer, line: closer.getAttribute("data-reason-line") };
      closer.setAttribute("data-reason-line", line.id);
      return record;
    }) : [];
    var held = dialog || form.hasAttribute("data-inplace-hold-fields") ? holdFields(form, submitter) : [];
    var spinner = null;
    if (actor) {
      actor.setAttribute("aria-busy", "true");
      spinner = document.createElement("span");
      spinner.className = "spinner";
      spinner.setAttribute("aria-hidden", "true");
      actor.insertBefore(spinner, actor.firstChild);
      // The line its working words are on, when its own reason line is
      // one a page script owns (``describe``).
      actor.pkWorkingLine = line;
      addReason(actor, "busy");
    }
    working_(working);
    var stillTimer = window.setTimeout(live(function () {
      working_(still);
    }), STILL_SAVING_MS);

    // A form may say how many milliseconds its answer may take
    // (data-inplace-limit, for what changes nothing): then it is given up,
    // so that a dead connection doesn't hold the page.
    var limit = Number(form.getAttribute("data-inplace-limit"));
    var limitTimer = limit ? window.setTimeout(function () {
      lose(NO_ANSWER);
    }, limit) : 0;

    /**
     * Ends this request as unanswered, saying ``words``: at its time limit,
     * or when the page comes back from the
     * back/forward cache with it still out (``initInplaceForms``): an
     * answer that still comes is never shown, as after a call-off, and
     * the request ends as failed, its control available again with the
     * outcome on its own line (UI-R-011: no line made, nothing moves).
     * It moves no focus: the page coming back gives back what each hold
     * took, by the focus rule (``initInplaceForms``, ``regainFocus``).
     * Its request is aborted too: a POST whose
     * body hasn't gone yet never goes, and one that went is never
     * answered here (it may still have been done: the words say to check
     * the page).
     */
    function lose(words) {
      if (aborted) {
        return;
      }
      aborted = true;
      if (controller) {
        controller.abort();
      }
      done();
      report(words, "error");
      finished(false);
    }
    inflight.push(lose);

    /** Ends the busy state; whatever other reasons hold stay shown. */
    function done() {
      window.clearTimeout(stillTimer);
      window.clearTimeout(limitTimer);
      if (inflight.indexOf(lose) >= 0) {
        inflight.splice(inflight.indexOf(lose), 1);
      }
      if (form.pkAbort === abort) {
        form.pkAbort = null;
      }
      removeReason(form, "busy");
      release(held);
      closers.forEach(function (record) {
        record.el.removeAttribute("data-reason-busy");
        removeReason(record.el, "busy");
        if (record.line === null) {
          record.el.removeAttribute("data-reason-line");
        } else {
          record.el.setAttribute("data-reason-line", record.line);
        }
        describe(record.el);
      });
      // The button may have been re-rendered by the swap; only the old
      // one needs restoring.
      if (actor && actor.isConnected) {
        actor.removeAttribute("aria-busy");
        if (spinner && spinner.parentNode === actor) {
          actor.removeChild(spinner);
        }
        actor.removeAttribute("data-reason-busy");
        removeReason(actor, "busy");
        actor.pkWorkingLine = null;
      }
    }

    /**
     * Shows the outcome. A reason that still holds (an update started
     * meanwhile) is said after it on the same line, so the person learns
     * both what happened and why the control is unavailable, and the line
     * stays the control's description (UI-R-013). ``signIn``: the outcome
     * is that the session ended; a control inside an open dialog then
     * gets the sign-in link on its own line (saySignInHere). A button that
     * doesn't save says so in words of its own (data-inplace-ended).
     */
    function report(text, kind, signIn) {
      if (text === SESSION_ENDED_SAVE) {
        text = control.getAttribute("data-inplace-ended") || text;
      }
      var target = (control.id && document.getElementById(control.id)) || control;
      var own = statusLineOf(target) || line;
      if (signIn && own && own.closest("dialog[open]")) {
        saySignInHere(own);
        return;
      }
      tell(own, text, kind);
    }

    sendFresh(request)
      .then(live(function (response) {
        if (!response) {
          done();
          // Nothing was sent: the session ended before (SIGN_IN_FIRST) or
          // the token refresh found it had ended (SESSION_ENDED_SAVE).
          // Or the answer, or the fresh token, was another account's.
          if (otherAccount) {
            report(method === "GET" ? OTHER_ACCOUNT : OTHER_ACCOUNT_SAVE, "error");
          } else {
            report(ended && document.querySelector(".session-notice") && !priorEnded ? SESSION_ENDED_SAVE : SIGN_IN_FIRST, "error", true);
          }
          giveBack();
          finished(false);
          return;
        }
        var type = response.headers.get("Content-Type") || "";
        if (type.indexOf("application/json") === 0) {
          return response.json().then(live(function (data) {
            done();
            var words = refusalWords(response.status, data, true);
            report(words.text, words.kind, response.status === 401 && data.error === "signed_out");
            giveBack();
            if (response.status === 503 && data.error === "maintenance") {
              revalidate(); // the barrier is up: show it and watch for its end
            }
            finished(false);
          }));
        }
        if (region && response.headers.get(REGION_HEADER) === region.id) {
          return response.text().then(live(function (html) {
            done();
            var target = swap(region, html, opener || control.id, owned);
            var again = control.id ? document.getElementById(control.id) : null;
            if (again && again.closest("dialog[open]")) {
              // The answer brought the control's dialog back open (an
              // out-of-date refusal keeping the choice): the outcome goes
              // on the control's own line, inside the dialog.
              control = again;
            } else if (opener && byFocusKey(opener)) {
              control = byFocusKey(opener);
            } else if (!control.isConnected && region.querySelector("[data-inplace-focus]")) {
              control = region.querySelector("[data-inplace-focus]");
            }
            report(statusWords(response), response.ok ? "ok" : "error");
            finished(true, target);
          }));
        }
        done();
        if (response.status === 204) {
          report(statusWords(response), "ok");
        } else {
          report(UNEXPECTED, "error");
        }
        giveBack();
        finished(false);
      }))
      .catch(live(function () {
        done();
        report(NO_ANSWER, "error");
        giveBack();
        finished(false);
      }));
  }

  /**
   * Routes submissions: a form marked data-inplace, or a button marked
   * data-inplace inside any form, never submits natively, so Enter in a
   * field cannot leave the page and lose edits. An unavailable submitter or
   * form (any reason, or aria-disabled; UI-R-013) sends nothing, from a
   * click or from the keyboard alike: the submit event is where both
   * arrive, for ordinary forms too. A request still out when the page
   * comes back from the back/forward cache ends there, unanswered
   * (``lose``).
   */
  function initInplaceForms() {
    document.addEventListener("submit", function (event) {
      var form = event.target;
      var submitter = event.submitter || null;
      // The form's maintenance token does not refuse a GET submission (a
      // read); its other reasons (busy, a prerequisite) apply to every
      // submission, and the submitter's own reasons always do.
      var formReasons = reasonsOf(form).filter(function (reason) {
        return !(reason === "maintenance" && submitter && methodOf(submitter, form) === "get");
      });
      var actor = submitter || actorOf(form);
      var unavailable = formReasons.length > 0 ||
        (!!actor && (reasonsOf(actor).length > 0 || actor.getAttribute("aria-disabled") === "true"));
      if (unavailable) {
        event.preventDefault();
        return;
      }
      var marked = form.hasAttribute("data-inplace") || (submitter && submitter.hasAttribute("data-inplace"));
      if (!marked) {
        return;
      }
      event.preventDefault();
      submitInPlace(form, submitter);
    });
    // Back from the back/forward cache: a request out when the page was
    // left is never answered here; each ends, saying so on its line. A
    // page that coordinates its requests (module-requests.js) settles its
    // own side first, on "parishkit:back", sent before any request is
    // lost: the order of a window's own listeners differs between engines
    // (Chromium runs them as added, capture or not; WebKit capture first).
    // Then the focus rule's lost-request step, its one owner on every
    // page: each hold out when the page came back (``holdsOut``) gives back
    // the focus it took (``regainFocus``), a task later, once every page
    // script has let its holds go (Settings' and Logs' observers release
    // theirs as their requests end).
    window.addEventListener("pageshow", function (event) {
      if (event.persisted) {
        var holds = holdsOut.slice();
        document.dispatchEvent(new CustomEvent("parishkit:back"));
        inflight.slice().forEach(function (lose) {
          lose(LOST);
        });
        window.setTimeout(function () {
          holds.forEach(regainFocus);
        });
      }
    });
  }

  /**
   * A tickbox marked data-gates="<id>" is a prerequisite of the control
   * with that id (UI-R-013): the control is unavailable, with the reason
   * the server rendered (data-reason-prerequisite), while the box is
   * unticked. The listener is delegated, so a region swapped in later is
   * covered too; the boxes are read again when the page is shown from the
   * back/forward cache, or after the browser restored a ticked box, and
   * when new content arrives (``prepare``): its control's box may be
   * outside it.
   */
  function initGates() {
    document.addEventListener("change", function (event) {
      if (event.target.matches && event.target.matches("input[type=checkbox][data-gates]")) {
        gate(event.target);
      }
    });
    window.addEventListener("pageshow", gateAll);
    gateAll();
  }

  /** Matches one box's control to the box. */
  function gate(box) {
    var control = document.getElementById(box.getAttribute("data-gates"));
    if (!control) {
      return;
    }
    if (box.checked) {
      removeReason(control, "prerequisite");
    } else {
      addReason(control, "prerequisite");
    }
  }

  /** Matches the control of every box on the page. */
  function gateAll() {
    document.querySelectorAll("input[type=checkbox][data-gates]").forEach(gate);
  }

  /* ---- Maintenance (UI-R-013) ------------------------------------------ */

  /**
   * While an update installs, every control that would change something is
   * unavailable, with the reason beside it (Sync UI spec, "unavailable
   * while an update installs"). The server renders the reason as
   * data-maintenance on <body> and refuses the change anyway; this makes
   * the page say so before anyone tries. A form that must keep working
   * (Sign out, Appearance) opts out with data-maintenance-exempt.
   */
  function initMaintenance() {
    initUnavailability(document);
    if (document.body.getAttribute("data-maintenance")) {
      lockWithin(document);
      scheduleWatch();
    }
    // A page restored from the back/forward cache may be stale either way,
    // and its session may have ended or come back: ask the server.
    window.addEventListener("pageshow", function (event) {
      if (event.persisted) {
        revalidate();
      }
    });
    // Coming back to the tab (or the window) while the page is ended or
    // shows the barrier: the person may have signed in elsewhere, or the
    // update may have finished while a read failed. Ask again.
    document.addEventListener("visibilitychange", revalidateIfWaiting);
    window.addEventListener("focus", revalidateIfWaiting);
  }

  /** Re-checks the state when the page is visible and ended or in maintenance. */
  function revalidateIfWaiting() {
    if (document.visibilityState === "visible" && (ended || document.body.getAttribute("data-maintenance"))) {
      revalidate();
    }
  }

  /** The method a submitter's form would use: its own override, else the form's. */
  function methodOf(control, form) {
    return (control.getAttribute("formmethod") || form.getAttribute("method") || "get").toLowerCase();
  }

  /**
   * Adds the maintenance reason to every change control and form inside
   * ``root``. A submitter is judged by the submission it would make: its
   * own formmethod, else ITS form's method (``control.form`` honours a
   * form="…" attribute), so a GET submitter of a POST form, a GET form's
   * submitter and an exempt form's submitter stay available, and a
   * submitter placed outside its POST form is found too. A form's own
   * token covers submissions without a submitter (the form's method).
   */
  function lockWithin(root) {
    root.querySelectorAll("form").forEach(function (form) {
      if (!form.hasAttribute("data-maintenance-exempt") && methodOf(form, form) !== "get") {
        addReason(form, "maintenance");
      }
    });
    root.querySelectorAll("button, input[type=submit], [data-inplace]").forEach(function (control) {
      if (control.tagName === "FORM") {
        return;
      }
      var form = control.form || null;
      var submits = control.tagName === "INPUT" || !control.type || control.type === "submit" || control.hasAttribute("data-inplace");
      if (!submits) {
        return;
      }
      if (!form) {
        if (control.hasAttribute("data-inplace")) {
          addReason(control, "maintenance");
        }
        return;
      }
      if (form.hasAttribute("data-maintenance-exempt") || methodOf(control, form) === "get") {
        return;
      }
      addReason(control, "maintenance");
    });
  }

  /**
   * Builds the barrier's banner as base.html renders it: an info notice
   * with the spinner, the message and the updater's reason, all as text.
   */
  function buildBanner(message, reason) {
    var notice = document.createElement("div");
    notice.className = "notice notice-info maintenance-notice";
    notice.setAttribute("role", "status");
    var spinner = document.createElement("span");
    spinner.className = "spinner";
    spinner.setAttribute("aria-hidden", "true");
    notice.appendChild(spinner);
    var body = document.createElement("div");
    body.className = "notice-body";
    var title = document.createElement("p");
    title.className = "notice-title";
    title.textContent = message;
    body.appendChild(title);
    if (reason) {
      var detail = document.createElement("p");
      detail.textContent = reason;
      body.appendChild(detail);
    }
    notice.appendChild(body);
    return notice;
  }

  /** Shows the banner (replacing one shown already) or removes it. */
  function setBanner(state) {
    document.querySelectorAll(".maintenance-notice").forEach(function (notice) {
      notice.remove();
    });
    if (state) {
      var page = document.querySelector(".page") || document.body;
      page.insertBefore(buildBanner(state.message, state.reason), page.firstChild);
    }
  }

  /** Stops the maintenance watch. */
  function stopWatch() {
    if (watchTimer !== null) {
      window.clearTimeout(watchTimer);
      watchTimer = null;
    }
  }

  // How many reads of the state this page has sent (revalidate).
  var stateReads = 0;

  /** Reads the state again later, while the page still shows the barrier. */
  function scheduleWatch() {
    stopWatch();
    if (ended || !document.body.getAttribute("data-maintenance")) {
      return;
    }
    watchTimer = window.setTimeout(function () {
      watchTimer = null;
      watchDelay = Math.min(watchDelay * 1.5, WATCH_SLOW_MS);
      revalidate();
    }, watchDelay);
  }

  /**
   * Applies the server's word on the barrier. ``state`` is null (no
   * barrier) or {refusal, message, reason}: with it, the banner shows,
   * every change control gets the maintenance reason, and the watch keeps
   * reading the state until the barrier lifts; without, the banner goes and
   * the maintenance reason is removed everywhere (other reasons, such as a
   * prerequisite, are untouched).
   */
  function setMaintenance(state) {
    if (!state) {
      document.body.removeAttribute("data-maintenance");
      setBanner(null);
      document.querySelectorAll('[data-unavailable~="maintenance"]').forEach(function (el) {
        removeReason(el, "maintenance");
      });
      stopWatch();
      watchDelay = WATCH_FAST_MS;
      return;
    }
    document.body.setAttribute("data-maintenance", state.refusal);
    setBanner(state);
    lockWithin(document);
    // The words may have changed (a new reason): every line that shows
    // them is drawn again.
    document.querySelectorAll('[data-unavailable~="maintenance"]').forEach(function (el) {
      if (el.tagName !== "FORM") {
        render(reasonLineOf(el));
      }
    });
    scheduleWatch();
  }

  /**
   * Asks the server, passively, whether changes are paused now. A 200 for
   * the page's own account (``send``) proves the session (sessionResumed) and
   * marks or unmarks the controls and the banner; a 401 signed_out keeps or
   * makes the page ended (UI-S-003). A page rendered without a session (no
   * state address on <body>) asks nothing and never claims a session ended.
   */
  function revalidate() {
    var url = document.body.getAttribute("data-state-url");
    if (!url) {
      return;
    }
    // Reads can cross: one the watch sent while the barrier was up may
    // answer after a newer one (the page shown again, the tab focused) that
    // found it lifted. Only the newest read's answer applies; an older
    // one's is dropped, or it would lock the page again until the watch's
    // next read.
    var read = ++stateReads;
    var headers = {};
    headers[READ_HEADER] = "passive";
    send(url, { headers: headers, credentials: "same-origin", redirect: "manual", cache: "no-store" })
      .then(function (response) {
        return response && jsonOf(response).then(function (data) {
          if (read !== stateReads) {
            return;
          }
          if (response.status === 401 && data && data.error === "signed_out") {
            sessionEnded();
            return;
          }
          if (response.ok && data && "maintenance" in data) {
            // The session is back; if it had ended, the person signed in
            // again, which rotated the CSRF secret: every form's token
            // (native ones included) is refreshed so no save is refused.
            var resumed = ended;
            sessionResumed();
            setMaintenance(data.maintenance);
            if (resumed) {
              refreshCsrf();
            }
          }
        });
      })
      .catch(function () {
        // A failed read (the portal restarting behind the proxy, a 502, a
        // network error) settles nothing; the watch below asks again.
      })
      .then(function () {
        // Whatever happened, the barrier still showing means the watch
        // goes on (with its backoff) until a 200 lifts it or a 401 ends
        // the session; only those two outcomes stop it. A newer read
        // decides that instead.
        if (read === stateReads && !ended && document.body.getAttribute("data-maintenance")) {
          scheduleWatch();
        }
      });
  }

  /* ---- Passive reads (UI-R-012, UI-S-003; #2460, #2214) ----------------- */

  /*
   * A reader reads an address of Sync again and again: a region that
   * updates itself (below), or what a page script adds to (``passive``).
   * The states, the events and who owns each are the table in the Sync UI
   * spec, "Self-updating regions"; the rules this code rests on:
   *
   * - A reader is always in exactly one state: waiting (``timer`` is its
   *   next read), reading (``read`` is its one request out, ``timer`` its
   *   limit) or stopped (neither). Only ``arm``, ``readNow`` and
   *   ``targetDeleted`` change it, and each first ends what was there
   *   (``stopReading``), so a second chain for a reader can't exist.
   * - What an answer may do depends on one question, whether its read is
   *   still ``reader.read``: a read ended for any reason is never applied
   *   and never sets a timer, however late it arrives.
   * - Every event outside a reader (a request out or ended, the session
   *   ended or back, the tab hidden or shown) does one thing: ``rereadAll``,
   *   which asks ``mayRead`` afresh. An event holds no state of its own.
   */
  // 2 s after a change, 1.5 times longer after each read that changed
  // nothing, up to 10 s; 30 s after 10 of those in a row, and the most
  // after failed reads.
  var POLL_FAST_MS = 2000;
  var POLL_SLOW_MS = 10000;
  var POLL_IDLE_MS = 30000;
  var POLL_BACKOFF = 1.5;
  var POLL_IDLE_AFTER = 10;
  var POLL_ANSWER_MS = 20000; // a read not answered by then has failed
  var POLL_FAILURES_SAID = 3; // failed reads in a row before a line says so
  var POLL_FAILING = "Couldn't check for updates — retrying.";
  var POLL_STOPPED = "Updates have stopped.";

  // Every reader: its state {timer, read, delay, unchanged, failures}, and
  // what makes it its own:
  // - region: the region its requests ask for, and the answers must name;
  // - address(): where to read next, or null once there is nothing to read
  //   for, which ends it;
  // - answered(html): uses an answer. Returns true if it was news, false if
  //   not, or, when it couldn't be used yet, the most milliseconds to wait
  //   before it is asked for again. Throwing makes the read a failed one;
  // - busy(), if it has one: whether news may come at any moment, so that it
  //   never waits POLL_IDLE_MS for want of news;
  // - failed(): a read failed, ``failures`` in a row by now;
  // - stopped(): the page has ended;
  // - gone(): it is over;
  // - deleted(): what it reads was deleted (Sync's own 404).
  var readers = new Set();
  // The forms whose request is out (``addReason`` and ``removeReason``
  // keep it): the page's in-place requests and Reveal, whatever region
  // they answer for.
  var busyForms = new Set();

  /** Makes ``own`` (what makes a reader its own) a reader. */
  function addReader(own) {
    var reader = Object.assign(own, { timer: null, read: null, delay: POLL_FAST_MS, unchanged: 0, failures: 0 });
    readers.add(reader);
    return reader;
  }

  /** Whether readers may read now: signed in, the tab shown, no request out. */
  function mayRead() {
    return !ended && document.visibilityState !== "hidden" && !busyForms.size;
  }

  /** Ends whatever ``reader`` was doing: its timer, and its read (``readNow``). */
  function stopReading(reader) {
    window.clearTimeout(reader.timer);
    reader.timer = null;
    var read = reader.read;
    reader.read = null;
    if (read && read.controller) {
      read.controller.abort();
    }
  }

  /**
   * Makes ``reader`` wait ``ms`` for its next read, in place of whatever it
   * was doing. It stays stopped while readers may not read (the event that
   * lifts that calls ``rereadAll``), and is forgotten once it has no address.
   */
  function arm(reader, ms) {
    stopReading(reader);
    if (reader.address() === null) {
      readers.delete(reader);
      reader.gone();
    } else if (mayRead()) {
      reader.timer = window.setTimeout(function () {
        readNow(reader);
      }, ms);
    } else if (ended) {
      reader.stopped();
    }
  }

  /**
   * Starts ``reader`` afresh, now, under what holds now: a read that is out
   * is dropped, and it reads at once if readers may read.
   */
  function reread(reader) {
    reader.delay = POLL_FAST_MS;
    reader.unchanged = 0;
    reader.failures = 0;
    arm(reader, 0);
  }

  /** Starts every reader afresh: what is out may have been answered before
   * a change the person just made. */
  function rereadAll() {
    readers.forEach(reread);
  }

  /** One read of ``reader``'s: a passive GET, answered, failed or ended. */
  function readNow(reader) {
    stopReading(reader);
    var next = reader.address();
    if (next === null || !mayRead()) {
      arm(reader, reader.delay);
      return;
    }
    var read = { controller: window.AbortController ? new AbortController() : null };
    reader.read = read;
    /** This read's continuations (``whileLive``): none runs once it ended. */
    function live(fn) {
      return whileLive(function () {
        return reader.read === read;
      }, fn);
    }
    var failed = live(function () {
      readFailed(reader);
    });
    reader.timer = window.setTimeout(failed, POLL_ANSWER_MS);
    var address = new URL(next, window.location.href);
    address.hash = "";
    var headers = {};
    headers[REGION_HEADER] = reader.region;
    headers[READ_HEADER] = "passive";
    // Another account's answer ends the page (``send``), and with it this
    // read: nothing below runs for it.
    send(address.toString(), {
      headers: headers, credentials: "same-origin", redirect: "manual", cache: "no-store",
      signal: read.controller ? read.controller.signal : undefined
    })
      .then(live(function (response) {
        return jsonOf(response).then(live(function (data) {
          if (response.status === 401 && data && data.error === "signed_out") {
            sessionEnded();
          } else if (response.status === 404 && data && data.error === "not_found") {
            targetDeleted(reader);
          } else if (!response.ok || response.headers.get(REGION_HEADER) !== reader.region) {
            failed();
          } else {
            return response.text().then(live(function (text) {
              readAnswered(reader, text);
            }));
          }
        }));
      }))
      .catch(live(failed));
  }

  /** A read was answered: the next comes soon after news, and later each
   * time there is none. */
  function readAnswered(reader, html) {
    var failing = reader.failures > 0;
    var news = reader.answered(html);
    reader.failures = 0;
    if (news === true) {
      reader.unchanged = 0;
      reader.delay = POLL_FAST_MS;
    } else {
      reader.unchanged = news === false ? reader.unchanged + 1 : 0;
      var idle = reader.unchanged >= POLL_IDLE_AFTER && !(reader.busy && reader.busy());
      reader.delay = idle ? POLL_IDLE_MS
        : Math.min((failing ? POLL_FAST_MS : reader.delay) * POLL_BACKOFF, POLL_SLOW_MS);
    }
    arm(reader, typeof news === "number" ? Math.min(reader.delay, news) : reader.delay);
  }

  /** A read failed: the next waits longer. */
  function readFailed(reader) {
    reader.failures += 1;
    reader.delay = Math.min(reader.delay * POLL_BACKOFF, POLL_IDLE_MS);
    reader.failed();
    arm(reader, reader.delay);
  }

  /**
   * What ``reader`` reads was deleted (Sync's own 404, not a proxy's): no
   * read follows, until ``reread`` asks once more.
   */
  function targetDeleted(reader) {
    stopReading(reader);
    reader.failures = 0;
    reader.deleted();
  }

  /**
   * Reads for a page script, whose text only grows and so is no region
   * (the Runs page's log, runs.js):
   *
   * - ``region``: what to ask for, as a region's own read does; the view
   *   answers with it;
   * - ``address()``: where, asked for afresh before each read;
   * - ``answered(html)``: uses an answer, and returns whether it had news;
   * - ``busy()``, if given: whether to read every 10 s at the slowest;
   * - ``trouble(words)``: says that the reads fail, or have stopped as the
   *   session ended, and with "" that neither holds any more.
   *
   * A dropped read is never answered, so an address that starts after the
   * last thing used loses nothing and repeats nothing. Returns a function
   * that makes it read at once.
   */
  function passive(own) {
    var said = "";
    /** Gives ``trouble`` what holds now, if that is something else. */
    function tell(words) {
      if (words !== said) {
        said = words;
        own.trouble(words);
      }
    }
    /** Nothing is being retried any more. */
    function quietly() {
      tell("");
    }
    /** None follows, until the page is signed in again. */
    function over() {
      tell(POLL_STOPPED);
    }
    var reader = addReader({
      region: own.region, address: own.address, busy: own.busy, stopped: over, gone: quietly, deleted: over,
      answered: function (html) {
        var news = own.answered(html);
        quietly();
        return Boolean(news);
      },
      failed: function () {
        if (reader.failures >= POLL_FAILURES_SAID) {
          tell(POLL_FAILING);
        }
      }
    });
    arm(reader, reader.delay);
    return function () {
      reread(reader);
    };
  }

  /* ---- Regions that update themselves (UI-R-012, UI-S-003; #2460) ------- */

  /*
   * A region marked data-poll (with an id) reads itself again and again
   * (above), from data-poll's address, or the page's when that is empty.
   * Its poll is its reader, which names it by id and looks it up each time.
   * What a region shows is kept on its element (``pkShown``), so it goes
   * with the element when that is replaced.
   */
  var POLL_HELD_MS = 10000; // how long a newer answer waits before the line says so
  var POLL_WAITING = "Newer information is waiting until you finish here.";
  // Fields a person types in or picks from: never replaced while focused.
  var POLL_EDITS = "input:not([type=checkbox]):not([type=radio]):not([type=button]):not([type=submit]), " +
    "textarea, select, [contenteditable]";
  // What can take focus at all.
  var FOCUSABLE = "a[href], button, input, select, textarea, summary, iframe, [contenteditable], [tabindex]";

  // By region id, its reader, with also: the element its read was for
  // (``asked``), its line's id (``pollLine``), since when a newer answer has
  // waited for the person (``heldAt``, or null), whether the line may say so
  // (``waiting``), and whether what it shows was deleted (``lost``).
  var polls = new Map();
  // What a pointer or a key is down on: redrawn then, its click is lost.
  var pressed = null;

  /**
   * The region ``id`` names on the page now, if it reads itself: one
   * inside another polled region doesn't, as the outer one's reads draw it.
   */
  function polledRegion(id) {
    var region = document.getElementById(id);
    return region && region.hasAttribute("data-poll") && !region.parentElement.closest("[data-poll]") ? region : null;
  }

  /** A new poll for the region ``id``. */
  function addPoll(id) {
    var poll = addReader({
      region: id, asked: null, line: "", heldAt: null, waiting: false, lost: false,
      address: function () {
        poll.asked = polledRegion(id);
        return poll.asked && poll.asked.getAttribute("data-poll");
      },
      answered: function (html) {
        return pollAnswered(poll, html);
      },
      failed: function () {
        poll.lost = false;
        sayPoll(poll, poll.failures === POLL_FAILURES_SAID); // news once
      },
      stopped: function () {
        noteHeld(poll, false); // it isn't retrying, nor is anything waiting
      },
      gone: function () {
        polls.delete(id);
        sayPoll(poll);
      },
      // What the region shows stays, and its line says that it is deleted.
      deleted: function () {
        poll.lost = true;
        poll.waiting = false;
        poll.heldAt = null;
        sayPoll(poll, true);
      }
    });
    polls.set(id, poll);
    return poll;
  }

  /** Starts a poll for each polled region that has none yet. */
  function findPolls() {
    document.querySelectorAll("[data-poll][id]").forEach(function (region) {
      if (!polledRegion(region.id)) {
        return;
      }
      var poll = polls.get(region.id);
      if (region.pkShown === undefined) {
        // Also one a page script put in place of another, whose poll goes on,
        // or starts again if it had stopped.
        region.pkShown = contentKey(region);
        noteDetails(region);
        noteParts(region);
        if (poll && poll.lost) {
          arm(poll, POLL_FAST_MS);
        }
      }
      if (poll) {
        return;
      }
      poll = addPoll(region.id);
      if (!pollLine(poll)) {
        console.error("ParishKitSync: no status line (data-poll-status) for the region " + region.id +
          ", to say that its updates wait or fail.");
      }
      arm(poll, poll.delay);
    });
  }

  /**
   * The line ``poll``'s region names for what its reads have to say
   * (data-poll-status), or null; the one it named last, once it is gone.
   */
  function pollLine(poll) {
    var region = polledRegion(poll.region);
    if (region) {
      poll.line = region.getAttribute("data-poll-status") || "";
    }
    return poll.line ? document.getElementById(poll.line) : null;
  }

  /**
   * Makes the region's line say what holds for the regions that share it:
   * what one shows was deleted, or else the reads of one fail, or else a newer
   * answer of one waits for the person, or none of these. Words another
   * script said there since are replaced only by news (``news``).
   */
  function sayPoll(poll, news) {
    var line = pollLine(poll);
    if (!line) {
      return; // reported when its polling started (``findPolls``)
    }
    var sharing = Array.from(polls.values()).filter(function (other) {
      return pollLine(other) === line;
    });
    var failing = sharing.some(function (other) { return other.failures >= POLL_FAILURES_SAID; });
    var waiting = sharing.some(function (other) { return other.waiting; });
    var lost = sharing.some(function (other) { return other.lost; });
    var words = lost ? REFUSALS.not_found : failing ? POLL_FAILING : waiting ? POLL_WAITING : "";
    var shown = outcomeOf(line).text;
    if (words !== shown && (news || [REFUSALS.not_found, POLL_FAILING, POLL_WAITING].indexOf(shown) >= 0)) {
      say(line, words, lost || failing ? "warn" : "");
    }
  }

  /**
   * Notes whether a newer answer waits until the person is done with the
   * region (``inUse``); one that has waited POLL_HELD_MS is said, once.
   */
  function noteHeld(poll, held) {
    var now = window.performance.now();
    var before = poll.waiting;
    poll.heldAt = !held ? null : poll.heldAt === null ? now : poll.heldAt;
    poll.waiting = held && now - poll.heldAt >= POLL_HELD_MS;
    sayPoll(poll, poll.waiting && !before);
  }

  /**
   * Shows a read's answer (``html``), if it differs from what the region
   * shows and nobody is using the region now (``inUse``; it is then asked
   * for again). Returns what a reader's ``answered`` does.
   */
  function pollAnswered(poll, html) {
    var region = poll.asked;
    if (polledRegion(poll.region) !== region) {
      // A page script put another element in its place meanwhile, whose
      // content may be newer than this answer.
      return 0;
    }
    var fresh = document.createElement("template");
    fresh.innerHTML = html;
    var key = contentKey(fresh.content);
    var same = key === region.pkShown;
    var held = !same && (!keepOpen(region, fresh.content) || inUse(region, fresh.content));
    if (!same && !held) {
      redraw(region, fresh.content, key);
    }
    poll.lost = false;
    poll.failures = 0; // before its line is written
    noteHeld(poll, held);
    if (!held) {
      return !same;
    }
    // Held back, it reads again when the line is due to say so.
    return poll.waiting ? POLL_IDLE_MS : poll.heldAt + POLL_HELD_MS - window.performance.now();
  }

  /**
   * What ``root`` (a region, or an answer's content) says, to compare: its
   * nodes written out, as both are parsed already (writing out and parsing
   * again isn't the same twice: a <pre> loses a blank first line), without
   * the CSRF tokens, which differ in every answer. The nodes are copied
   * into a document that loads nothing.
   */
  function contentKey(root) {
    var inert = document.createElement("template").content.ownerDocument;
    var box = inert.createElement("div");
    box.append.apply(box, inert.importNode(root, true).childNodes);
    box.querySelectorAll('input[name="csrfmiddlewaretoken"]').forEach(function (input) {
      input.setAttribute("value", "");
    });
    return box.innerHTML.trim();
  }

  /** Notes which <details> in ``root`` the server sent open, for ``keepOpen``. */
  function noteDetails(root) {
    root.querySelectorAll("details").forEach(function (el) {
      if (el.pkSentOpen === undefined) {
        el.pkSentOpen = el.open;
      }
    });
  }

  /**
   * Notes what the polled regions in ``root`` show, just sent by the
   * server. A polled region around ``root`` no longer shows what its own
   * last read said, so its next answer is always drawn.
   */
  function noteShown(root) {
    noteDetails(root);
    [root].concat(Array.prototype.slice.call(root.querySelectorAll("[data-poll]"))).forEach(function (el) {
      if (el.hasAttribute("data-poll")) {
        el.pkShown = contentKey(el);
      }
    });
    for (var up = root.parentElement; up; up = up.parentElement) {
      if (up.hasAttribute("data-poll")) {
        up.pkShown = null;
      }
    }
  }

  /** The element in ``root`` with the focus key ``key`` (``focusKey``), or null. */
  function keyedIn(root, key) {
    var quoted = CSS.escape(key);
    return root.querySelector('[id="' + quoted + '"], [data-focus-key="' + quoted + '"]');
  }

  /**
   * Carries the <details> the person opened or closed in ``region`` over
   * to an answer's ``content``, before it is drawn, each found again by its
   * focus key alone: the same place may hold another row's by then.
   * Returns false when something open can't be: a <details> that has no
   * key or that ``content`` lacks, or a tip's note or a row's fields, which
   * a script opened (aria-expanded).
   */
  function keepOpen(region, content) {
    noteDetails(content);
    return Array.prototype.every.call(region.querySelectorAll('details, [aria-expanded="true"]'), function (el) {
      var key = focusKey(el);
      var twin = key ? keyedIn(content, key) : null;
      if (el.tagName !== "DETAILS") {
        return !!twin && twin.getAttribute("aria-expanded") === "true";
      }
      if (el.open === !!el.pkSentOpen) {
        return true;
      }
      if (!twin || twin.tagName !== "DETAILS") {
        return !el.open;
      }
      twin.open = el.open;
      return true;
    });
  }

  /** Whether ``el``, in an answer's content, could take focus once drawn. */
  function takesFocus(el) {
    if (!el.matches(FOCUSABLE) || el.matches(":disabled, [type=hidden]") || el.closest("[hidden], [inert]")) {
      return false;
    }
    for (var at = el, up = el.parentElement; up; at = up, up = up.parentElement) {
      // A closed <details> hides all but its summary.
      if (up.tagName === "DETAILS" && !up.open && at !== up.querySelector("summary")) {
        return false;
      }
    }
    return true;
  }

  /**
   * Whether a field holds something the person put there: a value, a tick
   * or a choice that isn't the markup's. A hidden input never does (a
   * refreshed CSRF token: setting its value sets its markup), nor does one
   * whose type gives it a value of its own (a colour, a range), nor does a
   * list still on the option the browser picked itself (the first it can,
   * when the markup selects none).
   */
  function edited(field) {
    if (field.type === "checkbox" || field.type === "radio") {
      return field.checked !== field.defaultChecked;
    }
    if (field.validity && field.validity.badInput) {
      return true; // half typed ("1e" in a number), which ``value`` hides
    }
    if (field.tagName !== "SELECT") {
      if (field.value === field.defaultValue || field.tagName !== "INPUT") {
        return field.value !== field.defaultValue;
      }
      var untouched = document.createElement("template");
      untouched.innerHTML = field.outerHTML;
      return field.value !== untouched.content.firstChild.value;
    }
    var options = Array.prototype.slice.call(field.options);
    if (!field.multiple && !options.some(function (option) { return option.defaultSelected; })) {
      var first = field.size > 1 ? null : options.filter(function (option) {
        return !option.matches(":disabled");
      })[0];
      return field.selectedIndex >= 0 && options[field.selectedIndex] !== first;
    }
    if (!field.multiple) {
      // The markup may mark more than one: the last counts.
      return field.selectedIndex !== options.map(function (option) {
        return option.defaultSelected;
      }).lastIndexOf(true);
    }
    return options.some(function (option) {
      return option.selected !== option.defaultSelected;
    });
  }

  /**
   * What has the focus once ``content`` is drawn in ``region``, when
   * ``active`` inside it has it now: the same control, by its key, or, if
   * that is gone or can't take it, what the region names for that
   * (data-poll-focus: an id, such as its heading's). Null if neither can.
   */
  function focusAfter(region, content, active) {
    var twin = focusKey(active) ? keyedIn(content, focusKey(active)) : null;
    if (twin && takesFocus(twin)) {
      return twin;
    }
    var id = region.getAttribute("data-poll-focus");
    if (!id) {
      return null;
    }
    var outside = document.getElementById(id);
    var heading = keyedIn(content, id) || (region.contains(outside) ? null : outside);
    return heading && takesFocus(heading) ? heading : null;
  }

  /**
   * Whether drawing ``content`` in ``region`` now would take something
   * from the person (UI-R-012): edits, a field they are in, focus that
   * can't be put back (no key, or nothing with it that can take focus in
   * ``content``), a press under way, selected text, an open dialog, or a
   * refused save's errors. A press anywhere on the page, for a region that
   * moves what is below it as it is drawn (data-poll-moves).
   */
  function inUse(region, content) {
    var active = document.activeElement;
    if (active && active !== region && region.contains(active)) {
      if (!focusAfter(region, content, active) || active.matches(POLL_EDITS)) {
        return true;
      }
    }
    return (!!pressed && (region.hasAttribute("data-poll-moves") || region.contains(pressed))) ||
      selectedIn(region) ||
      !!region.querySelector("dialog[open]") ||
      (!!region.querySelector(".error-summary") && !content.querySelector(".error-summary")) ||
      Array.prototype.some.call(region.querySelectorAll("input, select, textarea"), edited);
  }

  /**
   * Whether words inside ``region`` are selected. A selection that only
   * reaches its edge (a triple click on the paragraph before it) has none.
   */
  function selectedIn(region) {
    var selection = window.getSelection();
    if (!selection || selection.isCollapsed || !selection.containsNode(region, true)) {
      return false;
    }
    var selected = selection.getRangeAt(0);
    var part = document.createRange();
    part.selectNodeContents(region);
    if (selected.compareBoundaryPoints(Range.START_TO_START, part) > 0) {
      part.setStart(selected.startContainer, selected.startOffset);
    }
    if (selected.compareBoundaryPoints(Range.END_TO_END, part) < 0) {
      part.setEnd(selected.endContainer, selected.endOffset);
    }
    return !!part.toString().trim();
  }

  /**
   * Gives ``content`` the outcomes page scripts said on ``region``'s lines
   * (an action's "Started."), which the server doesn't know, on the lines
   * with the same ids, unless the server says one there. The words go in
   * before the lines are on the page, so they aren't news again. Returns
   * a function that draws them, once they are.
   */
  function keepOutcomes(region, content) {
    var kept = [];
    region.querySelectorAll("[data-line-parts][data-outcome][id]").forEach(function (line) {
      var outcome = outcomeOf(line);
      var twin = content.querySelector('[data-line-parts][id="' + CSS.escape(line.id) + '"]');
      var said = twin && partOf(twin, "outcome");
      if (line.pkSaid && outcome.text && !line.hasAttribute("data-reason-owner") && said && !said.textContent.trim()) {
        said.textContent = outcome.text;
        twin.setAttribute("data-outcome", outcome.text);
        twin.setAttribute("data-outcome-kind", outcome.kind);
        kept.push([twin, outcome]);
      }
    });
    return function () {
      kept.forEach(function (pair) {
        say(pair[0], pair[1].text, pair[1].kind);
      });
    };
  }

  /**
   * Notes how far each box inside ``region`` with a focus key is scrolled
   * (a wide table's frame). Returns a function that scrolls them again
   * after a redraw.
   */
  function keepScroll(region) {
    var boxes = [];
    region.querySelectorAll("[id], [data-focus-key]").forEach(function (el) {
      if (focusKey(el) && (el.scrollTop || el.scrollLeft)) {
        boxes.push({ key: focusKey(el), top: el.scrollTop, left: el.scrollLeft });
      }
    });
    return function () {
      boxes.forEach(function (box) {
        var el = keyedIn(region, box.key);
        if (el) {
          el.scrollTop = box.top;
          el.scrollLeft = box.left;
        }
      });
    };
  }

  /**
   * Notes what each part of ``root`` is, as the server sent it, if it is
   * made of parts (``fillParts``).
   */
  function noteParts(root) {
    Array.prototype.forEach.call(root.children, function (part) {
      part.pkPart = part.outerHTML;
    });
  }

  /**
   * Puts ``content`` in ``region``. Where that is marked data-poll-parts,
   * each of its children has an id, and those that are the same in
   * ``content`` stay as they are: a live region then says only what is new.
   */
  function fillParts(region, content) {
    if (!region.hasAttribute("data-poll-parts")) {
      region.replaceChildren(content);
      return;
    }
    noteParts(content);
    var before = Array.from(region.children);
    var parts = Array.from(content.children).map(function (part) {
      return before.find(function (old) {
        return old.id === part.id && old.pkPart === part.pkPart;
      }) || part;
    });
    before.forEach(function (old) {
      if (parts.indexOf(old) < 0) {
        old.remove();
      }
    });
    var next = region.firstElementChild;
    parts.forEach(function (part) {
      if (part === next) {
        next = next.nextElementSibling;
      } else {
        region.insertBefore(part, next);
      }
    });
  }

  /**
   * Draws a read's ``content``, whose ``contentKey`` is ``shown``, in
   * ``region``: what the person had there (outcomes said, boxes scrolled,
   * focus on a control) is there again, and nothing else is focused,
   * opened or said, unlike an action's answer (``swap``). Then the region
   * gets "parishkit:drawn" (bubbling), for page scripts. ``shown`` is
   * noted last: ``content`` has the kept outcomes by then, which the next
   * answer won't, and a redraw that throws must be drawn again.
   */
  function redraw(region, content, shown) {
    var active = document.activeElement;
    var focused = active && active !== region && region.contains(active) ? focusAfter(region, content, active) : null;
    var drawOutcomes = keepOutcomes(region, content);
    var scrollBack = keepScroll(region);
    holdHeight(region);
    fillParts(region, content);
    try {
      prepare(region);
      drawOutcomes();
      scrollBack();
      if (focused && !active.isConnected) {
        focused.focus({ preventScroll: true });
      }
    } catch (error) {
      region.pkShown = null;
      throw error;
    }
    region.pkShown = shown;
    region.dispatchEvent(new CustomEvent("parishkit:drawn", { bubbles: true }));
  }

  /**
   * Starts the page's polls, and one for each polled region that arrives
   * later, however it came (an answer, a page script). The listeners tell
   * every reader the tab was hidden or shown, and note presses.
   */
  function initPolls() {
    findPolls();
    new MutationObserver(findPolls).observe(document.body, { childList: true, subtree: true });
    document.addEventListener("visibilitychange", rereadAll);
    window.addEventListener("pageshow", function (event) {
      if (event.persisted) {
        rereadAll();
      }
    });
    ["pointerdown", "keydown"].forEach(function (type) {
      document.addEventListener(type, function (event) {
        pressed = event.target;
      }, true);
    });
    // A press that ends outside the window ends with the window's blur.
    ["pointerup", "pointercancel", "contextmenu", "keyup", "blur"].forEach(function (type) {
      window.addEventListener(type, function () {
        pressed = null;
      }, type !== "blur");
    });
  }

  /* ---- Secret fields (UI-R-017) ---------------------------------------- */

  /**
   * Show/Hide beside a secret field: a button marked
   * data-secret-toggle="<field id>" (aria-pressed, its word in
   * data-secret-word) switches the field between masked and shown. Every
   * such field masks again when its form is submitted and when the person
   * leaves the page (UI-R-017). Delegated, so swapped-in forms work too.
   * (Settings and the wizard keep their own data-reveal toggles.)
   */
  function showSecret(button, on) {
    var field = document.getElementById(button.getAttribute("data-secret-toggle"));
    if (!field) {
      return;
    }
    field.type = on ? "text" : "password";
    button.setAttribute("aria-pressed", on ? "true" : "false");
    var word = button.querySelector("[data-secret-word]");
    if (word) {
      word.textContent = on ? "Hide" : "Show";
    }
    var use = button.querySelector("use");
    if (use) {
      use.setAttribute("href", (document.body.getAttribute("data-icons") || "") + "#i-" + (on ? "eye-off" : "eye"));
    }
  }

  /** Masks every secret field inside ``root``. */
  function maskSecrets(root) {
    root.querySelectorAll("[data-secret-toggle]").forEach(function (button) {
      showSecret(button, false);
    });
  }

  /** Wires Show/Hide, and masking on submit and on leaving the page. */
  function initSecretToggles() {
    document.addEventListener("click", function (event) {
      var target = event.target.closest ? event.target : event.target.parentElement;
      var button = target && target.closest("[data-secret-toggle]");
      if (button) {
        showSecret(button, button.getAttribute("aria-pressed") !== "true");
      }
    });
    document.addEventListener("submit", function (event) {
      maskSecrets(event.target);
    }, true);
    window.addEventListener("pagehide", function () {
      maskSecrets(document);
    });
  }

  /* ---- Reveal (credential-store spec, "Display and reveal") ------------ */

  // What the person is told while the value is being fetched, and when
  // it is hidden again on leaving the page.
  var REVEALING = "Revealing…";
  var HIDDEN_ON_LEAVING = "Hidden again when you left the page.";

  // The page's one Reveal: the token of the latest request (an answer
  // carrying an older one is dropped), its AbortController, the form and
  // line of the one still out (``revealIdle``), and the timer that hides a
  // shown value. abandonReveal() moves the token on, so a request still
  // pending when the page is left or the value hidden can never show
  // anything: only another deliberate Reveal can.
  var reveal = { token: 0, controller: null, form: null, line: null, timer: null };

  /** Shows one step of a Reveal panel and hides the others. */
  function revealStep(panel, name) {
    panel.querySelectorAll("[data-reveal-step]").forEach(function (el) {
      el.hidden = el.getAttribute("data-reveal-step") !== name;
    });
  }

  /**
   * Ends the pending Reveal's busy state, if one is out. Its form is the
   * one noted when it was sent, so it ends wherever that form is now: its
   * panel may have left the page.
   */
  function revealIdle() {
    var form = reveal.form;
    reveal.form = null;
    reveal.controller = null;
    if (form) {
      removeReason(form, "busy");
      form.querySelectorAll("button[type=submit]").forEach(function (button) {
        button.removeAttribute("aria-busy");
      });
    }
  }

  /**
   * Abandons the pending Reveal, if one is out: its request is aborted, an
   * answer that still comes is dropped, and its "Revealing…" goes.
   */
  function abandonReveal() {
    reveal.token += 1;
    if (!reveal.form) {
      return;
    }
    if (reveal.controller) {
      reveal.controller.abort();
    }
    revealIdle();
    say(reveal.line, "");
  }

  /**
   * Clears every revealed value on the page and abandons a pending Reveal
   * (``abandonReveal``). Each panel goes back to "Reveal"; one that showed
   * a value says why in ``words``. The value lived only in the input's
   * value property, so nothing of it is left in the DOM.
   */
  function hideRevealed(words) {
    abandonReveal();
    window.clearTimeout(reveal.timer);
    reveal.timer = null;
    document.querySelectorAll("[data-reveal-secret]").forEach(function (panel) {
      var shown = panel.querySelector('[data-reveal-step="shown"]');
      panel.querySelectorAll("[data-reveal-value]").forEach(function (input) {
        input.value = "";
      });
      maskSecrets(panel);
      if (shown && !shown.hidden) {
        revealStep(panel, "ready");
        say(panel.querySelector("[data-reveal-status]"), words);
      }
    });
  }

  /**
   * The credential page's Reveal panel (data-reveal-secret). Its steps
   * (data-reveal-step: ready, shown) are both in the page; one is shown.
   * "Reveal" POSTs in place (data-reveal-form, one request at a time);
   * only that answer, JSON with no-store, carries the value, which goes
   * into the read-only password field's value (never an attribute, so the
   * page's HTML never holds it) and shows the "shown" step. There is no
   * fresh sign-in step (SEC-R-001, docs/specs/security/spec.md).
   *
   * Delegated from the document, with the panel found from the form, so a
   * panel swapped in later (a refused Delete re-renders the credential
   * page's region) works the same. Whatever panel holds a value is
   * cleared, and a pending Reveal abandoned, after data-reveal-seconds,
   * when the person leaves the page (pagehide) and when the page comes
   * back from the back/forward cache (pageshow, persisted), which the
   * panel says in words.
   */
  function initReveal() {
    document.addEventListener("submit", function (event) {
      var form = event.target;
      var panel = form.matches && form.matches("form[data-reveal-form]") ? form.closest("[data-reveal-secret]") : null;
      if (!panel) {
        return;
      }
      event.preventDefault();
      var button = form.querySelector("button[type=submit]");
      var input = panel.querySelector("[data-reveal-value]");
      var line = panel.querySelector("[data-reveal-status]");
      // Unavailable (busy, maintenance; UI-R-013): nothing to do.
      if (!input || reasonsOf(form).length || reasonsOf(button).length || button.getAttribute("aria-disabled") === "true") {
        return;
      }
      var seconds = Number(panel.getAttribute("data-reveal-seconds")) || 60;
      abandonReveal(); // one at a time: another panel's, still out, goes
      var token = reveal.token;
      var controller = typeof AbortController === "function" ? new AbortController() : null;
      reveal.controller = controller;
      reveal.form = form;
      reveal.line = line;
      addReason(form, "busy");
      button.setAttribute("aria-busy", "true");
      say(line, REVEALING, "working");
      var headers = {};
      headers[INPLACE_HEADER] = "1";
      /**
       * This Reveal's continuations (``whileLive``): each runs only while
       * it is still the page's latest Reveal, so one abandoned meanwhile
       * (the page left, the value hidden) never sends or shows anything.
       */
      function live(fn, dead) {
        return whileLive(function () {
          return token === reveal.token;
        }, fn, dead);
      }
      /**
       * The Reveal POST, built from the form as it is now: sendFresh may
       * have refreshed its CSRF token (a sign-in in another tab rotates
       * it) before sending it again.
       */
      var request = live(function () {
        return send(form.getAttribute("action"), { method: "POST", body: new FormData(form), headers: headers, credentials: "same-origin", redirect: "manual", cache: "no-store", signal: controller ? controller.signal : undefined });
      }, null);
      sendFresh(request)
        .then(live(function (response) {
          if (!response) {
            // Nothing was sent, or nothing of it may be shown: the session
            // ended, or is another account's (the page's warning says how
            // to go on).
            revealIdle();
            say(line, otherAccount ? OTHER_ACCOUNT : "Your session ended.", "error");
            return;
          }
          return jsonOf(response).then(live(function (data) {
            revealIdle();
            if (response.ok && data && typeof data.value === "string") {
              input.value = data.value;
              revealStep(panel, "shown");
              say(line, "Revealed. It is hidden again after " + seconds + " seconds, or when you leave this page.", "ok");
              panel.querySelector('[data-reveal-step="shown"] [data-secret-toggle]').focus();
              reveal.timer = window.setTimeout(function () {
                hideRevealed("Hidden again after " + seconds + " seconds. Select Reveal to see it again.");
              }, seconds * 1000);
              return;
            }
            var words = data ? refusalWords(response.status, data, false) : { text: UNEXPECTED, kind: "error" };
            say(line, words.text, words.kind);
            if (response.status === 503 && data && data.error === "maintenance") {
              revalidate();
            }
          }));
        }))
        .catch(live(function () {
          revealIdle();
          say(line, NO_ANSWER, "error");
        }));
    });
    window.addEventListener("pagehide", function () {
      hideRevealed(HIDDEN_ON_LEAVING);
    });
    window.addEventListener("pageshow", function (event) {
      if (event.persisted) {
        hideRevealed(HIDDEN_ON_LEAVING);
      }
    });
  }

  // What a page's own script (components/wizard.js) shares with this one:
  // a reason it adds or removes (UI-R-013) and the words it writes on a
  // status line show exactly as this file's own. Scripts load deferred in
  // document order, so a page script that follows sync.js finds it.
  // logs.js also reads through read() and localizes the rows it adds
  // (enhance).
  window.ParishKitSync = {
    addReason: addReason, removeReason: removeReason, hasReason: hasReason, say: say,
    hint: hint, quiet: quiet,
    outcome: outcomeOf, moveOutcome: moveOutcome, lineText: lineText, lineParts: lineParts,
    announce: announce, statusLine: statusLineOf,
    submit: submit, actorOf: actorOf, focusKey: focusKey, byFocusKey: byFocusKey,
    modalDialog: modalDialog, openDialog: openDialog, focusable: focusable,
    hold: holdFields, release: release, refocus: refocus, read: read, passive: passive, endedWords: endedWords,
    enhance: enhance
  };

  initPolls(); // first: it notes each region as the server drew it
  initAppearance();
  initSignIn();
  initFreshTokenForms();
  initPointerControls();
  initInplaceForms();
  initMaintenance();
  initDescriptions();
  initGates();
  initDialogs();
  initSecretToggles();
  initReveal();
  enhance(document);
  initialFocus();
})();
