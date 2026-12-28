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
//
// Once the session is over, the page behind the dialog is hidden (#4061):
// data-signed-out on the root element, which session-v1.css turns into
// invisible content, and a tab title that names nobody. Nothing is removed,
// so the page and what was typed in it show again when a status read says
// that the same person is signed in. For another person it loads afresh.
//
// Two events tie this to the page's other automatic reads (ui-v1.js,
// live-status-v1.js), which rest while the page is hidden. One that is
// refused sends parishkit:session-doubt, and the status is asked once; only
// its own 401 ends the session. parishkit:signed-in says that the page shows
// again, and what was refused meanwhile starts anew.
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
  // A page that should load afresh and is still here after this says so.
  const LOAD_MS = 10 * 1000;
  // Stay signed in can be pressed again after this long without an answer
  // (#3991). The request runs on: its answer may bring a new session cookie.
  const STAY_MS = 30 * 1000;
  // The clock offset trails the server by a request's latency, so a 401 this
  // close to the deadline is still read as the deadline passing.
  const GRACE_MS = 5 * 1000;
  const form = dialog.querySelector("[data-session-renew]");
  const warning = dialog.querySelector("#session-warning");
  const expired = dialog.querySelector("#session-expired");
  const message = dialog.querySelector("[data-session-message]");
  const countdown = dialog.querySelector("[data-session-countdown]");
  const error = dialog.querySelector("[data-session-error]");
  const words = error.parentElement.dataset; // what it can say, and the room for it
  const stay = dialog.querySelector("[data-session-stay]");
  const signin = dialog.querySelector("[data-session-signin]");
  const announce = root.querySelector("[data-session-announce]");

  let offset = Date.parse(root.dataset.serverNow) - Date.now();
  let idle = Date.parse(root.dataset.idleDeadline);
  let absolute = Date.parse(root.dataset.absoluteDeadline);
  if (![offset, idle, absolute].every(Number.isFinite)) return;

  let signedOut = false;
  let leaving = false; // loading afresh for another person
  let title = ""; // the page's own, while it is hidden
  let below = []; // the other dialogs open when this one was last put on top
  let syncing = null;
  let lastSync = Date.now(); // when the last status read was sent, or the page drawn
  let planned = 0; // the timer of a check that others asked for
  let checked = 0; // when the check before the warning began
  let opened = 0; // when the warning opened
  // Status reads sent, and the first of them that can still say anything new.
  // Counted, not timed: the computer's clock can be set back.
  let reads = 0, known = 0;
  // Presses of Stay signed in: how many, the newest one granted, and when
  // each one without an answer was sent.
  let presses = 0, granted = 0;
  const waiting = new Map();
  let lastAnnounced = null;

  const now = () => Date.now() + offset;
  // Since the last status read; a clock set back counts as time gone by.
  const sinceSync = () => Math.abs(Date.now() - lastSync);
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
    takeToken(data.csrf_token);
    if (signedOut) showAgain();
    // Another tab may have kept the session alive.
    else if (dialog.open && deadline() - now() > WARN_MS) dialog.close();
  }

  // Whether an answer is about the person this page was drawn for. Another
  // person may have signed in while nobody looked at this tab, so this
  // counts before the page knows of any sign-out too. A hidden page shows
  // again only for an answer that says who it is about. A setup ends with
  // its sign-in, so its page can't go on after another one.
  function samePerson(data) {
    const own = root.dataset.user;
    if (own && data.user && (data.user !== own
        || (signedOut && root.hasAttribute("data-setup")))) {
      loadAfresh();
      return false;
    }
    return !signedOut || Boolean(own && data.user);
  }

  // A GET of this address in place of this page. Not reload(), which may
  // post a form again and lets a browser fill in what was typed.
  function loadAfresh() {
    leaving = true;
    hide();
    window.location.replace(window.location.pathname + window.location.search);
    // Stopped by hand, or slow: never a blank page without a word. The next
    // answer tries again.
    window.setTimeout(() => {
      console.warn(`Stewardship: the page did not load afresh in ${LOAD_MS} ms.`);
      leaving = false;
      if (!signedOut) showExpired();
    }, LOAD_MS);
  }

  function hide() {
    const page = document.documentElement;
    if (page.hasAttribute("data-signed-out")) return;
    page.setAttribute("data-signed-out", "");
    title = document.title;
    document.title = expired.querySelector("h2").textContent;
  }

  // A new sign-in, or changed roles, replaces the CSRF secret, so the forms
  // take each answer's token, or saving what was typed would be refused. The
  // page may not have noticed that anything happened.
  function takeToken(token) {
    if (!token) return;
    document.querySelectorAll('input[name="csrfmiddlewaretoken"]')
      .forEach((input) => { input.value = token; });
  }

  // The same person is signed in again. The page shows before the dialog
  // closes, which gives focus back.
  function showAgain() {
    signedOut = false;
    checked = 0;
    document.title = title;
    document.documentElement.removeAttribute("data-signed-out");
    dialog.close();
    document.dispatchEvent(new Event("parishkit:signed-in"));
  }

  // Open the dialog above every other. One that a page's script opens later
  // is hidden, but would keep this one out of reach.
  function onTop() {
    const others = [...document.querySelectorAll("dialog[open]")]
      .filter((other) => other !== dialog);
    const covered = others.some((other) => !below.includes(other));
    below = others;
    if (dialog.open && !covered) return;
    if (dialog.open) dialog.close();
    dialog.showModal();
    expired.querySelector("a")?.focus();
  }

  // Passive status read; failures leave the local deadlines unchanged, but a
  // 401 means the session has ended, whatever the countdown says (#457 M4).
  // Marked as the page's own read, so its answer never puts an old CSRF
  // cookie back over the one a new sign-in brought.
  async function sync() {
    if (leaving) return;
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
          headers: {"Accept": "application/json", "X-ParishKit-Read": "passive"}
        });
        const data = response.ok ? await response.json() : null;
        // A newer read, or Stay signed in answered since, knows better: this
        // one can hold an old deadline, or a session cookie since replaced.
        if (leaving || turn < known) return;
        // While a press waits, its answer may hold the cookie that this read
        // went without, so a refusal is left to a later read (#3991).
        if (response.status === 401) {
          if (!signedOut && !staying()) showExpired();
        } else if (data && samePerson(data)) {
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
  // A read sent before now can't bring the page back.
  function showExpired() {
    signedOut = true;
    known = reads + 1;
    syncing = null;
    const cause = deadline() - now() > GRACE_MS ? "other"
      : absolute <= idle ? "limit" : "idle";
    for (const reason of expired.querySelectorAll("[data-session-ended]")) {
      reason.hidden = reason.dataset.sessionEnded !== cause;
    }
    warning.hidden = true;
    expired.hidden = false;
    // The countdown's last words must not be read under the end's.
    announce.textContent = "";
    lastAnnounced = null;
    dialog.setAttribute("aria-labelledby", "session-expired-title");
    // Describe the dialog by the one cause that is shown and what to do next.
    dialog.setAttribute("aria-describedby", `session-ended-${cause} session-ended-next`);
    // The dialog first: it remembers what had focus, which hiding takes away.
    onTop();
    expired.querySelector("a")?.focus();
    hide();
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

  // Whether a press of Stay signed in may still be granted: one sent since
  // the last grant whose answer can still come (DEAD_MS).
  const staying = () => [...waiting].some(([press, sent]) =>
    press > granted && Date.now() - sent < DEAD_MS);
  const setBusy = (busy) => {
    for (const name of ["aria-disabled", "aria-busy"]) { // the busy pointer
      if (busy) stay.setAttribute(name, "true");
      else stay.removeAttribute(name);
    }
  };
  // Beside the button, in room kept for it; a closed dialog says nothing.
  const sayError = (text) => { if (dialog.open) error.textContent = text; };

  // Every second. Only the end waits for the server, so a hung status read
  // stops neither the warning nor its countdown.
  // A hidden page in view goes on asking whether its person is back.
  async function tick() {
    if (leaving) return;
    if (signedOut) {
      onTop();
      if (!document.hidden && sinceSync() >= SYNC_MS) sync();
      return;
    }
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
      dialog.setAttribute("aria-labelledby", "session-dialog-title");
      dialog.setAttribute("aria-describedby", "session-dialog-message");
      error.textContent = "";
      opened = Date.now();
      render();
      dialog.showModal();
      (absoluteBound() ? signin : stay).focus();
      return;
    }
    render();
    if (remaining > 0 || staying()) {
      if (sinceSync() >= SYNC_MS) sync().then(tick);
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
    if (stay.getAttribute("aria-disabled") === "true") return;
    const press = ++presses, before = granted, sent = Date.now();
    waiting.set(press, sent);
    setBusy(true);
    error.textContent = "";
    const slow = window.setTimeout(() => {
      if (press !== presses) return;
      console.warn("Stewardship: Stay signed in can be pressed again: no answer, "
        + `limit ${STAY_MS} ms, elapsed ${Date.now() - sent} ms.`);
      setBusy(false);
      sayError(words.noAnswerText);
    }, STAY_MS);
    try {
      const token = form.querySelector('input[name="csrfmiddlewaretoken"]').value;
      const response = await fetch(form.action, {
        method: "POST", credentials: "same-origin", cache: "no-store",
        headers: {"Accept": "application/json", "X-CSRFToken": token},
        body: new FormData(form)
      });
      // An older press's answer says nothing new once a newer one's came.
      if (signedOut || press < granted) return;
      if (response.status === 401) {
        // One press can replace the session (changed roles) and so refuse
        // the others, sent with the old cookie. A refusal is the end only
        // when no press was granted since it was sent and none still waits;
        // otherwise theirs, or the next status read, decides.
        waiting.delete(press);
        if (granted !== before) return;
        if (!staying()) showExpired();
        else if (press === presses) sayError(words.noAnswerText);
        return;
      }
      if (!response.ok) throw new Error("Renewal refused");
      const data = await response.json();
      if (signedOut || press < granted || !samePerson(data)) return;
      adopt(data, sent);
      granted = press;
      known = reads + 1;
      if (!signedOut) dialog.close();
    } catch {
      // The newest press speaks for the button; an older one that fails
      // changes nothing while it still waits.
      if (press === presses) sayError(words.unreachableText);
    } finally {
      window.clearTimeout(slow);
      waiting.delete(press);
      if (press === presses) setBusy(false);
    }
  });

  // Escape must not silently dismiss the warning: the Admin chooses to stay.
  dialog.addEventListener("cancel", (event) => event.preventDefault());
  // A dialog closed and opened again lies on top anew.
  document.addEventListener("close", (event) => {
    below = below.filter((other) => other !== event.target);
  }, true);
  function look() {
    // Don't leave the person waiting for a check that hangs: ask again. The
    // old one's answer still counts until a newer one comes.
    if (sinceSync() >= SYNC_MS) syncing = null;
    sync().then(tick);
  }
  // Ask once for however many ask, at most every SYNC_MS.
  function lookSoon() {
    if (planned) return;
    planned = window.setTimeout(() => {
      planned = 0;
      look();
    }, Math.max(0, SYNC_MS - sinceSync()));
  }
  document.addEventListener("parishkit:session-doubt", lookSoon);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) look(); });
  // Another window beside this one: this page was in view all the time.
  window.addEventListener("focus", () => {
    if (signedOut) look();
    else lookSoon();
  });
  // Brought back by the browser's Back, perhaps after a sign-out.
  window.addEventListener("pageshow", (event) => {
    if (!event.persisted) return;
    syncing = null;
    look();
  });
  window.setInterval(tick, 1000);
})();
