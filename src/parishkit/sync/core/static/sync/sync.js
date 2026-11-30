/*
 * ParishKit Sync page behaviour shared by every page (#2436, #2212).
 *
 * - The navigation drawer below 60rem (focus moves into it and the page
 *   behind is inert while it is open; Escape, the menu button or a click on
 *   the scrim closes it).
 * - The Appearance switch and the sign-in button's working state.
 * - The in-place helper of docs/specs/sync/ui/spec.md, "The in-place
 *   helper": controls marked data-inplace act without leaving the page
 *   (UI-R-010), controls are unavailable with a reason while an update
 *   installs (UI-R-013), and a session that ended is reported in place
 *   without losing edits. Self-updating regions (data-poll) arrive with
 *   #2460.
 *
 * No dependencies and no build step (UI-S-002). Pages carry no inline
 * script (UI-S-001): the values this file needs (the icon sprite's address,
 * the sign-in address) travel as data attributes on <body>.
 *
 * The server side of the helper is parishkit.sync.inplace. The contract:
 *   request  X-ParishKit-Inplace: 1     on every submission the helper sends;
 *            X-ParishKit-Region: <id>   the region the control updates;
 *            X-ParishKit-Read: passive  on the state re-check (GET), never
 *                                       on a POST (UI-S-003);
 *   response X-ParishKit-Region: <id>   echoed when the body is that
 *                                       region's HTML, which replaces the
 *                                       region's content;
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
   * Opens and closes the sidebar drawer on narrow screens (below 60rem).
   *
   * Opening moves focus to the first control in the drawer, and marks
   * everything else in the shell except the top bar inert, so Tab cycles
   * through the menu button and the drawer and never reaches the page
   * behind the scrim (UI-A-005). The top bar stays above the scrim, so
   * its menu button still closes the drawer. The button, Escape or a
   * click on the scrim closes it and puts focus back on the button. If
   * the window widens past 60rem while the drawer is open, the drawer
   * closes too, so no inert content is left behind on the wide layout.
   */
  function initNavDrawer() {
    var shell = document.querySelector(".shell");
    var toggle = document.querySelector("[data-nav-toggle]");
    if (!shell || !toggle) {
      return;
    }
    var drawer = document.getElementById(toggle.getAttribute("aria-controls")) || shell.querySelector(".sidebar");
    var topbar = toggle.closest(".topbar");
    // The page behind the open drawer: the shell's other regions (main).
    var behind = Array.prototype.filter.call(shell.children, function (el) {
      return el !== drawer && el !== topbar;
    });
    var narrow = window.matchMedia("(width < 60rem)");

    /** Returns true while the drawer is open. */
    function isOpen() {
      return shell.hasAttribute("data-nav-open");
    }
    /** Sets the open state, the button's aria-expanded and the inert page. */
    function setOpen(open) {
      shell.toggleAttribute("data-nav-open", open);
      toggle.setAttribute("aria-expanded", open ? "true" : "false");
      behind.forEach(function (el) {
        el.toggleAttribute("inert", open);
      });
    }
    /** Opens the drawer and moves focus to its first control. */
    function open() {
      setOpen(true);
      var first = drawer.querySelector("a[href], button, input, select, textarea, [tabindex]");
      if (!first) {
        drawer.setAttribute("tabindex", "-1");
        first = drawer;
      }
      first.focus();
    }
    /** Closes the drawer and puts focus back on the menu button. */
    function close() {
      setOpen(false);
      toggle.focus();
    }

    toggle.addEventListener("click", function () {
      if (isOpen()) {
        close();
      } else {
        open();
      }
    });
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && isOpen()) {
        close();
      }
    });
    // The scrim behind the open drawer is the shell's ::after, so a click
    // on it targets the shell itself.
    shell.addEventListener("click", function (event) {
      if (event.target === shell && isOpen()) {
        close();
      }
    });
    // Widening past 60rem shows the sidebar in place and hides the menu
    // button, so close without moving focus (the button is not shown).
    narrow.addEventListener("change", function () {
      if (!narrow.matches && isOpen()) {
        setOpen(false);
      }
    });
  }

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
      return fetch(form.getAttribute("action"), { method: "POST", body: body, headers: headers, credentials: "same-origin", redirect: "manual" });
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
            return "ended"; // still signed out: nothing was sent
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
                  return saved_(again) ? "saved" : "failed";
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
              say(status, "Not saved: your session ended. " + NAMES[saved] + " is back; sign in again in the new tab, then choose again.", "error");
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
   * be refused and Sign out would leave the person signed in. When the form
   * is submitted, the token is refreshed (the same shared refresh the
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
  var STATUS_HEADER = "X-ParishKit-Status";
  // How long a save may take before its status line says so (spec: 5 s).
  var STILL_SAVING_MS = 5000;

  // Words for a refusal the server states only by code; a "message" in
  // the server's answer wins over these.
  var REFUSALS = {
    out_of_date: "This page is out of date. Reload the page, then try again.",
    setup_unfinished: "Setup isn't finished. Finish setup, then try again.",
    not_found: "This no longer exists; someone may have deleted it.",
    maintenance: "Changes are paused while Sync installs an update."
  };
  var NO_ANSWER = "The server didn't answer. Check the page, then try again in a moment.";
  var UNEXPECTED = "Sync couldn't finish this. Reload the page, then try again.";
  var SESSION_ENDED_SAVE = "Not saved: your session ended. Sign in again in the new tab, then select Save.";
  var SIGN_IN_FIRST = "Not saved: sign in again first.";

  // Why a control or form is unavailable (UI-R-013), as tokens in its
  // data-unavailable attribute, highest priority first: "busy" (its request
  // is out), "maintenance" (an update installs) and "prerequisite" (the
  // server rendered it unavailable with a reason of its own). Each is added
  // and removed on its own; recompute() derives what the page shows.
  var REASONS = ["busy", "maintenance", "prerequisite"];

  // The maintenance watch: while the page shows an update installing, the
  // state is re-read passively every 10 s, backing off to 30 s, until it
  // ends or the session ends.
  var WATCH_FAST_MS = 10000;
  var WATCH_SLOW_MS = 30000;
  var watchTimer = null;
  var watchDelay = WATCH_FAST_MS;

  var ended = false; // True once a request learned the session ended.
  var LINE_ID = "unavailable-reason-";
  var lineCounter = 0;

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

  /**
   * Writes a status line: words, with the family spinner while working or
   * the outcome's icon otherwise (UI-R-022, UI-R-023). The line's colour
   * class follows the kind. A missing line is ignored, so a control
   * without one still works.
   */
  function say(line, text, kind) {
    if (!line) {
      return;
    }
    line.textContent = "";
    line.classList.remove("status-ok", "status-warn", "status-error");
    if (kind === "working") {
      var spinner = document.createElement("span");
      spinner.className = "spinner";
      spinner.setAttribute("aria-hidden", "true");
      line.appendChild(spinner);
    } else if (kind === "ok") {
      line.classList.add("status-ok");
      line.appendChild(icon("ok"));
    } else if (kind === "warn") {
      line.classList.add("status-warn");
      line.appendChild(icon("warning"));
    } else if (kind === "error") {
      line.classList.add("status-error");
      line.appendChild(icon("error"));
    } else if (kind === "lock") {
      line.appendChild(icon("lock"));
    }
    line.appendChild(document.createTextNode(text));
  }

  /** The status line a control names (data-inplace-status, else aria-describedby). */
  function statusLineOf(control) {
    var id = control.getAttribute("data-inplace-status") || (control.getAttribute("aria-describedby") || "").split(" ")[0];
    return id ? document.getElementById(id) : null;
  }

  /** The control's status line, created after it (and described by it) if it has none. */
  function ensureLine(control) {
    var line = statusLineOf(control);
    if (!line) {
      line = document.createElement("p");
      line.className = "status-line";
      line.id = LINE_ID + (lineCounter += 1);
      control.insertAdjacentElement("afterend", line);
    }
    var described = (control.getAttribute("aria-describedby") || "").split(" ").filter(Boolean);
    if (described.indexOf(line.id) < 0) {
      described.push(line.id);
      control.setAttribute("aria-describedby", described.join(" "));
    }
    return line;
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

  /** Stores the list back; no reasons means no attribute. */
  function setReasons(el, reasons) {
    if (reasons.length) {
      el.setAttribute("data-unavailable", reasons.join(" "));
    } else {
      el.removeAttribute("data-unavailable");
    }
  }

  /** Adds one reason (others untouched) and shows the result. */
  function addReason(el, reason) {
    var reasons = reasonsOf(el);
    if (reasons.indexOf(reason) < 0) {
      reasons.push(reason);
      setReasons(el, reasons);
    }
    recompute(el);
  }

  /** Removes one reason (others untouched) and shows the result. */
  function removeReason(el, reason) {
    setReasons(el, reasonsOf(el).filter(function (other) {
      return other !== reason;
    }));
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
    return el.getAttribute("data-reason-prerequisite") || "";
  }

  /**
   * Remembers a server-rendered prerequisite's words, once, so they come
   * back after a higher-priority reason lifts. The server's line is left
   * as it is until something else needs the line.
   */
  function rememberPrerequisite(el) {
    if (hasReason(el, "prerequisite") && !el.hasAttribute("data-reason-prerequisite")) {
      var line = statusLineOf(el);
      el.setAttribute("data-reason-prerequisite", line ? line.textContent.trim() : "");
      el.setAttribute("data-shown-reason", "prerequisite");
    }
  }

  /**
   * Derives what the page shows from an element's reasons: aria-disabled
   * while any reason holds, and the highest-priority reason's words on its
   * status line (busy over maintenance over prerequisite). With no reason
   * left, the control is available and a reason line it showed is cleared.
   * A form only carries its tokens.
   */
  function recompute(el) {
    if (el.tagName === "FORM") {
      return;
    }
    var reasons = reasonsOf(el);
    var shown = el.getAttribute("data-shown-reason");
    if (!reasons.length) {
      el.removeAttribute("aria-disabled");
      if (shown) {
        el.removeAttribute("data-shown-reason");
        say(statusLineOf(el), "");
      }
      return;
    }
    el.setAttribute("aria-disabled", "true");
    var top = REASONS.filter(function (reason) {
      return reasons.indexOf(reason) >= 0;
    })[0] || reasons[0];
    if (top === shown) {
      return;
    }
    el.setAttribute("data-shown-reason", top);
    var kind = top === "busy" ? "working" : top === "maintenance" ? "lock" : "";
    say(ensureLine(el), reasonText(el, top), kind);
  }

  /** Prepares every element inside ``root`` that the server rendered unavailable. */
  function initUnavailability(root) {
    root.querySelectorAll("[data-unavailable]").forEach(function (el) {
      rememberPrerequisite(el);
      recompute(el);
    });
  }

  /* ---- Regions --------------------------------------------------------- */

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
   */
  function swap(region, html, focusId) {
    if (region.hasAttribute("data-inplace-hold")) {
      region.style.minHeight = region.getBoundingClientRect().height + "px";
    }
    region.innerHTML = html;
    initUnavailability(region);
    if (document.body.getAttribute("data-maintenance")) {
      lockWithin(region);
    }
    var summary = region.querySelector(".error-summary");
    var target = summary || region.querySelector("[data-inplace-focus]") || (focusId ? document.getElementById(focusId) : null);
    if (target) {
      if (summary && !summary.hasAttribute("tabindex")) {
        summary.setAttribute("tabindex", "-1");
      }
      target.focus({ preventScroll: true });
    }
  }

  /* ---- The session ------------------------------------------------------ */

  /**
   * Reports that the session ended: the maintenance watch stops, and a
   * warning joins the end of the page content, pinned to the bottom of the
   * window so nothing above it moves (UI-R-011). Edits stay where they are.
   */
  function sessionEnded() {
    if (ended) {
      return;
    }
    ended = true;
    stopWatch();
    var when = new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
    var notice = document.createElement("div");
    notice.className = "notice notice-warning session-notice";
    notice.setAttribute("role", "status");
    notice.appendChild(icon("lock"));
    var body = document.createElement("div");
    body.className = "notice-body";
    var title = document.createElement("p");
    title.className = "notice-title";
    title.textContent = "Your session ended. Sign in again to continue.";
    var detail = document.createElement("p");
    detail.textContent = "This page stopped updating at " + when + ". Your unsaved changes are still here; save them after you sign in.";
    body.appendChild(title);
    body.appendChild(detail);
    notice.appendChild(body);
    var link = document.createElement("a");
    link.className = "notice-action";
    link.href = document.body.getAttribute("data-sign-in-url") || "/sign-in/";
    link.target = "_blank";
    link.rel = "noopener";
    link.appendChild(document.createTextNode("Sign in again (opens a new tab)"));
    link.appendChild(icon("external"));
    notice.appendChild(link);
    (document.querySelector(".page") || document.body).appendChild(notice);
  }

  /**
   * The opposite of sessionEnded(), called only when the server has just
   * proved there is a session again (the token endpoint or the state read
   * answered 200): the warning goes.
   */
  function sessionResumed() {
    if (!ended) {
      return;
    }
    ended = false;
    document.querySelectorAll(".session-notice").forEach(function (notice) {
      notice.remove();
    });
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
   * token was obtained.
   */
  function refreshCsrf() {
    var url = document.body.getAttribute("data-csrf-url");
    if (!url) {
      return Promise.resolve(false);
    }
    var headers = {};
    headers[INPLACE_HEADER] = "1";
    return fetch(url, { headers: headers, credentials: "same-origin", redirect: "manual", cache: "no-store" })
      .then(function (response) {
        return jsonOf(response).then(function (data) {
          if (response.status === 401 && data && data.error === "signed_out") {
            sessionEnded();
            return false;
          }
          if (!response.ok || !data || !data.token) {
            return false;
          }
          document.querySelectorAll('input[name="csrfmiddlewaretoken"]').forEach(function (input) {
            input.value = data.token;
          });
          sessionResumed();
          return true;
        });
      })
      .catch(function () {
        return false;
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

  /**
   * Sends one data-inplace form submission with fetch and shows its result
   * in place (UI-R-010): the form and its submitter are busy (one request
   * at a time, never re-sent), the status line reads "Saving…" and, after
   * five seconds, "Still saving…"; the answer replaces the region named by
   * data-inplace-region, fills the status line and puts focus back on the
   * control. A reason that still holds when the request ends (an update
   * started meanwhile) stays on the line instead of the outcome.
   */
  function submitInPlace(form, submitter) {
    if (hasReason(form, "busy")) {
      return;
    }
    var priorEnded = ended; // Whether the session was already known to be over.
    var control = submitter || form;
    var region = regionOf(control, form);
    var line = statusLineOf(control);
    var working = control.getAttribute("data-inplace-working") || form.getAttribute("data-inplace-working") || "Saving…";
    var still = "Still " + working.charAt(0).toLowerCase() + working.slice(1);
    var action = (submitter && submitter.getAttribute("formaction")) || form.getAttribute("action") || window.location.href;
    var method = ((submitter && submitter.getAttribute("formmethod")) || form.getAttribute("method") || "get").toUpperCase();

    /**
     * Builds the request from the form as it is now (the CSRF token may
     * have been refreshed since the last attempt).
     */
    function request() {
      var url = action;
      var body = new FormData(form);
      if (submitter && submitter.name) {
        body.append(submitter.name, submitter.value);
      }
      var options = { method: method, credentials: "same-origin", redirect: "manual", headers: {} };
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
      return fetch(url, options);
    }

    /**
     * Sends the request, or resolves null when it must not be sent. After
     * the session ended, a fresh token is required first: without one
     * (still signed out) nothing is sent and the edits stay. A 403 "out of
     * date" is the CSRF check refusing a stale token: the token is
     * refreshed and the request sent once more; if the refresh finds the
     * session ended instead, that, not the stale 403, is the outcome.
     */
    function send() {
      var first = ended
        ? refreshCsrf().then(function (ok) { return ok ? request() : null; })
        : request();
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

    /** Sets the busy words on the submitter (or the form's line) and shows them. */
    function working_(text) {
      if (submitter) {
        submitter.setAttribute("data-reason-busy", text);
        submitter.removeAttribute("data-shown-reason"); // so the new words show
        recompute(submitter);
      } else {
        say(line, text, "working");
      }
    }

    addReason(form, "busy");
    var spinner = null;
    if (submitter) {
      submitter.setAttribute("aria-busy", "true");
      spinner = document.createElement("span");
      spinner.className = "spinner";
      spinner.setAttribute("aria-hidden", "true");
      submitter.insertBefore(spinner, submitter.firstChild);
      addReason(submitter, "busy");
    }
    working_(working);
    var stillTimer = window.setTimeout(function () {
      working_(still);
    }, STILL_SAVING_MS);

    /** Ends the busy state; whatever other reasons hold stay shown. */
    function done() {
      window.clearTimeout(stillTimer);
      removeReason(form, "busy");
      // The button may have been re-rendered by the swap; only the old
      // one needs restoring.
      if (submitter && submitter.isConnected) {
        submitter.removeAttribute("aria-busy");
        if (spinner && spinner.parentNode === submitter) {
          submitter.removeChild(spinner);
        }
        submitter.removeAttribute("data-reason-busy");
        removeReason(submitter, "busy");
      }
    }

    /**
     * Shows the outcome. A reason that still holds (an update started
     * meanwhile) is said after it on the same line, so the person learns
     * both what happened and why the control is unavailable, and the line
     * stays the control's description (UI-R-013).
     */
    function report(text, kind) {
      var target = (control.id && document.getElementById(control.id)) || control;
      var reasons = target === form ? [] : reasonsOf(target);
      if (reasons.length) {
        var top = REASONS.filter(function (reason) {
          return reasons.indexOf(reason) >= 0;
        })[0];
        target.setAttribute("data-shown-reason", top);
        say(ensureLine(target), text + " " + reasonText(target, top), kind);
        return;
      }
      say(statusLineOf(target) || line, text, kind);
    }

    send()
      .then(function (response) {
        if (!response) {
          done();
          // Nothing was sent: the session ended before (SIGN_IN_FIRST) or
          // the token refresh found it had ended (SESSION_ENDED_SAVE).
          report(ended && document.querySelector(".session-notice") && !priorEnded ? SESSION_ENDED_SAVE : SIGN_IN_FIRST, "error");
          control.focus({ preventScroll: true });
          return;
        }
        var type = response.headers.get("Content-Type") || "";
        if (type.indexOf("application/json") === 0) {
          return response.json().then(function (data) {
            done();
            var words = refusalWords(response.status, data, true);
            report(words.text, words.kind);
            control.focus({ preventScroll: true });
            if (response.status === 503 && data.error === "maintenance") {
              revalidate(); // the barrier is up: show it and watch for its end
            }
          });
        }
        if (region && response.headers.get(REGION_HEADER) === region.id) {
          return response.text().then(function (html) {
            done();
            swap(region, html, control.id);
            report(statusWords(response), response.ok ? "ok" : "error");
          });
        }
        done();
        if (response.status === 204) {
          report(statusWords(response), "ok");
        } else {
          report(UNEXPECTED, "error");
        }
        control.focus({ preventScroll: true });
      })
      .catch(function () {
        done();
        report(NO_ANSWER, "error");
        control.focus({ preventScroll: true });
      });
  }

  /**
   * Routes submissions: a form marked data-inplace, or a button marked
   * data-inplace inside any form, never submits natively, so Enter in a
   * field cannot leave the page and lose edits. An unavailable submitter or
   * form (any reason, or aria-disabled; UI-R-013) sends nothing, from a
   * click or from the keyboard alike: the submit event is where both
   * arrive, for ordinary forms too.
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
      var unavailable = formReasons.length > 0 ||
        (!!submitter && (reasonsOf(submitter).length > 0 || submitter.getAttribute("aria-disabled") === "true"));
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
  }

  /**
   * A tickbox marked data-gates="<id>" is a prerequisite of the control
   * with that id (UI-R-013): the control is unavailable, with the reason
   * the server rendered (data-reason-prerequisite), while the box is
   * unticked. The listener is delegated, so a region swapped in later is
   * covered too; the boxes are read again when the page is shown from the
   * back/forward cache, or after the browser restored a ticked box.
   */
  function initGates() {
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
    /** Matches every box on the page. */
    function gateAll() {
      document.querySelectorAll("input[type=checkbox][data-gates]").forEach(gate);
    }
    document.addEventListener("change", function (event) {
      if (event.target.matches && event.target.matches("input[type=checkbox][data-gates]")) {
        gate(event.target);
      }
    });
    window.addEventListener("pageshow", gateAll);
    gateAll();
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
    // The words may have changed (a new reason): show them again.
    document.querySelectorAll('[data-shown-reason="maintenance"]').forEach(function (el) {
      el.removeAttribute("data-shown-reason");
    });
    lockWithin(document);
    scheduleWatch();
  }

  /**
   * Asks the server, passively, whether changes are paused now. A 200
   * proves the session (sessionResumed) and
   * marks or unmarks the controls and the banner; a 401 signed_out keeps or
   * makes the page ended (UI-S-003). A page rendered without a session (no
   * state address on <body>) asks nothing and never claims a session ended.
   */
  function revalidate() {
    var url = document.body.getAttribute("data-state-url");
    if (!url) {
      return;
    }
    var headers = {};
    headers[READ_HEADER] = "passive";
    fetch(url, { headers: headers, credentials: "same-origin", redirect: "manual", cache: "no-store" })
      .then(function (response) {
        return jsonOf(response).then(function (data) {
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
        // the session; only those two outcomes stop it.
        if (!ended && document.body.getAttribute("data-maintenance")) {
          scheduleWatch();
        }
      });
  }

  // What a page's own script (components/wizard.js) shares with this one:
  // a reason it adds or removes (UI-R-013) and the words it writes on a
  // status line show exactly as this file's own. Scripts load deferred in
  // document order, so a page script that follows sync.js finds it.
  window.ParishKitSync = { addReason: addReason, removeReason: removeReason, say: say };

  initNavDrawer();
  initAppearance();
  initSignIn();
  initFreshTokenForms();
  initInplaceForms();
  initMaintenance();
  initGates();
})();
