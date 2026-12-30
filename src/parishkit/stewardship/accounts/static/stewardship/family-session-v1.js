/*
 * The Family form's session (#2648): presence, the answer-free keepalive,
 * the session-ending warning in the bar along the screen's bottom and the
 * ended screen's reason, in family.html (Admin uses session-v1.js).
 *
 * Loaded with defer before family-v1.js, it talks to that script only by the
 * mark at this file's end and by document events:
 * "stewardship:family-finished" (from it: submitted),
 * "stewardship:family-refused" (from it: a form load or Submit got a 403;
 * its detail is the server's answer, or null),
 * "stewardship:family-signing-out" (from it: a sign-out is on its way)
 * and "stewardship:family-expired" (to it: the session ended; it empties
 * the form and shows the ended screen; its detail is true when the server may
 * still hold the session, so that a sign-out has to end it).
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
  // The automatic keepalive's pacing (architecture spec). One that fails or
  // has no answer in LIMIT_MS is retried after RETRY_MS when five minutes
  // would run into the warning or past the session's end; the server paces
  // only successful renewals. At most OUT_MAX are out at once: a browser may
  // have only six connections to a site, and Submit needs one.
  const KEEPALIVE_MS = 5 * 60 * 1000;
  const RETRY_MS = 30 * 1000;
  const LIMIT_MS = 30 * 1000;
  const OUT_MAX = 4;
  // How long the server keeps a session after a renewal (FAMILY_IDLE).
  const IDLE_MS = 60 * 60 * 1000;
  // A presence beat is ended after this, so a hung one doesn't stop the next.
  const BEAT_MS = 2 * 60 * 1000;
  // The tab's clock trails the server's by the page's load time, long on a
  // slow phone, so a refusal this near a deadline counts as that deadline.
  const GRACE_MS = 60 * 1000;
  // A press inside the warning's box this soon after it appears or closes
  // is swallowed (the named exception in the UI conventions spec).
  const GUARD_MS = 500;
  const warning = document.getElementById("session-warning");
  const expired = document.getElementById("session-expired");
  const text = warning.querySelector("[data-session-warning-text]");
  // The part of the warning that scrolls where there is little room (#4199).
  const scroller = text.parentElement;
  const stay = warning.querySelector("[data-session-stay]");
  const stayWorking = warning.querySelector("[data-session-stay-working]");
  const stayError = warning.querySelector("[data-session-stay-error]");
  const announce = document.querySelector("[data-session-announce]");
  // The notice of the campaign's end, and its words (#3732).
  const closing = document.querySelector("[data-campaign-closing]");
  const closingWords = closing.querySelector("p");
  const csrf = document.querySelector('input[name="csrfmiddlewaretoken"]');
  const offset = Date.parse(session.dataset.serverNow) - Date.now();
  const absolute = Date.parse(session.dataset.absoluteDeadline);
  // Never past the limit (as the server clamps it), so the limit binds
  // exactly when deadline >= absolute.
  let deadline = Math.min(Date.parse(session.dataset.idleDeadline), absolute);
  const valid = [offset, deadline, absolute].every(Number.isFinite);
  // Interactions so far, and how many of them an answered keepalive carried.
  let activity = 0, claimed = 0, lastAttempt = Date.now();
  let expiryAnnounced = false, familyFinished = false;
  // What the polite status last said: the warning's kind and minutes.
  let spokenKind = null, spokenCount = null;
  // Where focus was before the warning took it, to return it there.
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
    // follow larger text, which left a field under a two-line row. Where the
    // bar leaves less than all that (#4199), a field's own height stays free.
    const root = document.documentElement;
    const rem = parseFloat(getComputedStyle(root).fontSize);
    // The bar's real top: a warning taller than the bar's limit is above it.
    const bar = warning.parentElement.getBoundingClientRect();
    const height = Math.round(bar.bottom - (warning.hidden ? bar : warning.getBoundingClientRect()).top);
    const room = root.clientHeight - height;
    root.style.scrollPaddingBottom = Math.min(Math.max(6 * rem, height + 2.875 * rem),
      Math.max(height, root.clientHeight - 2.75 * rem)) + "px";
    // Only while large text or a low window makes the warning's words scroll
    // are they a tab stop, with a name, so that a keyboard can scroll them.
    const scrolls = scroller.scrollHeight > scroller.clientHeight + 1;
    if (scrolls) {
      scroller.tabIndex = 0;
      scroller.setAttribute("role", "group");
      scroller.setAttribute("aria-label", scroller.dataset.scrollName);
    } else if (document.activeElement !== scroller) {
      ["tabindex", "role", "aria-label"].forEach((name) => scroller.removeAttribute(name));
    }
    return room < 10 * rem;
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
    // The warning moves nothing on the page, except where it leaves so little
    // of it (large text, a low window, #4199) that the field being filled in
    // would often be under it: that one comes above it. A field that was
    // already out of view stays there; its reader is somewhere else.
    const low = pad();
    const field = document.activeElement;
    if (!shown || !low || !session.contains(field) || !field.matches("input, select, textarea")) return;
    const box = field.getBoundingClientRect();
    if (box.bottom > 0 && box.top < document.documentElement.clientHeight) {
      field.scrollIntoView({block: "nearest"});
    }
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
    showClosing(null);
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

  function showClosing(at) {
    // Mark the closing notice as shown with the campaign's end, ``at``, in
    // this browser's zone and the parish's clock style (date-format-v1.js), or
    // as cleared without one (#3732). The server alone decides, by sending the
    // end or not. Clearing keeps the words, unseen, for their room;
    // family-v1.js takes the room away, or shows a notice this page did not
    // have, when it draws the next page (focusTop). An ended form has none,
    // whatever a late answer says.
    const over = familyFinished || expired.hasAttribute("data-expired");
    const end = new Date(over || !at ? NaN : at);
    const known = Number.isFinite(end.getTime()) && Boolean(window.ParishDates);
    if (known) {
      // The end is midnight at the parish, which "12:00 AM" says less
      // plainly. It is at most five hours away, so midnight here is tonight's.
      const midnight = end.getHours() + end.getMinutes() === 0;
      closingWords.textContent = closing.dataset.text.replace("{time}",
        midnight ? closing.dataset.midnightText : window.ParishDates.time(end));
    }
    closing.toggleAttribute("data-closing", known);
    if (over) closing.hidden = true;
  }
  // The page's own notice, in this browser's zone, before the form is drawn.
  if (closing.dataset.closesAt) showClosing(closing.dataset.closesAt);

  function campaignClosed(content) {
    // Word the ended screen for a closed campaign (#3732): its own lines, no
    // way to sign in again, and the parish's after-close text in its place.
    expired.dataset.closed = "";
    expired.querySelectorAll("[data-closed-text]").forEach((line) => { line.textContent = line.dataset.closedText; });
    expired.querySelectorAll("[data-session-again]").forEach((line) => { line.hidden = true; });
    const words = expired.querySelector("[data-closed-content]");
    // The server's own rendered page content, as family-v1.js's block(). It
    // is a content block only from here on, so any other page has just its own.
    words.className = "content-block";
    words.innerHTML = typeof content === "string" ? content : "";
    words.hidden = !words.innerHTML;
    expired.querySelector("[data-closed-contact]").hidden = !words.hidden;
  }

  function ended(cause, content = "", open = false) {
    // Show ``cause``'s reason (idle, limit, closed or other) on the ended
    // screen, then tell family-v1.js once, with whether the server may still
    // hold the session ``open`` (#4242).
    if (familyFinished) return;
    if (!expired.hasAttribute("data-expired")) {
      expired.dataset.expired = "";
      if (cause === "closed") campaignClosed(content);
      showClosing(null);
      for (const reason of expired.querySelectorAll("[data-session-ended]")) {
        reason.hidden = reason.dataset.sessionEnded !== cause;
      }
    }
    showWarning(false);
    expired.hidden = false;
    if (!expiryAnnounced) {
      expiryAnnounced = true;
      document.dispatchEvent(new CustomEvent("stewardship:family-expired", {detail: open}));
    }
  }

  // A 403 from presence, keepalive, a form load or Submit: the server has
  // ended the session, before its timer if far from a deadline (such as an
  // Open form opener who lost Open form, #3036), so show the ended screen
  // now. Presence keeps beating after any end: a refused load or Submit
  // records nothing, a refused beat does (reports spec, "Open form").
  // Registered before the deadlines are checked, so unreadable ones still
  // give a reason: the server's. ``reply`` is its answer, which says when the
  // campaign has closed (#3732): that is the reason whatever the timers say.
  function refused(reply) {
    if (familyFinished || expired.hasAttribute("data-expired")) {
      ended(null);
      return;
    }
    if (reply?.error === "campaign_closed") {
      ended("closed", reply.content);
      return;
    }
    const left = valid ? deadline - now() : Infinity;
    ended(left > GRACE_MS ? "other" : limited() ? "limit" : "idle");
  }
  // A refusal's answer, or null for one that is not the form's own JSON.
  const answerOf = (response) => response.json().catch(() => null);
  document.addEventListener("stewardship:family-refused", (event) => refused(event.detail));
  if (!valid) return;

  let familyPresencePending = false;
  async function familyPresence() {
    if (familyFinished || !session.hasAttribute("data-family-session") || document.hidden ||
        familyPresencePending || !csrf || now() >= deadline) return;
    familyPresencePending = true;
    // A window timer, not AbortSignal.timeout, so a test's fake clock can
    // run it out.
    const stop = new AbortController(), sent = Date.now();
    const timer = window.setTimeout(() => {
      console.warn("Stewardship: ended the presence beat: no whole answer, " +
        `limit ${BEAT_MS} ms, elapsed ${Date.now() - sent} ms.`);
      stop.abort();
    }, BEAT_MS);
    try {
      const response = await fetch("/family/presence", {
        method: "POST", credentials: "same-origin", cache: "no-store", signal: stop.signal,
        headers: {"X-CSRFToken": csrf.value, "Content-Type": "application/x-www-form-urlencoded"},
        body: new URLSearchParams({section: session.dataset.presenceSection || "welcome"})
      });
      if (response.status === 403) refused(await answerOf(response));
      else if (response.ok && !familyFinished && !expired.hasAttribute("data-expired")) {
        const reply = await answerOf(response);
        if (reply) showClosing(reply.closes_at);
      }
    } catch {
      // Presence failure neither renews the session nor replays any form values.
    } finally {
      window.clearTimeout(timer);
      familyPresencePending = false;
    }
  }
  familyPresence();
  window.setInterval(familyPresence, 30000);

  // A hung or slow keepalive must not stop the next (#3785). After LIMIT_MS
  // the page stops waiting for one, but it runs on: a slow server may have
  // renewed the session already, so its late answer still counts.
  const out = new Set(); // those without an answer yet, oldest first
  let waiting = null, endWait = () => {}; // the wait for the last one sent
  // Those that may have renewed the session without this page knowing (#4242):
  // still out or lost, with no adopted deadline that settles them. One that got
  // an error counts as no renewal, a proxy's included; a page in view retries.
  const unsure = new Set();
  // When this tab last came into view. While it is hidden it retries nothing,
  // and the Family may be working in a duplicated tab.
  let shown = 0;
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) return;
    shown = now();
    // Another household may have signed in meanwhile in another tab (#4331):
    // ask at once, not at the next beat, so that this one's form is emptied.
    familyPresence();
  });

  async function ask(one) {
    // One keepalive to its whole answer: true once its deadline is adopted.
    // A 403 ends the session, which no later answer brings back.
    const response = await fetch("/family/keepalive", {
      method: "POST", credentials: "same-origin", cache: "no-store", signal: one.stop.signal,
      headers: {"X-CSRFToken": csrf.value, "Accept": "application/json"}
    });
    if (!response.ok) unsure.delete(one);
    if (response.status === 403) refused(await answerOf(response));
    if (!response.ok) return false;
    const next = Date.parse((await response.json()).idle_deadline);
    if (!Number.isFinite(next)) return false;
    // Never earlier: an old answer can come after a newer one.
    deadline = Math.max(deadline, Math.min(next, absolute));
    // The server renews at most once in five minutes, so this answer also
    // settles those sent up to then.
    unsure.forEach((other) => { if (other.sent < one.sent + KEEPALIVE_MS) unsure.delete(other); });
    return true;
  }
  function keepalive() {
    // Send the empty keepalive, or share the wait for the last one (a Stay
    // signed in press during an automatic one): true once any answer moved
    // the deadline, false when this one failed or had none in LIMIT_MS.
    if (waiting) return waiting;
    if (out.size >= OUT_MAX) {
      // Drop the second oldest: the oldest is the next to be answered.
      const old = [...out][1];
      out.delete(old);
      console.warn("Stewardship: ended a keepalive: no whole answer, " +
        `elapsed ${Date.now() - old.sent} ms, ${OUT_MAX} were out.`);
      old.stop.abort();
    }
    const one = {sent: Date.now(), claims: activity, stop: new AbortController()};
    out.add(one);
    unsure.add(one);
    lastAttempt = one.sent;
    let done;
    const timer = window.setTimeout(() => {
      console.warn("Stewardship: ended the wait for a keepalive: no whole answer, " +
        `limit ${LIMIT_MS} ms, elapsed ${Date.now() - one.sent} ms.`);
      done(false);
    }, LIMIT_MS);
    waiting = new Promise((resolve) => { done = endWait = resolve; }).then((ok) => {
      window.clearTimeout(timer);
      waiting = null;
      if (!ok) retrySoon();
      return ok;
    });
    ask(one).catch(() => false).then((ok) => {
      out.delete(one);
      if (!ok) {
        done(false);
        return;
      }
      claimed = Math.max(claimed, one.claims);
      renewed();
    });
    return waiting;
  }
  function retrySoon() {
    // After a failure: the next in RETRY_MS, unless it is due earlier (a
    // phone that slept) or nothing can extend the session. A warning in view
    // counts as near the end, even if the phone's clock was just set back.
    const near = !warning.hidden || deadline - now() <= WARN_MS + KEEPALIVE_MS;
    if (near && !limited()) {
      lastAttempt = Math.min(lastAttempt, Date.now() - KEEPALIVE_MS + RETRY_MS);
    }
  }
  function renewed() {
    // An answer, perhaps a late one, moved the deadline: end the wait and
    // close the warning, or take its button away once the limit binds.
    // Focus, if it was on the button or on the words, goes back.
    endWait(true);
    if (familyFinished || expired.hasAttribute("data-expired")) return;
    stayError.hidden = true;
    const focused = document.activeElement;
    tick();
    if (warning.contains(focused) && (warning.hidden || focused.hidden)) focusBack();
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
    // Who only listens doesn't see the button beside the words (#4229). A
    // page served just before an upgrade lacks them.
    if (kind !== spokenKind) speak(limit ? words :
      words + " " + (text.dataset.stayText || "").replace("{button}", stay.textContent.trim()));
    else if (count !== spokenCount) speak(text.dataset.leftText.replace("{time}", count));
    spokenKind = kind;
    spokenCount = count;
  }

  // Polling, focus and visibility do not imply activity. The empty server-side
  // keepalive is explicitly an untrusted claim, capped there too at five minutes.
  ["input", "keydown", "pointerdown"].forEach((event) => {
    document.addEventListener(event, () => { activity += 1; }, {passive: true});
  });
  // An assistive program may press a button by its click alone (#4229). That
  // counts too, if it is a person's (isTrusted), not a script's. The click that
  // ends a pointer's or a key's press doesn't: the press has counted, and a
  // keepalive sent in between would be followed by another. Counted on the way
  // down, so that Stay signed in's own keepalive already carries it. A
  // release without its press is no press: the program kept that one.
  const PRESS_MS = 1000;
  let pressed = -Infinity, held = false;
  const press = ({type}) => {
    const down = type.endsWith("down");
    if (down || held) pressed = performance.now();
    held = down;
  };
  ["pointerdown", "pointerup", "keydown", "keyup"].forEach((event) => {
    document.addEventListener(event, press, {capture: true, passive: true});
  });
  document.addEventListener("click", (event) => {
    if (event.isTrusted && performance.now() - pressed > PRESS_MS) activity += 1;
  }, true);
  // A sign-out checks the session itself, then ends it. Another keepalive
  // beside it could arrive after the end and be refused, so none is sent.
  let signingOut = false;
  document.addEventListener("stewardship:family-signing-out", () => { signingOut = true; });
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
        // Nothing extends the four-hour limit. The Family may be working in
        // another tab, whose answers a sign-out would lose, if this one was
        // hidden at the limit, also when it is only shown later. An hour after
        // a keepalive its renewal is over (a computer that slept), so only
        // another tab's work could still hold the session.
        if (limited()) ended("limit");
        else ended("idle", "", !document.hidden && shown < deadline &&
          [...unsure].some((one) => Date.now() - one.sent < IDLE_MS));
      }
      return;
    }
    const warn = remaining <= WARN_MS;
    if (warn) render(remaining);
    showWarning(warn);
    if (!session.hasAttribute("data-family-session") ||
        signingOut || activity <= claimed || waiting || document.hidden || !csrf ||
        Date.now() - lastAttempt < KEEPALIVE_MS) return;
    keepalive();
  }

  warning.addEventListener("focusin", (event) => {
    // Null included, so focus never returns to a stale field (#3086).
    if (!event.relatedTarget || !warning.contains(event.relatedTarget)) {
      focusBefore = event.relatedTarget;
    }
  });
  function focusBack() {
    // Focus back to where it was before the warning, or the heading.
    const back = focusBefore?.isConnected && !focusBefore.closest("[hidden]") ? focusBefore :
      document.querySelector("#family-flow [data-page]:not([hidden]) h1") ||
      document.querySelector("#family-flow h1");
    back?.focus({preventScroll: true});
  }
  function showLast() {
    // The working or error line, the last of the words, where they scroll.
    scroller.scrollTop = scroller.scrollHeight;
  }
  stay.addEventListener("click", async () => {
    // Stay signed in: the keepalive at once (the server still paces it).
    // While it runs the button is busy, and the working line above it
    // (UI-R-023), like the error line, grows the bar upwards, so the button
    // stays put. renewed() handles success.
    if (signingOut || !csrf || stay.getAttribute("aria-disabled") === "true") return;
    stay.setAttribute("aria-disabled", "true");
    stay.setAttribute("aria-busy", "true");
    stayError.hidden = true;
    stayWorking.hidden = false;
    speak(stayWorking.textContent.trim());
    showLast();
    const ok = await keepalive();
    stay.removeAttribute("aria-disabled");
    stay.removeAttribute("aria-busy");
    stayWorking.hidden = true;
    if (ok || familyFinished || expired.hasAttribute("data-expired")) return;
    stayError.hidden = false;
    speak(stayError.textContent);
    showLast();
  });
  tick();
  window.setInterval(tick, 15000);
})();
// The mark that this script ran without a fault (#4217), without which
// family-v1.js doesn't start. Out here, it also stands for a page whose
// deadlines can't be read, where the script stops early on purpose.
window.StewardshipFamilySession = true;
