/*
 * The Family form's session (#2648): presence, the answer-free keepalive,
 * the session-ending warning in the bar along the screen's bottom and the
 * ended screen's reason, in family.html (Admin uses session-v1.js).
 *
 * Loaded with defer before family-v1.js, it talks to that script only by
 * document events: "stewardship:family-finished" (from it: submitted),
 * "stewardship:family-refused" (from it: a form load or Submit got a 403)
 * and "stewardship:family-expired" (to it: the session ended; it empties
 * the form and shows the ended screen).
 *
 * The warning (#3086, the parishioner-portal spec) shows five minutes
 * before the nearer deadline, counting down in whole minutes; before the
 * idle deadline its Stay signed in sends the keepalive at once, and before
 * the four-hour limit, which nothing extends, it has no button.
 */
(() => {
  "use strict";
  const session = document.querySelector("[data-family-session]");
  if (!session) return;
  const WARN_MS = 5 * 60 * 1000;
  // The automatic keepalive's pacing (architecture spec). One that fails
  // or hangs is retried after RETRY_MS when five minutes would run into the
  // warning or past the session's end; the server paces only successful
  // renewals.
  const KEEPALIVE_MS = 5 * 60 * 1000;
  const RETRY_MS = 30 * 1000;
  // The tab's clock trails the server's by the page's load time, long on a
  // slow phone, so a refusal this near a deadline counts as that deadline.
  const GRACE_MS = 60 * 1000;
  // A hung connection (a phone that changed networks) must stop neither the
  // keepalive nor presence (#3785). A keepalive with no whole answer in
  // LIMIT_MS is no longer waited for, but runs on, since a slow server may
  // have renewed the session already: its late answer still counts. Until
  // one is answered, more follow (see retryDue). At most OPEN_MAX are out,
  // and one older than DEAD_MS is dead: the proxy gives up on the server
  // after 380 seconds. A presence beat is ended at its limit, and each one
  // after that gets twice as long, up to LIMIT_MAX_MS, until one is answered.
  const LIMIT_MS = 30 * 1000;
  const LIMIT_MAX_MS = 4 * 60 * 1000;
  const OPEN_MAX = 4;
  const DEAD_MS = 385 * 1000;
  // The server's idle time (session_policy.py's FAMILY_IDLE).
  const IDLE_MS = 60 * 60 * 1000;
  // A press inside the warning's box this soon after it appears or closes
  // is swallowed (the named exception in the UI conventions spec).
  const GUARD_MS = 500;
  const warning = document.getElementById("session-warning");
  const expired = document.getElementById("session-expired");
  const text = warning.querySelector("[data-session-warning-text]");
  const stay = warning.querySelector("[data-session-stay]");
  const stayWorking = warning.querySelector("[data-session-stay-working]");
  const stayError = warning.querySelector("[data-session-stay-error]");
  const announce = document.querySelector("[data-session-announce]");
  const csrf = document.querySelector('input[name="csrfmiddlewaretoken"]');
  const offset = Date.parse(session.dataset.serverNow) - Date.now();
  const absolute = Date.parse(session.dataset.absoluteDeadline);
  // Never past the limit (as the server clamps it), so the limit binds
  // exactly when deadline >= absolute.
  let deadline = Math.min(Date.parse(session.dataset.idleDeadline), absolute);
  const valid = [offset, deadline, absolute].every(Number.isFinite);
  let dirty = false, lastAttempt = Date.now();
  let expiryAnnounced = false, familyFinished = false;
  // What the polite status last said: the warning's kind and minutes.
  let spokenKind = null, spokenCount = null;
  // Where focus was before Stay signed in, to return it there.
  let focusBefore = null;
  // The press guard's box and end, and whether this press is swallowed.
  let guardBox = null, guardUntil = 0, swallowing = false;

  function speak(words) {
    if (announce) announce.textContent = words;
  }
  function pad() {
    // The scroll padding clears the whole bar, so a focused field is never
    // under it (WCAG 2.4.11): the button row, on two lines with larger text
    // on a phone (#3097), and the warning while it shows. Then a line of
    // the field's error (1.5rem), and half a 2.75rem field: Safari brings
    // only a text field's caret, at its middle, into view, not its foot.
    // Never less than the sheet's 6rem. Set in pixels, from the root's text
    // size as it is now: in Safari a rem in the root's own padding did not
    // follow larger text, which left a field under a two-line row.
    const root = document.documentElement;
    const rem = parseFloat(getComputedStyle(root).fontSize);
    root.style.scrollPaddingBottom =
      Math.max(6 * rem, warning.parentElement.offsetHeight + 2.875 * rem) + "px";
  }
  function guard() {
    guardBox = warning.getBoundingClientRect();
    guardUntil = Date.now() + GUARD_MS;
  }
  function showWarning(shown) {
    // Show or hide the warning; either change starts the press guard.
    if (shown === !warning.hidden) return;
    if (!shown) guard();
    warning.hidden = !shown;
    if (shown) guard();
    else {
      stayWorking.hidden = stayError.hidden = true;
      spokenKind = spokenCount = null;
      speak("");
    }
    pad();
  }
  function swallow(event) {
    // A pointer press starting in the guarded box while the guard runs is
    // swallowed whole, before any other listener; never a keyboard click.
    if (event.type === "pointerdown") {
      const box = guardBox;
      swallowing = Boolean(box) && Date.now() < guardUntil &&
        event.clientX >= box.left && event.clientX <= box.right &&
        event.clientY >= box.top && event.clientY <= box.bottom;
    } else if (event.type === "click" && event.detail === 0) return;
    if (!swallowing) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    if (event.type === "click") swallowing = false;
  }
  ["pointerdown", "mousedown", "pointerup", "mouseup", "click"].forEach((type) => {
    window.addEventListener(type, swallow, true);
  });
  // The padding follows the bar: the row as it is drawn and reflows, the
  // warning's working and error lines, a rotation or a resize.
  if ("ResizeObserver" in window) new ResizeObserver(pad).observe(warning.parentElement);
  document.addEventListener("stewardship:family-finished", () => {
    if (!session.hasAttribute("data-family-session")) return;
    familyFinished = true;
    showWarning(false);
    expired.hidden = true;
  });

  const now = () => Date.now() + offset;
  const limited = () => deadline >= absolute;

  function minutes(ms) {
    // "5 minutes", rounded up, as session-v1.js says it.
    const count = Math.max(1, Math.ceil(ms / 60000));
    return count === 1 ? "1 minute" : `${count} minutes`;
  }

  function ended(cause) {
    // Show ``cause``'s reason (idle, limit or other) on the ended screen,
    // then tell family-v1.js once.
    if (familyFinished) return;
    if (!expired.hasAttribute("data-expired")) {
      expired.dataset.expired = "";
      for (const reason of expired.querySelectorAll("[data-session-ended]")) {
        reason.hidden = reason.dataset.sessionEnded !== cause;
      }
    }
    showWarning(false);
    expired.hidden = false;
    if (!expiryAnnounced) {
      expiryAnnounced = true;
      document.dispatchEvent(new Event("stewardship:family-expired"));
    }
  }

  // A 403 from presence, keepalive, a form load or Submit: the server has
  // ended the session, before its timer if far from a deadline (such as an
  // Open form opener who lost Open form, #3036), so show the ended screen
  // now. Presence keeps beating after any end: a refused load or Submit
  // records nothing, a refused beat does (reports spec, "Open form").
  // Registered before the deadlines are checked, so unreadable ones still
  // give a reason: the server's.
  function refused() {
    if (familyFinished || expired.hasAttribute("data-expired")) {
      ended(null);
      return;
    }
    const left = valid ? deadline - now() : Infinity;
    ended(left > GRACE_MS ? "other" : limited() ? "limit" : "idle");
  }
  document.addEventListener("stewardship:family-refused", refused);
  if (!valid) return;

  let familyPresencePending = false, beatsEnded = 0; // since one was answered
  async function familyPresence() {
    if (familyFinished || !session.hasAttribute("data-family-session") || document.hidden ||
        familyPresencePending || !csrf || now() >= deadline) return;
    familyPresencePending = true;
    // A window timer, not AbortSignal.timeout, so a test's fake clock can
    // run it out.
    const stop = new AbortController(), sent = Date.now();
    const limit = Math.min(LIMIT_MS * 2 ** beatsEnded, LIMIT_MAX_MS);
    const timer = window.setTimeout(() => {
      beatsEnded += 1;
      console.warn("Stewardship: ended the presence beat: no whole answer, " +
        `limit ${limit} ms, elapsed ${Date.now() - sent} ms.`);
      stop.abort();
    }, limit);
    try {
      const response = await fetch("/family/presence", {
        method: "POST", credentials: "same-origin", cache: "no-store", signal: stop.signal,
        headers: {"X-CSRFToken": csrf.value, "Content-Type": "application/x-www-form-urlencoded"},
        body: new URLSearchParams({section: session.dataset.presenceSection || "welcome"})
      });
      beatsEnded = 0;
      if (response.status === 403) refused();
    } catch {
      // Presence failure neither renews the session nor replays any form values.
    } finally {
      window.clearTimeout(timer);
      familyPresencePending = false;
    }
  }
  if (session.hasAttribute("data-family-session")) {
    familyPresence();
    window.setInterval(familyPresence, 30000);
  }

  // The keepalives still out, oldest first. ``main`` is the scheduled one,
  // which holds the next scheduled one back until it is answered, has failed
  // or is dead. ``answered``: whether it, or one sent since, brought a
  // deadline. ``waited``: the wait for the last one sent, at most LIMIT_MS.
  const open = [];
  let main = null, mainSent = 0, mainFailed = false, answered = true;
  let retryRenewed = 0, asked = false;
  let waited = null, waitEnded = 0, endWait = () => {};

  function pace() {
    // The server renews once in five minutes. If the scheduled keepalive
    // failed, a retry may have brought the renewal: then the next scheduled
    // one counts from that, or the server would not renew for it.
    if (mainFailed) lastAttempt = Math.max(lastAttempt, retryRenewed);
  }
  async function answerTo(one) {
    // One keepalive to its whole answer, however late: true once its
    // deadline is adopted. A 403 is final and ends the session, unless the
    // form was submitted; no later answer brings an ended screen back.
    const response = await fetch("/family/keepalive", {
      method: "POST", credentials: "same-origin", cache: "no-store", signal: one.stop.signal,
      headers: {"X-CSRFToken": csrf.value, "Accept": "application/json"}
    });
    if (response.status === 403) refused();
    if (!response.ok) return false;
    const next = Date.parse((await response.json()).idle_deadline);
    if (!Number.isFinite(next)) return false;
    // Never earlier: an old answer can come after a newer one.
    deadline = Math.max(deadline, Math.min(next, absolute));
    if (one.sent >= mainSent) answered = true;
    const renewal = next - IDLE_MS - offset;
    if (one !== main) retryRenewed = Math.min(one.sent, renewal);
    else if (!asked && next < absolute && renewal < one.sent &&
        one.sent - renewal < KEEPALIVE_MS) {
      // The server had renewed less than five minutes before (for a retry
      // or a press), so it didn't renew for this one: ask once more when it
      // will, once for each interaction, so an idle page still ends.
      dirty = asked = true;
      lastAttempt = renewal;
    }
    pace();
    return true;
  }
  function send() {
    // Send one keepalive and start the wait for it. With OPEN_MAX out it
    // takes the place of the second oldest: the oldest is the next to be
    // answered, unless it is dead. The scheduled one always stays.
    if (open.length >= OPEN_MAX) {
      const first = Date.now() - open[0].sent >= DEAD_MS ? 0 : 1;
      const [old] = open.splice(open.findIndex((one, i) => i >= first && one !== main), 1);
      console.warn("Stewardship: ended a keepalive: no whole answer, " +
        `elapsed ${Date.now() - old.sent} ms, ${OPEN_MAX} were out.`);
      old.stop.abort();
    }
    const one = {sent: Date.now(), stop: new AbortController()};
    open.push(one);
    const wait = waited = new Promise((done) => { endWait = done; }).then((ok) => {
      window.clearTimeout(timer);
      // Ending it can have started the next wait already.
      if (waited === wait) waited = null;
      waitEnded = Date.now();
      return ok;
    });
    const stopWaiting = endWait;
    const timer = window.setTimeout(() => {
      console.warn("Stewardship: ended the wait for a keepalive: no whole answer, " +
        `limit ${LIMIT_MS} ms, elapsed ${Date.now() - one.sent} ms.`);
      stopWaiting(false);
    }, LIMIT_MS);
    answerTo(one).catch(() => false).then((ok) => {
      if (open.includes(one)) open.splice(open.indexOf(one), 1);
      stopWaiting(ok);
      if (one === main) {
        main = null;
        if (!ok) {
          // The claim is kept for another, soon while the warning shows.
          dirty = mainFailed = true;
          pace();
          if (!warning.hidden) lastAttempt = Date.now() - KEEPALIVE_MS + RETRY_MS;
        }
      }
      if (ok) renewed();
      else tick();
    });
    return wait;
  }
  function schedule() {
    // The scheduled keepalive: it carries every interaction until now.
    dirty = answered = mainFailed = false;
    retryRenewed = 0;
    lastAttempt = mainSent = Date.now();
    const wait = send();
    main = open.at(-1);
    return wait;
  }
  function renewed() {
    // An answer moved the deadline, perhaps long after Stay signed in gave
    // up on it: end any wait, drop the error and close the warning.
    endWait(true);
    if (familyFinished || expired.hasAttribute("data-expired")) return;
    stayError.hidden = true;
    const focused = document.activeElement === stay;
    tick();
    if (focused && (warning.hidden || stay.hidden)) focusBack();
  }
  function retryDue(remaining) {
    // Whether to ask again while the scheduled keepalive has no answer:
    // 30 seconds after the last wait, once the next scheduled one would run
    // into the warning. Only within five minutes of the scheduled one: until
    // then the server, if it took that one, just repeats its deadline, so a
    // retry never uses up the renewal that later typing needs.
    return !answered && !waited && remaining <= WARN_MS + KEEPALIVE_MS &&
      Date.now() - waitEnded >= RETRY_MS && Date.now() - mainSent < KEEPALIVE_MS;
  }

  function render(remaining) {
    // The warning's words, in whole minutes. The polite status says them
    // whole when the warning appears or changes kind, then only "N minutes
    // left." each minute (#3086).
    const limit = limited();
    const kind = limit ? "limit" : "idle";
    const count = minutes(remaining);
    const words = (limit ? text.dataset.absoluteText : text.dataset.idleText)
      .replace("{time}", count);
    text.textContent = words;
    stay.hidden = limit;
    if (kind !== spokenKind) speak(words);
    else if (count !== spokenCount) speak(text.dataset.leftText.replace("{time}", count));
    spokenKind = kind;
    spokenCount = count;
  }

  // Polling, focus and visibility do not imply activity. The empty server-side
  // keepalive is explicitly an untrusted claim, capped there too at five minutes.
  ["input", "keydown", "pointerdown"].forEach((event) => {
    document.addEventListener(event, () => { dirty = true; asked = false; }, {passive: true});
  });
  function tick() {
    if (familyFinished) return;
    const remaining = deadline - now();
    // Once the form has ended the session, keep the ended screen shown.
    if (expired.hasAttribute("data-expired")) {
      showWarning(false);
      expired.hidden = false;
      return;
    }
    if (remaining <= 0) {
      if (session.hasAttribute("data-family-session")) {
        ended(limited() ? "limit" : "idle");
      }
      return;
    }
    const warn = remaining <= WARN_MS;
    if (warn) render(remaining);
    showWarning(warn);
    if (main && Date.now() - main.sent >= DEAD_MS) {
      main = null;
      mainFailed = true;
      if (!answered) dirty = true;
      pace();
    }
    if (!session.hasAttribute("data-family-session") || document.hidden || !csrf) return;
    if (dirty && !main && Date.now() - lastAttempt >= KEEPALIVE_MS) schedule();
    else if (retryDue(remaining)) send();
  }

  stay.addEventListener("focus", (event) => {
    // Null included, so focus never returns to a stale field (#3086).
    if (!event.relatedTarget || !warning.contains(event.relatedTarget)) {
      focusBefore = event.relatedTarget;
    }
  });
  function focusBack() {
    // Focus back to where it was before Stay signed in, or the heading.
    const back = focusBefore?.isConnected && !focusBefore.closest("[hidden]") ? focusBefore :
      document.querySelector("#family-flow [data-page]:not([hidden]) h1") ||
      document.querySelector("#family-flow h1");
    back?.focus({preventScroll: true});
  }
  stay.addEventListener("click", async () => {
    // Stay signed in: the keepalive at once (the server still paces it), or
    // the wait for one sent less than LIMIT_MS ago. While it runs the button
    // is busy, and the working line above it (UI-R-023), like the error
    // line, grows the bar upwards, so the button stays put. On success
    // renewed() closes the warning, or it loses the button once the limit
    // binds; focus, if it was on the button, goes back.
    if (!csrf || stay.getAttribute("aria-disabled") === "true") return;
    stay.setAttribute("aria-disabled", "true");
    stay.setAttribute("aria-busy", "true");
    stayError.hidden = true;
    stayWorking.hidden = false;
    speak(stayWorking.textContent.trim());
    const ok = await (waited || (main ? send() : schedule()));
    stay.removeAttribute("aria-disabled");
    stay.removeAttribute("aria-busy");
    stayWorking.hidden = true;
    if (ok || familyFinished || expired.hasAttribute("data-expired")) return;
    stayError.hidden = false;
    speak(stayError.textContent);
  });
  tick();
  window.setInterval(tick, 15000);
})();
