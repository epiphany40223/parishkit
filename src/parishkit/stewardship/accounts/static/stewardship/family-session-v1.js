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
  // while the warning shows is retried after RETRY_MS, since five minutes
  // would outlast the session; the server paces only successful renewals.
  const KEEPALIVE_MS = 5 * 60 * 1000;
  const RETRY_MS = 30 * 1000;
  // The tab's clock trails the server's by the page's load time, long on a
  // slow phone, so a refusal this near a deadline counts as that deadline.
  const GRACE_MS = 60 * 1000;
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
  let dirty = false, inflight = null, lastAttempt = Date.now();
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

  let familyPresencePending = false;
  async function familyPresence() {
    if (familyFinished || !session.hasAttribute("data-family-session") || document.hidden ||
        familyPresencePending || !csrf || now() >= deadline) return;
    familyPresencePending = true;
    try {
      const response = await fetch("/family/presence", {
        method: "POST", credentials: "same-origin", cache: "no-store",
        headers: {"X-CSRFToken": csrf.value, "Content-Type": "application/x-www-form-urlencoded"},
        body: new URLSearchParams({section: session.dataset.presenceSection || "welcome"})
      });
      if (response.status === 403) refused();
    } catch {
      // Presence failure neither renews the session nor replays any form values.
    } finally { familyPresencePending = false; }
  }
  if (session.hasAttribute("data-family-session")) {
    familyPresence();
    window.setInterval(familyPresence, 30000);
  }

  async function renew() {
    // Send the empty keepalive and adopt its deadline: true on success; a
    // 403 ends the session; a failure never moves the deadline and keeps
    // the claim for a retry (sooner while the warning shows).
    dirty = false;
    lastAttempt = Date.now();
    try {
      const response = await fetch("/family/keepalive", {
        method: "POST", credentials: "same-origin", cache: "no-store",
        headers: {"X-CSRFToken": csrf.value, "Accept": "application/json"}
      });
      if (response.ok) {
        const next = Date.parse((await response.json()).idle_deadline);
        if (!Number.isFinite(next)) throw new Error("Invalid activity response");
        deadline = Math.min(next, absolute);
        return true;
      }
      if (response.status === 403) {
        refused();
        return false;
      }
    } catch {
      // Kept for the retry below.
    }
    dirty = true;
    if (!warning.hidden) lastAttempt = Date.now() - KEEPALIVE_MS + RETRY_MS;
    return false;
  }
  function keepalive() {
    // One at a time: a Stay signed in press during an automatic keepalive
    // shares its answer.
    if (!inflight) inflight = renew().finally(() => { inflight = null; });
    return inflight;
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
    document.addEventListener(event, () => { dirty = true; }, {passive: true});
  });
  async function tick() {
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
    if (!session.hasAttribute("data-family-session") ||
        !dirty || inflight || document.hidden || !csrf ||
        Date.now() - lastAttempt < KEEPALIVE_MS) return;
    await keepalive();
    if (!familyFinished && !expired.hasAttribute("data-expired")) tick();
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
    // Stay signed in: the keepalive at once (the server still paces it).
    // While it runs the button is busy, and the working line above it
    // (UI-R-023), like the error line, grows the bar upwards, so the button
    // stays put. On success the warning closes, or loses the button once
    // the limit binds; focus, if it was on the button, goes back.
    if (!csrf || stay.getAttribute("aria-disabled") === "true") return;
    stay.setAttribute("aria-disabled", "true");
    stay.setAttribute("aria-busy", "true");
    stayError.hidden = true;
    stayWorking.hidden = false;
    speak(stayWorking.textContent.trim());
    const ok = await keepalive();
    stay.removeAttribute("aria-disabled");
    stay.removeAttribute("aria-busy");
    stayWorking.hidden = true;
    if (familyFinished || expired.hasAttribute("data-expired")) return;
    if (!ok) {
      stayError.hidden = false;
      speak(stayError.textContent);
      return;
    }
    const focused = document.activeElement === stay;
    await tick();
    if (focused && (warning.hidden || stay.hidden)) focusBack();
  });
  tick();
  window.setInterval(tick, 15000);
})();
