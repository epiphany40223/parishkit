/*
 * The Family form's session (#2648, F2 of #2582): presence, the answer-free
 * keepalive, and the "ends soon" and "has ended" notices in family.html.
 * Moved unchanged out of ui-v1.js, which Family pages no longer load. Admin
 * pages use the shared inactivity dialog in session-v1.js instead.
 *
 * family.html loads it with defer, before family-v1.js. It reads the
 * [data-family-session] element's deadlines and the page's CSRF token, and
 * talks to family-v1.js only through two document events:
 * "stewardship:family-finished" (from it: the response was submitted) and
 * "stewardship:family-expired" (to it: the session ran out).
 */
(() => {
  "use strict";
  const session = document.querySelector("[data-family-session]");
  if (!session) return;
  const warning = document.getElementById("session-warning");
  const expired = document.getElementById("session-expired");
  const csrf = document.querySelector('input[name="csrfmiddlewaretoken"]');
  const offset = Date.parse(session.dataset.serverNow) - Date.now();
  let deadline = Date.parse(session.dataset.idleDeadline);
  const absolute = Date.parse(session.dataset.absoluteDeadline);
  let dirty = false;
  let pending = false;
  let lastAttempt = Date.now();
  let expiryAnnounced = false;
  let familyFinished = false;
  document.addEventListener("stewardship:family-finished", () => {
    if (!session.hasAttribute("data-family-session")) return;
    familyFinished = true;
    warning.hidden = expired.hidden = true;
  });
  if (![offset, deadline, absolute].every(Number.isFinite)) return;

  // A 403 from presence or keepalive means the server has ended this session
  // before its timer did: for example, the Staff user who opened it through
  // Open form can no longer use Open form (#3036). Show the standard notice
  // now, as the timer does at expiry, rather than at the next Submit:
  // family-v1.js empties the form and says unsubmitted changes are not saved.
  // Presence keeps beating after any ended session: a refused form load or
  // Submit records nothing server-side, so a later refused beat is what
  // records the end (reports spec, "Open form").
  function refused() {
    if (familyFinished || expired.hasAttribute("data-expired")) return;
    expired.dataset.expired = "";
    warning.hidden = true;
    expired.hidden = false;
    if (!expiryAnnounced) {
      expiryAnnounced = true;
      document.dispatchEvent(new Event("stewardship:family-expired"));
    }
  }

  let familyPresencePending = false;
  async function familyPresence() {
    if (familyFinished || !session.hasAttribute("data-family-session") || document.hidden ||
        familyPresencePending || !csrf ||
        Date.now() + offset >= Math.min(deadline, absolute)) return;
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

  // Polling, focus and visibility do not imply activity. The empty server-side
  // keepalive is explicitly an untrusted claim, capped there too at five minutes.
  ["input", "keydown", "pointerdown"].forEach((event) => {
    document.addEventListener(event, () => { dirty = true; }, {passive: true});
  });
  async function tick() {
    if (familyFinished) return;
    const now = Date.now() + offset;
    const remaining = Math.min(deadline, absolute) - now;
    // Once the Family form has ended the session (data-expired), keep the
    // notice shown even if the local timer still has time left.
    const ended = expired.hasAttribute("data-expired");
    warning.hidden = ended || remaining > 300000 || remaining <= 0;
    expired.hidden = !ended && remaining > 0;
    if (remaining <= 0 && !expiryAnnounced && session.hasAttribute("data-family-session")) {
      expiryAnnounced = true;
      document.dispatchEvent(new Event("stewardship:family-expired"));
    }
    if (!session.hasAttribute("data-family-session") || remaining <= 0 ||
        !dirty || pending || document.hidden || !csrf ||
        Date.now() - lastAttempt < 300000) return;
    pending = true;
    dirty = false;
    lastAttempt = Date.now();
    try {
      const response = await fetch("/family/keepalive", {
        method: "POST", credentials: "same-origin", cache: "no-store",
        headers: {"X-CSRFToken": csrf.value, "Accept": "application/json"}
      });
      if (response.ok) {
        const result = await response.json();
        const next = Date.parse(result.idle_deadline);
        if (!Number.isFinite(next)) throw new Error("Invalid activity response");
        deadline = Math.min(next, absolute);
      } else if (response.status === 403) {
        // The session has ended: there is nothing left to keep alive.
        refused();
      } else {
        dirty = true;
      }
    } catch {
      // Retry the unconsumed claim at the next allowed five-minute interval.
      // Failure never extends the local deadline or bypasses server admission.
      dirty = true;
    } finally { pending = false; }
  }
  tick();
  window.setInterval(tick, 15000);
})();
