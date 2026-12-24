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
  // The warning waits this long for a status read, so a hung connection
  // can't keep it from opening (#3785). The read itself runs on, and its
  // answer still counts: ending it would call a session over that another
  // tab keeps alive, whenever the server is slow.
  const WAIT_MS = 10 * 1000;
  // Reads out at once, and when one is surely dead: the proxy gives up on
  // the server after 380 seconds.
  const READS_MAX = 3;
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
  const reads = []; // the status reads still out, oldest first
  let lastSync = 0; // when the last one was sent
  let failed = 0; // when the last one that failed was sent
  let heard = 0; // when the server last said "signed in"
  let newest = Date.parse(root.dataset.serverNow); // its clock, then
  let checked = false; // a read was sent for the warning about to open
  let opened = 0; // when the warning opened
  let renewing = 0; // when Stay signed in was sent, while it is out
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

  // Adopt server deadlines from a status or renewal response. An answer the
  // server gave before the newest one known came late and says nothing new.
  function adopt(data) {
    const serverNow = Date.parse(data.server_now);
    const nextIdle = Date.parse(data.idle_deadline);
    const nextAbsolute = Date.parse(data.absolute_deadline);
    if (![serverNow, nextIdle, nextAbsolute].every(Number.isFinite)) {
      throw new Error("Invalid session status");
    }
    heard = Date.now();
    if (serverNow < newest) return;
    newest = serverNow;
    offset = serverNow - Date.now();
    idle = nextIdle;
    absolute = nextAbsolute;
  }

  const dead = (one) => Date.now() - one.sent >= DEAD_MS;
  const renewalOut = () => renewing > 0 && Date.now() - renewing < DEAD_MS;

  // Send one passive status read. A failure leaves the local deadlines
  // unchanged, but a 401 means the session has ended, whatever the countdown
  // says (#457 M4). With READS_MAX out, a new one replaces the second
  // oldest: the oldest is the next to be answered, unless it is dead.
  async function read() {
    if (reads.length >= READS_MAX) {
      const [old] = reads.splice(dead(reads[0]) ? 0 : 1, 1);
      console.warn("Stewardship: ended a session check: no whole answer, "
        + `elapsed ${Date.now() - old.sent} ms, ${READS_MAX} were out.`);
      old.stop.abort();
    }
    const one = { sent: Date.now(), stop: new AbortController() };
    reads.push(one);
    lastSync = one.sent;
    let again = false;
    try {
      const response = await fetch(root.dataset.statusUrl, {
        credentials: "same-origin", cache: "no-store",
        headers: {"Accept": "application/json"}, signal: one.stop.signal
      });
      if (signedOut) return;
      if (response.ok) adopt(await response.json());
      else if (response.status !== 401) throw new Error("Status unavailable");
      // Stay signed in can replace the session's cookie, so a 401 to a read
      // sent before its answer, or before any newer "signed in", may be
      // about the old one: ask again.
      else if (one.sent < heard) again = true;
      else if (!renewalOut()) showExpired();
    } catch {
      // One ended above says nothing.
      if (one.stop.signal.aborted) return;
      // Offline or unavailable: keep counting down from what we know.
      failed = one.sent;
    } finally {
      if (reads.includes(one)) reads.splice(reads.indexOf(one), 1);
    }
    if (again) read();
    else tick();
  }

  // The ended dialog names a cause only when it knows it: a passed deadline is
  // inactivity or the sign-in time limit; a 401 before then means the session
  // ended some other way (signed out in another tab, or access changed).
  function showExpired() {
    if (signedOut) return;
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

  // Every second, and after each status read. It never waits itself, so
  // nothing that hangs can stop the countdown.
  function tick() {
    if (signedOut) return;
    const remaining = deadline() - now();
    if (remaining > WARN_MS) {
      checked = false;
      if (dialog.open) dialog.close();
      return;
    }
    const last = reads.at(-1);
    const waiting = last && Date.now() - last.sent < WAIT_MS;
    if (!dialog.open) {
      // Another tab may have renewed the session; check before interrupting.
      if (!checked && !waiting) {
        checked = true;
        read();
        return;
      }
      checked = true;
      if (waiting) return;
      if (last) {
        console.warn("Stewardship: the sign-out warning opens without the session "
          + `check's answer: limit ${WAIT_MS} ms, elapsed ${Date.now() - last.sent} ms.`);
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
    if (remaining <= 0) {
      // Confirm with the server before declaring the session over: by a 401
      // (in read()), or by a read sent since then that failed while no
      // other can still say otherwise. No answer at all confirms nothing.
      const over = deadline() - offset;
      if (failed >= over && failed > opened && reads.every(dead) && !renewalOut()) {
        showExpired();
        return;
      }
      if (lastSync < over || lastSync <= opened) read();
    }
    // The more reads are out, the slower the server: ask it less often.
    const pause = SYNC_MS * 2 ** Math.max(0, reads.length - 1);
    if (Date.now() - lastSync >= pause) read();
    render();
  }

  stay.addEventListener("click", async () => {
    if (stay.getAttribute("aria-disabled") === "true") return;
    stay.setAttribute("aria-disabled", "true");
    stay.setAttribute("aria-busy", "true"); // in flight: the busy pointer
    error.hidden = true;
    // No limit: its answer can bring a new session cookie.
    renewing = Date.now();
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
      adopt(await response.json());
      if (!signedOut) dialog.close();
    } catch {
      error.hidden = false;
    } finally {
      renewing = 0;
      stay.removeAttribute("aria-disabled");
      stay.removeAttribute("aria-busy");
    }
  });

  // Escape must not silently dismiss the warning: the Admin chooses to stay.
  dialog.addEventListener("cancel", (event) => event.preventDefault());
  document.addEventListener("visibilitychange", () => {
    // One already out is shared, unless it has had its time.
    const last = reads.at(-1);
    if (document.hidden || signedOut) return;
    if (!last || Date.now() - last.sent >= SYNC_MS) read();
  });
  window.setInterval(tick, 1000);
})();
