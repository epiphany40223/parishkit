// Shared Admin inactivity warning (every Admin page, setup wizard included).
//
// The server renders the session's idle and absolute deadlines on the page.
// Five minutes before the nearer one, this opens a modal dialog with a live
// countdown. "Stay signed in" posts to the renewal endpoint, which counts as
// Admin activity and returns the renewed idle deadline; it never moves the
// absolute sign-in limit, so near that limit the dialog says so instead of
// offering renewal. Status re-syncs (before warning, on returning to the tab
// and while the dialog is open) use a passive endpoint that renews nothing, so
// activity in another tab can dismiss this tab's warning. Only the server's
// clock decides: local time is anchored to the page's server timestamp.
(() => {
  "use strict";
  const root = document.querySelector("[data-admin-session]");
  const dialog = root?.querySelector("dialog");
  if (!root || !dialog || typeof dialog.showModal !== "function") return;

  const WARN_MS = 5 * 60 * 1000;
  const SYNC_MS = 30 * 1000;
  // The warning waits this long for a status read, so a hung one can't keep
  // it from opening (#3785). The read runs on, and its late answer still
  // counts: another tab may keep the session alive on a slow server. After
  // DEAD_MS (the proxy gives up on the server at 380 seconds) one that hangs
  // no longer holds back the next.
  const WAIT_MS = 10 * 1000;
  const DEAD_MS = 385 * 1000;
  // The clock offset trails the server by a request's latency, so a 401 this
  // close to the deadline is still read as the deadline passing.
  const GRACE_MS = 5 * 1000;
  const form = dialog.querySelector("[data-session-renew]");
  const warning = dialog.querySelector("#session-warning");
  const expired = dialog.querySelector("#session-expired");
  const message = dialog.querySelector("[data-session-message]");
  const countdown = dialog.querySelector("[data-session-countdown]");
  const error = dialog.querySelector("[data-session-error]");
  const stay = dialog.querySelector("[data-session-stay]");
  const signin = dialog.querySelector("[data-session-signin]");
  const announce = root.querySelector("[data-session-announce]");

  let offset = Date.parse(root.dataset.serverNow) - Date.now();
  let idle = Date.parse(root.dataset.idleDeadline);
  let absolute = Date.parse(root.dataset.absoluteDeadline);
  if (![offset, idle, absolute].every(Number.isFinite)) return;

  let signedOut = false;
  let syncing = null;
  let lastSync = 0; // when the last status read was sent
  let checked = 0; // when the check before the warning began
  let opened = 0; // when the warning opened
  // Status reads sent, and the first of them that can still say anything new.
  // Counted, not timed: the computer's clock can be set back.
  let reads = 0, known = 0;
  let lastAnnounced = null;

  const now = () => Date.now() + offset;
  const deadline = () => Math.min(idle, absolute);
  // Renewal cannot help when the absolute limit is the binding deadline.
  const absoluteBound = () => absolute - now() <= WARN_MS;

  // "4:59" style countdown; the spoken form rounds up to whole minutes.
  function clock(ms) {
    const seconds = Math.max(0, Math.ceil(ms / 1000));
    return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
  }
  function minutes(ms) {
    const count = Math.max(1, Math.ceil(ms / 60000));
    return count === 1 ? "1 minute" : `${count} minutes`;
  }

  // Adopt server deadlines from the answer to a request sent at ``sent``.
  function adopt(data, sent) {
    const serverNow = Date.parse(data.server_now);
    const nextIdle = Date.parse(data.idle_deadline);
    const nextAbsolute = Date.parse(data.absolute_deadline);
    if (![serverNow, nextIdle, nextAbsolute].every(Number.isFinite)) {
      throw new Error("Invalid session status");
    }
    // The server read its clock between the sending and now. Keep the offset
    // already known within that, or the time a late answer spent on its way
    // would count as clock difference and make the next warning late.
    offset = Math.max(Math.min(offset, serverNow - sent), serverNow - Date.now());
    idle = nextIdle;
    absolute = nextAbsolute;
    // Another tab may have kept the session alive.
    if (dialog.open && deadline() - now() > WARN_MS) dialog.close();
  }

  // Passive status read; failures leave the local deadlines unchanged, but a
  // 401 means the session has ended, whatever the countdown says (#457 M4).
  async function sync() {
    if (signedOut) return;
    if (syncing) {
      if (Date.now() - lastSync < DEAD_MS) return syncing;
      console.warn("Stewardship: ended the wait for a session check: no whole "
        + `answer, limit ${DEAD_MS} ms, elapsed ${Date.now() - lastSync} ms.`);
    }
    const sent = lastSync = Date.now(), turn = ++reads;
    const read = syncing = (async () => {
      try {
        const response = await fetch(root.dataset.statusUrl, {
          credentials: "same-origin", cache: "no-store",
          headers: {"Accept": "application/json"}
        });
        const data = response.ok ? await response.json() : null;
        // A newer read, or Stay signed in answered since, knows better: this
        // one can hold an old deadline, or a session cookie since replaced.
        if (signedOut || turn < known) return;
        if (response.status === 401) showExpired();
        else if (data) {
          adopt(data, sent);
          known = turn;
        }
      } catch {
        // Offline or unavailable: keep counting down from what we know.
      } finally {
        if (syncing === read) syncing = null;
      }
    })();
    return read;
  }

  // The ended dialog names a cause only when it knows it: a passed deadline is
  // inactivity or the sign-in time limit; a 401 before then means the session
  // ended some other way (signed out in another tab, or access changed).
  function showExpired() {
    signedOut = true;
    const cause = deadline() - now() > GRACE_MS ? "other"
      : absolute <= idle ? "limit" : "idle";
    let shown = null;
    for (const reason of expired.querySelectorAll("[data-session-ended]")) {
      reason.hidden = reason.dataset.sessionEnded !== cause;
      if (!reason.hidden) shown = reason;
    }
    warning.hidden = true;
    expired.hidden = false;
    dialog.setAttribute("aria-labelledby", "session-expired-title");
    // Describe the dialog by the one cause paragraph that is shown.
    if (shown) dialog.setAttribute("aria-describedby", shown.id);
    else dialog.removeAttribute("aria-describedby");
    if (!dialog.open) dialog.showModal();
    expired.querySelector("a")?.focus();
  }

  function render() {
    const remaining = deadline() - now();
    const limited = absoluteBound();
    const template = limited ? message.dataset.absoluteText : message.dataset.idleText;
    message.textContent = template.replace("{time}", minutes(remaining));
    countdown.textContent = clock(remaining);
    stay.hidden = limited;
    signin.hidden = !limited;
    // Announce once per minute, not every second, to avoid a noisy reader.
    const spoken = message.textContent;
    if (spoken !== lastAnnounced) {
      lastAnnounced = spoken;
      announce.textContent = spoken;
    }
  }

  // Whether Stay signed in still waits for its answer.
  const staying = () => stay.getAttribute("aria-disabled") === "true";

  // Every second. Only the end waits for the server, so a hung status read
  // stops neither the warning nor its countdown.
  async function tick() {
    if (signedOut) return;
    const remaining = deadline() - now();
    if (!dialog.open) {
      if (remaining > WARN_MS) {
        checked = 0;
        return;
      }
      // Another tab may have renewed the session; check before interrupting.
      if (!checked) {
        checked = Date.now();
        sync().then(tick);
        return;
      }
      if (syncing && Date.now() - checked < WAIT_MS) return;
      if (syncing) {
        console.warn("Stewardship: the sign-out warning opens without the session "
          + `check's answer: limit ${WAIT_MS} ms, elapsed ${Date.now() - checked} ms.`);
      }
      warning.hidden = false;
      expired.hidden = true;
      error.hidden = true;
      opened = Date.now();
      render();
      dialog.showModal();
      (absoluteBound() ? signin : stay).focus();
      return;
    }
    render();
    if (remaining > 0 || staying()) {
      if (Date.now() - lastSync >= SYNC_MS) sync().then(tick);
      return;
    }
    // Confirm with the server before declaring the session over, by a read
    // sent since the deadline and since the warning opened. One that failed
    // confirms nothing while Stay signed in has no answer yet.
    await sync();
    const over = Math.max(deadline() - offset, opened);
    if (!signedOut && !syncing && deadline() - now() <= 0 && lastSync >= over &&
        !staying()) showExpired();
  }

  stay.addEventListener("click", async () => {
    if (staying()) return;
    stay.setAttribute("aria-disabled", "true");
    stay.setAttribute("aria-busy", "true"); // in flight: the busy pointer
    error.hidden = true;
    const sent = Date.now();
    try {
      const token = form.querySelector('input[name="csrfmiddlewaretoken"]').value;
      const response = await fetch(form.action, {
        method: "POST", credentials: "same-origin", cache: "no-store",
        headers: {"Accept": "application/json", "X-CSRFToken": token},
        body: new FormData(form)
      });
      if (signedOut) return;
      if (response.status === 401) {
        showExpired();
        return;
      }
      if (!response.ok) throw new Error("Renewal refused");
      adopt(await response.json(), sent);
      known = reads + 1;
      if (!signedOut) dialog.close();
    } catch {
      error.hidden = false;
    } finally {
      stay.removeAttribute("aria-disabled");
      stay.removeAttribute("aria-busy");
    }
  });

  // Escape must not silently dismiss the warning: the Admin chooses to stay.
  dialog.addEventListener("cancel", (event) => event.preventDefault());
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) return;
    // Don't leave the person waiting for a check that hangs: ask again. The
    // old one's answer still counts until a newer one comes.
    if (Date.now() - lastSync >= SYNC_MS) syncing = null;
    sync().then(tick);
  });
  window.setInterval(tick, 1000);
})();
