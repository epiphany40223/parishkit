// Live status regions: pages that follow background work update themselves.
//
// A page marks the part that changes with [data-live-status="<name>"] and,
// while the work is still queued or running, adds [data-live-pending]. This
// script re-reads the same page (every status page is a passive read that
// never extends a sign-in) and swaps in the fresh region's contents: every
// 2 s at first, backing off to 10 s. It pauses while the tab is hidden,
// checks again as soon as it is shown (or brought back from the
// back/forward cache), and stops once the region is no longer pending. The
// region element itself stays in place, so its aria-live announcement
// reaches screen readers. Pages have no manual Refresh link (UX
// conventions, "Pages that update themselves", #1586): past its time limit
// a watch slows to SLOW_MS instead of stopping (see schedule()).
//
// Never disrupt the Admin: while a form control inside the region has focus
// or has been edited, the swap waits for the next check; while text in it
// is selected, for at most a minute from when it was selected. A poll that
// brings nothing new leaves the region alone. A swap puts focus back on the
// matching link or disclosure and keeps each wide table's sideways scroll,
// so a keyboard reader keeps their place. Only the region is swapped; the
// page itself is never reloaded, so a POST response is never re-sent.
//
// A button marked data-live-yield="<id>" doesn't hold the swap by having
// focus, for a page whose own action leaves focus there (Go live's Check
// step, #3416): its status would otherwise stay as it was until the reader
// left the button. It holds the swap only while it is pressed or its request
// is out. After the swap, focus is on the fresh control with the same id,
// kept where it was in the window if it was in view, so nothing moves under
// the pointer (UI-R-011); if there is none, on the element with the id named.
//
// When the work finishes while the page is watching, a terminal region may
// ask for one follow-up: an a[data-live-follow] link is opened, or a
// form[data-live-autosubmit] (such as a ready download) is submitted once.
// A follow-up link also marked data-in-place is clicked instead, so ui-v1.js
// refreshes the page where the reader is rather than loading it again: an
// off-site backup's settled check (#519) names its settings page's address,
// and a link naming only a fragment (a task page once its task ends, #869)
// re-reads this same address. Either read is automatic, so ui-v1.js sends it
// passively (X-ParishKit-Read: passive) and it never extends the sign-in
// (#1985). A follow-up link marked data-reread (a
// report's figures status, #1586) is handed to ui-v1.js instead, with a
// parishkit:reread event: it re-reads the page's own address once,
// passively, so a view that is audited and would renew the sign-in (such as
// the Response dashboard) never keeps an idle sign-in alive. After repeated
// failed re-reads ui-v1.js hands the region back, pending again at a slow pace,
// with a parishkit:live-watch event, and it is watched from its first delay.
//
// A region that follows a steadily changing count (such as Family email
// progress) may set data-live-interval="<ms>" to poll at that fixed pace
// (2-60 s) instead of backing off. Such a region is not itself aria-live,
// because its counts change on every poll; it carries a short
// data-live-announce sentence instead, which is copied into the page's
// [data-live-announcer] element only when that sentence changes.
//
// A region that is itself aria-live and may return to words it already said
// (Change status while a send holds the change, #4055) is marked
// data-live-once: a swap that brings such words back is not read out again.
//
// A status read answered 410 Gone settles the region: the answer's
// [data-live-gone] element (an ended export's "no longer available"
// notice, #1398) replaces the region's contents and watching stops; a 410
// without one is treated as a refusal (below).
//
// A status read answered 409 with the closed not_available code (the
// region's own menu page became unavailable while it was watched, such as
// Production activation once go-live was cancelled elsewhere, #1805; UX
// conventions, "Unavailable menu pages") settles the region too: the
// refusal's own sentence and link (the menu's reason and its way forward)
// replace the region's contents, are read out, and watching stops. Any
// other 409 (a stale page, busy configuration) is retried as before. The
// JSON form comes from the browser's Sec-Fetch-Mode on fetch(); a browser
// that sends none gets the HTML page instead, which is retried as before.
//
// A pending region may hold a template[data-live-refused]: when a status
// read is refused (signed out, or no longer allowed, such as after a change
// that removed the reader's own access), its content replaces the region as
// a settled final status, so the page never looks as if it were still
// waiting (#952). Without one, the refusal is said under the region; a
// region's data-live-problem-id names that line, for the buttons marked
// data-live-problem-named to name it while it shows (#1332, see watch()).
//
// A region may also set data-live-give-up="<ms>" (at most 3 hours) to
// replace the one-hour limit; the limit then counts from the last poll that
// brought new content, so a long send watched from well before it starts
// keeps its pace. Past the limit the region is checked every SLOW_MS, or
// at its own fixed pace when that is slower (a figures status retrying
// figures it could not read, every 60 s, #1586): slowing never speeds up.
//
// A region may hold an element marked [data-live-keep="<name>"] for a control
// that must sit inside the status it answers but that a poll must never
// discard: System health's Accept this change once, right under the refused
// ParishSoft change, whose preview and tick box the Administrator may have
// open (#530). Once the element has contents, every swap puts the live
// element back in place of its fresh copy, so what is open in it, ticked or
// focused stays; its contents never count as a change, and neither typing
// nor focus in it holds later swaps: the focused element is moved, not
// rebuilt, and takes focus again at once. An empty one (drawn before there
// was anything to show) takes the fresh copy's contents, whose empty CSRF
// field takes this page's token, as a mirrored copy's does.
//
// What a kept element shows may be about one thing the status names (the
// refusal an open preview reviews): the fresh copy says which thing the
// status shows now (data-live-keep-key), and a part of the kept contents
// says which one it is about (data-live-keep-for). Once they differ, the part
// is marked data-live-stale for good: its [data-live-stale-note] line, whose
// space is already reserved, says so in the attribute's words, and each
// [data-live-stale-holds] button is disabled, marked data-live-stale-gated
// so ui-v1.js's other gates never enable it again. Mirror targets inside it
// stop taking copies, so a later poll cannot draw fresh buttons in them.
//
// A part outside the region can be about one thing the status names too
// (System health's Accept this change once, which sits in its tile's details
// outside the region, #1214): the region holds an element marked
// [data-live-key="<name>"] whose data-live-key-value says which thing the
// status shows now, and each [data-live-keep-for] part inside an element
// marked [data-live-keyed="<name>"] elsewhere on the page is marked
// data-live-stale, as a kept element's part is, once they differ.
//
// A region marked data-live-not-current says when it is no longer current
// instead of saying "retrying" or "Still working" under itself (System
// health, #1214): after three checks in a row have failed, or when a check
// is refused, it dispatches a parishkit:live-current
// event (detail.current false) from the region, and on the next successful
// check one with detail.current true, after which its data-live-announce
// sentence is read out again even if it did not change. The page draws the
// state (System health's Not current line and tiles). It has no manual
// Refresh button (#1586): failed checks keep being retried. Such a
// region says nothing under itself even when a check is refused (signed
// out or no longer allowed): the page's line says Not current, and the
// Admin session's own dialog offers to sign in again.
//
// An in-place region marked [data-live-recheck="<name>"] (System health's
// action regions, #1317) checks that region again at once when ui-v1.js
// swaps in the answer to a form submitted inside it (starting watching
// again if a refusal had stopped it): the action's answer replaces only the page's in-place regions, so
// the tile's summary and buttons elsewhere would otherwise keep their old
// state until the next poll, up to 10 seconds later. Another region's
// answer, which redraws this one too, does not check again.
//
// A part of the region marked data-grow-only, with an id (Finishing setup's
// failure panel, #3420), never gets shorter in a swap while the page is
// open, as ui-v1.js holds one through an in-place answer (its holdGrowOnly
// says what such a part must be), so nothing after it moves up.
//
// A mirror target marked data-live-mirror-enhance is wired by ui-v1.js
// (ParishRegions.enhance) each time a copy is put in, as a swapped region
// is: Change status's Cancel this change form and dialog (#2808), whose
// reason gate must hold the dialog's button.
//
// A mirror target marked data-live-mirror-hold waits, as a focused one does,
// while the pointer is over its closest [data-live-hover-hold] ancestor:
// its copy can change its height, which would move what the reader is
// pointing at (System health's tile details, #1214). It catches up on the
// first poll after the pointer leaves.
//
// A mirror target marked data-live-mirror-room never gets shorter when a
// copy is put in, so what follows it doesn't move: the pause notice at the
// top of an open Mail queue, once mail was resumed elsewhere (#4450).
//
// A [data-live-hover-hold="<name>"] element outside a region holds that
// region's own swaps the same way: while the pointer is over it, or while it
// has an open part marked [data-live-hold-open], the region is not brought
// up to date, because a change of the region's height would move the
// element's controls under the pointer (Stop this send's preview, below the
// Mail queue panel, #531). Once the pointer leaves and nothing in it is
// open, or an in-place answer swaps it (Cancel closes the preview), the
// region is checked again at once, so the held update arrives then. The
// pointer holds only what it could press: while the element has an available
// button, or the pointer is over one of its links or controls, or a tip or
// menu of it is open. After a confirmation there is nothing of the kind, and
// a mouse left where it confirmed must not stop the page's news (#4450). A
// button that a poll then brings under a mouse still at rest holds nothing
// until the mouse moves over the element, or the page is scrolled with its
// wheel. A mouse button held down on the element or on the region always
// holds a check's update, so none takes a click's target. The element's
// value also makes it a plain data-live-hover-hold ancestor for the mirror
// targets in it. Running times (time[data-live-since])
// and coming times worded against today (time[data-time-day]) in mirror
// targets outside the region are kept up to date as the region's are.
//
// A region marked [data-live-slow-every="<ms>"] has a part that is costly to
// check (System health's two page-load tiles, #1790): its status read does
// not compute that part, but echoes what the address says. The first check
// after that long since watching began, or since the last such check that
// was answered, adds slow=1 to the address, and that answer checks the part
// again. A hidden tab makes no check at all, so it never asks; the first
// check once it is shown asks if the time has passed. A slow answer may
// carry a new data-live-url (the address with the fresh results), which
// later checks read: the region's address is read at each check, and a
// fresh region without one keeps the address it has. Its copies of the
// costly part are template[data-live-mirror] elements marked
// data-live-mirror-lasting: they are taken out of the region (the page's
// when watching starts, each answer's as it arrives), so they never count
// as a change to it, and the last such copy stays in effect through the
// checks that carry none, so a target held back while the reader points at
// it or uses it still catches up. A slow answer's copies and address are
// taken even while the reader holds the region's swap, so a held answer
// never makes the next checks ask again.
// A region whose every answer carries a copy that changes more often than
// the region itself may mark it lasting too, so that change alone never
// redraws the region (no page does so now, #2199).
//
// An in-place refresh (ui-v1.js, #519) can replace the region itself, such
// as when Dismiss on an integration's settings page swaps in the page's
// fresh status. The old region's watcher then stops (its page-wide
// listeners removed, its status line taken away), and a fresh region that
// is still pending is watched anew, from the parishkit:swap event ui-v1.js
// dispatches on the swapped-in content.
//
// A region marked [data-live-recheck-shown] (Loading parish data, #1353) is
// read once more, while settled, each time its page is shown again: the tab
// becomes visible, or the page comes back from the back/forward cache. What
// it says can change without any work running (a load discarded from another
// tab), and a settled region is otherwise never read again. A region still
// being watched is left to its watcher. Such a re-check never retries and
// never says anything under the region: any failed read (a 503 once setup
// has finished, a 409, a refusal or a network error) stops it quietly and
// leaves the settled region as it was, so nothing moves and nothing is
// polled again. A settled answer's data-live-follow link is followed as
// usual, so the page's other in-place regions (the step bar) are re-read
// with it.
(function () {
  "use strict";
  // Server clock minus this computer's clock. The times being counted from
  // (running times, and an export's download window, below) are server
  // times, so a computer whose clock is off would otherwise show a wrong
  // (even negative) elapsed time or end a window early or late. The Admin
  // session chrome renders the server's time into every Admin page; without
  // it, trust this clock. It is taken once, when the script loads, because
  // that stamp is the time the page was drawn: a region watched later (after
  // an in-place swap) is counted against the same stamp.
  const serverNow = Date.parse(
    document.querySelector("[data-admin-session]")?.getAttribute("data-server-now") || "");
  const skew = Number.isFinite(serverNow) ? serverNow - Date.now() : 0;
  const DELAYS = [2000, 2000, 3000, 4000, 6000, 8000, 10000];
  // After an hour of watching, slow down to SLOW_MS rather than stop: the
  // page has no manual Refresh link (#1586), and a page left open must not
  // go quiet while it still says "running". Reads are passive, so a slow
  // watch never keeps a sign-in alive; once the sign-in ends a read is
  // refused and watching stops.
  const GIVE_UP_MS = 60 * 60 * 1000;
  const SLOW_MS = 30 * 1000;
  // A check without a whole answer in this time is ended and tried again
  // like any failed one (#3781): the next check waits for this one, so a
  // hung connection would stop the page's updates without a word. Each check
  // after an ended one gets twice as long, up to CHECK_MAX_MS, until one
  // works: slow work (System health's data-live-slow-every recheck) still
  // gets its answer, and a stuck server isn't asked again every minute.
  const CHECK_MS = 60 * 1000;
  const CHECK_MAX_MS = 4 * 60 * 1000;
  // Said when a check is refused (signed out or no longer allowed), and
  // when a check fails and will be tried again; ui-v1.js's periodic re-read
  // says the same (#1586, #1647).
  const UPDATES_REFUSED = "Couldn't check for updates. Reload the page or sign in again.";
  const UPDATES_RETRYING = "Couldn't check for updates — retrying.";
  // Each watcher's check that stops it once its region has been replaced.
  const watchers = new Set();
  // Each region name's coarse status sentence (data-live-announce) last
  // read out or first shown, shared by the watchers of that name, so a
  // region swapped in by an in-place answer is announced only when its
  // status changed.
  const spoken = new Map();
  // The copy each mirror target last took (see mirror()), kept across a
  // restart's new watcher, so a target that was held still catches up.
  const mirrored = new WeakMap();
  // Each region's lasting mirror copies by name (data-live-mirror-lasting),
  // and when its last slow check (data-live-slow-every) was answered, both
  // kept across a restart's new watcher.
  const lastingCopies = new WeakMap();
  const slowChecked = new WeakMap();
  // Each region's way to check again at once (data-live-recheck).
  const restarts = new WeakMap();
  // The regions that said they are not current (data-live-not-current),
  // kept across a restart's new watcher so the next success is announced.
  const notCurrent = new WeakSet();
  // The regions a watcher is following now, so a settled region's re-check
  // when shown (data-live-recheck-shown) never starts a second watcher.
  const watched = new WeakSet();
  // The regions whose check was refused, each with what a
  // data-live-refused template took the place of (or null): all go on when
  // the same person signs in again (session-v1.js, #4061).
  const denied = new Map();
  // What the main mouse button went down on, until it is released. Not
  // :active, which a browser can leave set after a link was dragged. A menu
  // can take the release, so a move with no button down ends it too.
  let pressed = null;
  const lift = () => { pressed = null; };
  document.addEventListener("pointerdown", (event) => {
    if (event.button === 0) pressed = event.target;
  }, true);
  // The pointer's last place in the window, and whether the latest
  // pointermove left it: a browser may send one when only the page under a
  // resting pointer changed. Kept here, not by each watcher, since an
  // in-place answer starts a new one under the same resting pointer (#4450).
  let place = null;
  let moved = false;
  document.addEventListener("pointermove", (event) => {
    if (!event.buttons) lift();
    const now = `${event.clientX},${event.clientY}`;
    moved = place !== null && now !== place;
    place = now;
  }, true);
  ["pointerup", "pointercancel"].forEach((type) => document.addEventListener(type, lift, true));
  const isPressed = (node) => pressed !== null && node.contains(pressed);
  const announcerFor = (name) => [...document.querySelectorAll("[data-live-announcer]")]
    .find((node) => node.getAttribute("data-live-announcer") === name);
  // Read out ``region``'s coarse status when it differs from the last one.
  const speak = (region) => {
    const name = region.getAttribute("data-live-status");
    const text = region.getAttribute("data-live-announce") || "";
    const announcer = announcerFor(name);
    if (!announcer || text === (spoken.get(name) ?? "")) return;
    spoken.set(name, text);
    announcer.textContent = text;
  };
  // Watch ``region``; ``now`` checks at once instead of after the first delay.
  // ``once`` watches a settled region too: it is checked, and watching goes
  // on only if the fresh region is pending again.
  const watch = (region, now = false, once = false) => {
    if (!region || (!once && !region.hasAttribute("data-live-pending"))) return;
    watched.add(region);
    denied.delete(region);
    // This watcher's page-wide listeners, removed when it stops.
    const listening = new AbortController();
    const signal = listening.signal;

    const name = region.getAttribute("data-live-status");
    // A costly part's slow pace (see the header), and the copies of it that
    // stay in effect between slow checks.
    const slowEvery = Number(region.getAttribute("data-live-slow-every"));
    if (!slowChecked.has(region)) slowChecked.set(region, Date.now());
    if (!lastingCopies.has(region)) lastingCopies.set(region, new Map());
    const lasting = lastingCopies.get(region);

    function takeLasting(node) {
      // Move ``node``'s lasting copies into ``lasting`` (see the header).
      node.querySelectorAll("template[data-live-mirror-lasting]").forEach((source) => {
        lasting.set(source.getAttribute("data-live-mirror"), document.importNode(source, true));
        source.remove();
      });
    }
    takeLasting(region);

    function address() {
      // The address to read now, and whether it asks for a slow check. A
      // page whose own view counts as activity names a passive status URL
      // to read instead (same-origin paths only); otherwise it re-reads
      // itself. It is read each time, because a slow answer can change it.
      const own = region.getAttribute("data-live-url");
      const base = own && own.startsWith("/") && !own.startsWith("//")
        ? own : window.location.href;
      if (!(slowEvery > 0) || Date.now() - slowChecked.get(region) < slowEvery) {
        return { url: base, slow: false };
      }
      const url = new URL(base, window.location.href);
      url.searchParams.set("slow", "1");
      return { url: url.pathname + url.search, slow: true };
    }
    // When watching started, or (for a region with its own limit) when it
    // last brought new content.
    let started = Date.now();
    // When the latest check was sent. The limit is judged from it, not from
    // the moment its answer is read: if the clock jumps while a check is in
    // flight (a computer waking from sleep), the answer predates the jump, so
    // one fresh check must still run before watching stops.
    let asked = started;
    const ownLimit = Number(region.getAttribute("data-live-give-up"));
    const renews = Number.isFinite(ownLimit) && ownLimit > 0;
    const giveUp = renews ? Math.min(ownLimit, 3 * GIVE_UP_MS) : GIVE_UP_MS;
    // A fixed pace, when the region asks for one, within sensible bounds.
    const interval = Number(region.getAttribute("data-live-interval"));
    const fixed = Number.isFinite(interval) && interval > 0
      ? Math.min(Math.max(interval, 2000), 60000) : 0;
    // The page's first rendering is not news; announce only later changes.
    if (!spoken.has(name)) spoken.set(name, region.getAttribute("data-live-announce") || "");
    let attempt = 0;
    let timer = 0;
    let inFlight = false;
    let stopped = false;
    // Checks failed in a row, and whether the region says when it is not
    // current rather than under itself (see the header).
    let failures = 0;
    const said = new Set([region.textContent]); // for data-live-once
    let ended = 0; // checks ended at their limit since one last worked
    const saysCurrent = region.hasAttribute("data-live-not-current");

    // One status line after the region reports checking problems. A region
    // marked data-live-problem-id="<id>" gives the line that id, and while
    // the line says something each [data-live-problem-named] button names
    // it (aria-describedby) beside its own reason, so a Send held while a
    // test is pending also says that its status could not be checked (the
    // setup test pages, #1332).
    const problem = document.createElement("p");
    problem.className = "notice live-status-problem";
    problem.setAttribute("role", "status");
    problem.hidden = true;
    const problemId = region.getAttribute("data-live-problem-id");
    if (problemId) problem.id = problemId;
    region.after(problem);

    function say(text) {
      problem.textContent = text;
      problem.hidden = !text;
      if (!problemId) return;
      document.querySelectorAll("[data-live-problem-named]").forEach((button) => {
        const ids = (button.getAttribute("aria-describedby") || "").split(/\s+/)
          .filter((id) => id && id !== problemId);
        if (text) ids.push(problemId);
        if (ids.length) button.setAttribute("aria-describedby", ids.join(" "));
        else button.removeAttribute("aria-describedby");
      });
    }

    function localize(scope) {
      // Same parish date format as ui-v1.js applies at page load.
      if (window.ParishDates) window.ParishDates.localize(scope);
    }

    function ago(seconds) {
      // Whole units, rounded down, in the same words as the server's first
      // rendering (jobs/queue_wait.py waited_words).
      const [count, unit] = seconds < 60 ? [seconds, "second"]
        : seconds < 3600 ? [Math.floor(seconds / 60), "minute"]
          : [Math.floor(seconds / 3600), "hour"];
      return `${count} ${unit}${count === 1 ? "" : "s"} ago`;
    }

    function within(selector) {
      // The matches of ``selector`` in the region and in the mirror targets
      // outside it, which show this region's status elsewhere on the page.
      const outside = [...document.querySelectorAll("[data-live-mirror-target]")]
        .filter((target) => !region.contains(target))
        .flatMap((target) => [...target.querySelectorAll(selector)]);
      return [...region.querySelectorAll(selector), ...outside];
    }

    function elapsed() {
      // "started 12 seconds ago" beside a running indicator, when one has a time.
      within("time[data-live-since]").forEach((node) => {
        const date = new Date(node.dateTime);
        if (!Number.isFinite(date.getTime())) return;
        const seconds = Math.max(0, Math.floor((Date.now() + skew - date.getTime()) / 1000));
        node.textContent = ago(seconds);
      });
    }

    function stop(message) {
      stopped = true;
      window.clearTimeout(timer);
      window.clearInterval(ticker);
      listening.abort();
      watchers.delete(gone);
      watched.delete(region);
      if (message !== undefined) say(message);
      // A settled region's quiet re-check leaves no empty status line behind.
      if (once && !problem.textContent) problem.remove();
    }

    function sameOrigin(url) {
      // Whether ``url`` (a server-sent path) stays on this site.
      try {
        return new URL(url, window.location.href).origin === window.location.origin;
      } catch {
        return false;
      }
    }

    function settleUnavailable(refusal) {
      // Replace the region with the not_available refusal's sentence and
      // its same-origin link, read it out, and stop watching (see the
      // header). Text only: nothing from the answer is parsed as HTML.
      // Unlike an ordinary swap it does not wait for a focused control:
      // the controls it removes (Cancel go-live) can no longer act, so
      // focus moves to the way forward instead of dropping to the page.
      const line = document.createElement("p");
      line.setAttribute("data-live-unavailable", "");
      line.textContent = refusal.message;
      const link = refusal.link;
      let target = line;
      if (link && link.url && sameOrigin(link.url)) {
        const anchor = document.createElement("a");
        anchor.href = link.url;
        anchor.textContent = link.label || "";
        line.append(" ", anchor);
        target = anchor;
      } else {
        line.tabIndex = -1;
      }
      const hadFocus = region.contains(document.activeElement);
      region.replaceChildren(line);
      if (hadFocus) target.focus({ preventScroll: true });
      region.removeAttribute("data-live-pending");
      region.setAttribute("data-live-state", "unavailable");
      region.setAttribute("data-live-announce", line.textContent);
      speak(region);
      stop("");
    }

    async function unavailableRefusal(response) {
      // The refusal of a 409 answered with the closed not_available code,
      // or null for any other 409 (or a body that is not that JSON).
      try {
        const body = await response.json();
        const refused = (body.errors || []).find((error) => error.code === "not_available");
        if (!refused) return null;
        // The closed code's own message when the answer has no refusal.
        return { message: refused.message || "", ...(body.refusal || {}) };
      } catch {
        return null;
      }
    }

    function current(value) {
      // Tell the page whether the region is current (data-live-not-current
      // regions only), once per change. Once current again, the region's
      // sentence is read out again: it says what the page shows now.
      if (!saysCurrent || value === !notCurrent.has(region)) return;
      if (value) notCurrent.delete(region);
      else notCurrent.add(region);
      region.dispatchEvent(new CustomEvent("parishkit:live-current", {
        bubbles: true, detail: { current: value }
      }));
      // check() forgot the last sentence before adopting the fresh region,
      // so it is read out once: by adopt() when it changed, else here.
      if (value) speak(region);
    }

    // An in-place refresh (ui-v1.js) replaced the region: the fresh one has
    // its own watcher, so this one stops quietly and takes its status line.
    function gone() {
      if (region.isConnected) return false;
      stop();
      problem.remove();
      return true;
    }

    function schedule() {
      // The next check: the region's pace, or SLOW_MS (or a slower fixed
      // pace) once the watch has passed its limit. Nothing is scheduled while
      // the tab is hidden; the visibilitychange and pageshow listeners below
      // check again at once.
      window.clearTimeout(timer);
      if (stopped || gone() || document.visibilityState !== "visible") return;
      const slow = asked - started > giveUp;
      timer = window.setTimeout(check, slow
        ? Math.max(SLOW_MS, fixed) : fixed || DELAYS[Math.min(attempt, DELAYS.length - 1)]);
      attempt += 1;
    }

    // Controls the Admin has typed into or changed since the last swap. A
    // kept element survives every swap, so its controls need no hold.
    let edited = false;
    const edit = (event) => {
      if (!(event.target instanceof Element && event.target.closest("[data-live-keep]"))) {
        edited = true;
      }
    };
    region.addEventListener("input", edit);
    region.addEventListener("change", edit);

    // When the Admin began selecting text in the region (0 when not), kept up
    // to date as the selection changes, so the hold is measured from the
    // moment the selection was made, not from the first poll that saw it.
    let selectingSince = 0;
    // A selection holds the swap for at most this long; then it is replaced.
    const SELECTION_HOLD_MS = 60 * 1000;

    function selecting() {
      // Whether text inside the region is selected right now.
      const selection = window.getSelection ? window.getSelection() : null;
      return Boolean(selection && !selection.isCollapsed && selection.rangeCount
        && region.contains(selection.getRangeAt(0).commonAncestorContainer));
    }

    document.addEventListener("selectionchange", () => {
      if (!selecting()) selectingSince = 0;
      else if (!selectingSince) selectingSince = Date.now();
    }, { signal });

    function holders() {
      // The elements outside the region that hold its swaps (see the header).
      return [...document.querySelectorAll("[data-live-hover-hold]")].filter((node) =>
        node.getAttribute("data-live-hover-hold") === name && !region.contains(node));
    }

    // What a pointer over a holder could press: an available button anywhere
    // in it, or the control under the pointer itself, or an open tip or menu.
    const PRESSABLE = 'button:not(:disabled, [aria-disabled="true"]), a[href]:hover, '
      + 'button:hover, summary:hover, [aria-expanded="true"]';
    // Whether the pointer may be on its way to a control of a holder: not
    // after it was seen at rest where there was nothing to press, until it
    // moves over the holder or the wheel brings a control under it.
    let aiming = true;
    document.addEventListener("pointermove", (event) => {
      if (!aiming && moved) aiming = holders().some((node) => node.contains(event.target));
    }, { signal });
    document.addEventListener("wheel", () => { aiming = true; }, { signal, passive: true });

    function pointed(node) {
      // Whether the pointer over the [data-live-hover-hold] element ``node``
      // holds what is in and above it (see the header). One with no name
      // (System health's tiles) holds whatever the pointer is over in it.
      if (!node.matches(":hover")) return false;
      if (!node.getAttribute("data-live-hover-hold")) return true;
      if (node.querySelector(PRESSABLE) === null) aiming = false;
      return aiming;
    }

    function heldOutside() {
      // Whether the pointer holds a holder, the mouse button is down on it,
      // or it has an open part.
      return holders().some((node) => pointed(node) || isPressed(node)
        || node.querySelector("[data-live-hold-open]") !== null);
    }

    // Whether a check's answer was held back by a holder, so the hold's end
    // checks again at once instead of waiting for the next poll.
    let heldBack = false;

    function release(event) {
      // A holder's hold may have ended (the pointer left it, or an in-place
      // answer swapped it): check again now if an answer was held back.
      const target = event.target instanceof Element ? event.target : null;
      const holder = target?.closest("[data-live-hover-hold]");
      if (!heldBack || !holder || holder.getAttribute("data-live-hover-hold") !== name) return;
      // :hover follows the pointer only once this event is handled.
      window.setTimeout(() => {
        if (stopped || !heldBack || heldOutside()) return;
        heldBack = false;
        window.clearTimeout(timer);
        check();
      }, 0);
    }
    document.addEventListener("pointerout", release, { signal });
    document.addEventListener("parishkit:swap", release, { signal });

    function busy() {
      // A focused or edited form control inside the region must not be
      // replaced: that would lose what the Admin is typing. Focused links and
      // disclosures do not hold the swap (a mouse click focuses them too, and
      // would freeze the region); adopt() puts focus back on them instead.
      const active = document.activeElement;
      const holding = selecting() && selectingSince
        && Date.now() - selectingSince < SELECTION_HOLD_MS;
      if (heldOutside()) {
        heldBack = true;
        return true;
      }
      heldBack = false;
      // A control in a kept element never holds it: the swap moves that
      // element and focuses the control again (adopt()). Nor does a focused
      // button that yields, except while it is pressed or its request is out
      // (ui-v1.js marks the button, its form or the region aria-busy). A
      // mouse button held down on anything in the region holds it: the click
      // would otherwise lose its link (#4450).
      const acting = [...region.querySelectorAll("[data-live-yield]")].some((button) =>
        button.matches(":active") || button.closest('[aria-busy="true"]'));
      return edited || acting || isPressed(region) || Boolean(holding)
        || Boolean(active && active !== region
        && region.contains(active) && !active.closest("[data-live-keep], [data-live-yield]")
        && active.matches("input, select, textarea, button, [contenteditable]"));
    }

    function focusKey(node) {
      // How to find the focused element again in the new markup: its id, else
      // its tag, link target and text.
      if (!node || node === region || !region.contains(node)) return null;
      return node.id ? { id: node.id }
        : { tag: node.tagName, href: node.getAttribute("href"), text: node.textContent };
    }

    function refocus(key) {
      // Focus the new element matching ``key`` without scrolling, if any.
      if (!key) return;
      const match = key.id ? document.getElementById(key.id)
        : [...region.querySelectorAll(key.tag)].find((node) =>
          node.getAttribute("href") === key.href && node.textContent === key.text);
      if (match && region.contains(match)) match.focus({ preventScroll: true });
    }

    function yielding(node) {
      // Where the focused button ``node`` is, if it yields (data-live-yield):
      // its top in the window, or null while it is out of view, and the id
      // of what takes focus when the fresh region has no such control. Null
      // for anything else.
      const button = node && region.contains(node) ? node.closest("[data-live-yield]") : null;
      if (!button) return null;
      const box = button.getBoundingClientRect();
      const seen = box.bottom > 0 && box.top < window.innerHeight;
      return { top: seen ? box.top : null, instead: button.getAttribute("data-live-yield") };
    }

    function settleYield(held) {
      // After a swap, keep the fresh control that took focus where the
      // button was in the window, or focus what stands in for it.
      if (!held) return;
      const active = document.activeElement;
      if (region.contains(active)) {
        if (held.top !== null) window.scrollBy({
          top: active.getBoundingClientRect().top - held.top, behavior: "instant" });
        return;
      }
      const instead = document.getElementById(held.instead);
      if (!instead || !region.contains(instead)) return;
      instead.tabIndex = -1;
      instead.focus({ preventScroll: true });
    }

    function freshTokens(fresh) {
      // An unchanged status still takes the fresh copy's CSRF tokens, so its
      // forms keep working after the token changes (a new sign-in in another
      // tab), without rebuilding the region.
      const name = 'input[name="csrfmiddlewaretoken"]';
      const inputs = fresh.querySelectorAll(name);
      region.querySelectorAll(name).forEach((input, index) => {
        if (inputs[index]?.value) input.value = inputs[index].value;
      });
    }

    function markup(node) {
      // What the server said, without how this browser worded its times:
      // ui-v1.js and this script rewrite <time> text in place (local dates,
      // "2 minutes ago"), so comparing raw HTML would rebuild the region on
      // the first poll even when nothing changed. A form's CSRF token differs
      // in every answer, so it never counts (freshTokens). A kept element's
      // contents are the reader's, not the status, so they never count either.
      const copy = node.cloneNode(true);
      copy.querySelectorAll("time").forEach((time) => { time.textContent = ""; });
      copy.querySelectorAll('input[name="csrfmiddlewaretoken"]').forEach((input) => {
        input.removeAttribute("value");
      });
      copy.querySelectorAll("[data-live-keep]").forEach((kept) => { kept.replaceChildren(); });
      return copy.innerHTML;
    }

    function fillToken(root) {
      // An empty CSRF field in polled markup (which carries none, so it stays
      // the same from poll to poll) takes this page's own token.
      const token = document.querySelector('input[name="csrfmiddlewaretoken"][value]:not([value=""])');
      if (!token) return;
      root.querySelectorAll('input[name="csrfmiddlewaretoken"]').forEach((input) => {
        if (!input.value) input.value = token.value;
      });
    }

    function keepLive(fresh) {
      // Put each live kept element that has contents in place of its copy
      // in ``fresh`` (a fragment of the fresh region's children), so a swap
      // moves it rather than rebuilding it; an empty one is left to be
      // replaced by its copy, whose CSRF field takes this page's token.
      const live = new Map([...region.querySelectorAll("[data-live-keep]")]
        .filter((node) => node.firstElementChild || node.textContent.trim())
        .map((node) => [node.getAttribute("data-live-keep"), node]));
      fresh.querySelectorAll("[data-live-keep]").forEach((copy) => {
        const kept = live.get(copy.getAttribute("data-live-keep"));
        if (!kept) {
          fillToken(copy);
          return;
        }
        const key = copy.getAttribute("data-live-keep-key");
        if (key !== null) {
          kept.setAttribute("data-live-keep-key", key);
          kept.querySelectorAll("[data-live-keep-for]").forEach((part) => {
            if (part.getAttribute("data-live-keep-for") !== key) stale(part);
          });
        }
        copy.replaceWith(kept);
      });
      return fresh;
    }

    function stale(part) {
      // ``part`` is about something the status no longer shows: say so on
      // its reserved line and hold its buttons (see the header).
      if (part.hasAttribute("data-live-stale")) return;
      part.setAttribute("data-live-stale", "");
      const note = part.querySelector("[data-live-stale-note]");
      if (note) note.textContent = note.getAttribute("data-live-stale-note");
      part.querySelectorAll("[data-live-stale-holds]").forEach((button) => {
        button.setAttribute("autocomplete", "off");
        button.setAttribute("data-live-stale-gated", "");
        button.disabled = true;
      });
    }

    // The markup last adopted, so an unchanged poll leaves the live region
    // alone: rebuilding it would make screen readers repeat the same status
    // and lose the reader's place.
    let lastMarkup = markup(region);

    function checked() {
      // "Last checked" lines (time[data-live-checked], usually outside the
      // region so they never count as a change) move to this successful check.
      document.querySelectorAll("time[data-live-checked]").forEach((node) => {
        node.dateTime = new Date(Date.now() + skew).toISOString();
        node.textContent = node.dateTime;
        localize(node.parentNode);
      });
      // A coming time worded against today ("3:10 PM tomorrow") is worded
      // again on every check, so it stays right across midnight. Only its
      // text changes, which the markup comparison ignores.
      within("time[data-time-day]").forEach((node) => {
        localize(node.parentNode);
      });
    }

    function scrollKey(node, index) {
      // A wide table's identity across a swap: its caption, else its position.
      const caption = node.querySelector("caption");
      return caption ? `caption:${caption.textContent.trim()}` : `index:${index}`;
    }

    function mirror() {
      // A region may carry copies of controls that live elsewhere on the page
      // (template[data-live-mirror="name"]), such as a button whose state the
      // status decides but which sits outside the region so a poll never
      // discards what is open beside it (System health's Take a backup now,
      // #530). Each copy replaces the contents of the matching
      // [data-live-mirror-target="name"], unless the reader is using a
      // control in it. An empty CSRF field in the copy takes this page's own
      // token (the polled markup carries none, so it stays the same from poll
      // to poll).
      //
      // It runs after every successful poll, not only when the region
      // changed: a copy skipped because the reader was using the target (or
      // a target an in-place answer just put back) must catch up once they
      // move on, even if the region stays the same from then on. Each target
      // remembers the copy it last took (mirrored), so an unchanged copy is
      // not put in again and the target's markup stays put between polls.
      //
      // A target inside a kept element (data-live-keep) is the reader's, not
      // the status, so it is mirrored too, as one outside the region is.
      //
      // The lasting copies (data-live-mirror-lasting) are kept outside the
      // region and used alongside its own (see the header).
      const sources = new Map(lasting);
      region.querySelectorAll("template[data-live-mirror]").forEach((source) => {
        sources.set(source.getAttribute("data-live-mirror"), source);
      });
      sources.forEach((source, mirrorName) => {
        const html = source.innerHTML;
        document.querySelectorAll("[data-live-mirror-target]").forEach((target) => {
          if (target.getAttribute("data-live-mirror-target") !== mirrorName) return;
          if (region.contains(target) && !target.closest("[data-live-keep]")) return;
          if (target.contains(document.activeElement) || isPressed(target)) return;
          // A part marked changed (data-live-stale) keeps what it showed: a
          // later copy must not give its held buttons back (#530).
          if (target.closest("[data-live-stale]")) return;
          const holder = target.hasAttribute("data-live-mirror-hold")
            && target.closest("[data-live-hover-hold]");
          if (holder && pointed(holder)) return;
          if (mirrored.get(target) === html) return;
          const copy = source.content.cloneNode(true);
          fillToken(copy);
          // A wide table keeps its sideways scroll, as in the region.
          const sideways = new Map([...target.querySelectorAll(".table-scroll")]
            .map((node, index) => [scrollKey(node, index), node.scrollLeft]));
          if (target.hasAttribute("data-live-mirror-room")) {
            target.style.minHeight = `${target.getBoundingClientRect().height}px`;
          }
          target.replaceChildren(copy);
          mirrored.set(target, html);
          localize(target);
          // A target marked data-live-mirror-enhance holds a form the page
          // script must wire as it wires a swapped region (its complete
          // gate, conditional fields): Change status's Cancel this change
          // form and dialog (#2808).
          if (target.hasAttribute("data-live-mirror-enhance")) window.ParishRegions?.enhance(target);
          target.querySelectorAll(".table-scroll").forEach((node, index) => {
            const offset = sideways.get(scrollKey(node, index));
            if (offset) node.scrollLeft = offset;
          });
        });
      });
      elapsed();
    }

    function rekey() {
      // Mark each keyed part outside the region that is about something the
      // status no longer shows (see the header).
      region.querySelectorAll("[data-live-key]").forEach((source) => {
        const keyName = source.getAttribute("data-live-key");
        const value = source.getAttribute("data-live-key-value") || "";
        document.querySelectorAll("[data-live-keyed]").forEach((keyed) => {
          if (keyed.getAttribute("data-live-keyed") !== keyName || region.contains(keyed)) return;
          keyed.querySelectorAll("[data-live-keep-for]").forEach((part) => {
            if (part.getAttribute("data-live-keep-for") !== value) stale(part);
          });
        });
      });
    }

    // Each target was rendered with the page, from the same state as the copy
    // the region carries now, so record that copy as already taken. Otherwise
    // the first poll would replace an unchanged button, and a click landing
    // just then (WebKit) could be lost with the old button. A target an
    // earlier watcher of this page already filled keeps what it took.
    [...region.querySelectorAll("template[data-live-mirror]"), ...lasting.values()].forEach((source) => {
      const mirrorName = source.getAttribute("data-live-mirror");
      document.querySelectorAll("[data-live-mirror-target]").forEach((target) => {
        if (target.getAttribute("data-live-mirror-target") === mirrorName
            && !mirrored.has(target)) {
          mirrored.set(target, source.innerHTML);
        }
      });
    });

    function adopt(fresh) {
      // Keep the region element (and its live announcement); replace what it says.
      const freshMarkup = markup(fresh);
      if (freshMarkup === lastMarkup
          && fresh.hasAttribute("data-live-pending") === region.hasAttribute("data-live-pending")) {
        freshTokens(fresh);
        return;
      }
      lastMarkup = freshMarkup;
      if (renews) started = Date.now();
      // Focus in a kept element stays on the same element, which the swap
      // moves (removing it from the document drops its focus); any other is
      // found again in the new markup.
      const active = document.activeElement;
      const keptFocus = active && region.contains(active)
        && active.closest("[data-live-keep]") ? active : null;
      const key = keptFocus ? null : focusKey(active);
      const held = keptFocus ? null : yielding(active);
      // Wide tables scroll sideways inside .table-scroll; keep each one's
      // offset, matching tables by their caption (a table can come or go
      // above another one), else by position. The page's own scroll is left
      // to the browser's scroll anchoring, which keeps the reader's place when
      // the region above them changes height.
      const sideways = new Map([...region.querySelectorAll(".table-scroll")]
        .map((node, index) => [scrollKey(node, index), node.scrollLeft]));
      // Anchoring cannot help at the foot of the page, where a shorter status
      // (Applied is shorter than its running indicator) shortens the page and
      // the browser pulls everything above down. A region inside a
      // [data-keep-height] one (a review or status region, ui-v1.js)
      // therefore keeps the height of that one the reader's place needs
      // (#736): enough that the page's foot stays at or below the viewport's
      // bottom edge (a copy of ui-v1.js's heldHeight; see it for why).
      const keep = region.closest("[data-keep-height]");
      if (keep) {
        const root = document.documentElement;
        const height = keep.getBoundingClientRect().height;
        const below = window.scrollY + root.clientHeight - (root.scrollHeight - height);
        const need = Math.min(height, below);
        keep.style.minHeight = need > 0 ? `${need}px` : "";
      }
      const nodes = document.createDocumentFragment();
      nodes.append(...[...fresh.childNodes].map((node) => document.importNode(node, true)));
      // A data-grow-only part keeps at least the height it has now (see the
      // header), so what follows it doesn't rise under the pointer (UI-R-011).
      region.querySelectorAll("[data-grow-only][id]").forEach((node) => {
        const copy = nodes.querySelector(`[data-grow-only]#${CSS.escape(node.id)}`);
        const height = node.getBoundingClientRect().height;
        if (copy && height) copy.style.minHeight = `${height}px`;
      });
      region.replaceChildren(keepLive(nodes));
      // Mirror the fresh region's attributes (pending, state markers such as
      // data-export-state) so the page and its tests see the current state.
      [...region.attributes].forEach((attribute) => {
        if (attribute.name !== "data-live-url" && !fresh.hasAttribute(attribute.name)) {
          region.removeAttribute(attribute.name);
        }
      });
      [...fresh.attributes].forEach((attribute) => {
        region.setAttribute(attribute.name, attribute.value);
      });
      if (region.hasAttribute("data-live-once")) {
        // Quiet for this swap only: polite again well before the next poll.
        if (said.has(region.textContent)) {
          region.setAttribute("aria-live", "off");
          window.setTimeout(() => region.setAttribute("aria-live", "polite"), 1000);
        }
        said.add(region.textContent);
      }
      localize(region);
      elapsed();
      refocus(key);
      if (keptFocus && keptFocus.isConnected && document.activeElement !== keptFocus) {
        keptFocus.focus({ preventScroll: true });
      }
      region.querySelectorAll(".table-scroll").forEach((node, index) => {
        const offset = sideways.get(scrollKey(node, index));
        if (offset) node.scrollLeft = offset;
      });
      settleYield(held);
      announce();
      // A poll that brings a ready Download in starts its window check: this
      // swap is the region's own, so no parishkit:swap event (whose listener
      // above would watch the region again) reaches expire(). Polls answer
      // after the script's main block has run, so expire() is defined.
      expire();
      // A dialog's note that stood in the region is drawn again (ui-v1.js).
      region.dispatchEvent(new CustomEvent("parishkit:polled", { bubbles: true }));
    }

    function announce() {
      // Polite and only on change, so a screen reader is not interrupted by
      // every poll's new counts.
      speak(region);
    }

    function refreshPage(link) {
      // Bring the rest of this page up to date where the reader is, as the
      // task page does when its task ends (#869): the region shows the end,
      // but the history table and Retry panels outside it were drawn when the
      // page opened. The link is followed through ui-v1.js's in-place
      // refresh, which re-reads this same address (so a history page or sort
      // the reader chose is kept) and swaps every in-place region; marked
      // data-in-place-quiet, it moves no focus and announces nothing, since
      // this region's own aria-live already said the work ended. A page with
      // no in-place region has nothing more to show.
      const target = document.querySelector("[data-in-place-region][id], [data-table-region][id]");
      if (!target) return;
      const here = new URL(window.location.href);
      here.hash = target.id;
      link.href = here.href;
      link.click();
    }

    function finish() {
      stop("");
      const follow = region.querySelector("a[data-live-follow]");
      if (follow?.hasAttribute("data-reread")) {
        // A report's figures status (#1586): newer figures are ready, so
        // ui-v1.js re-reads this page's own address once, passively, as a
        // page's periodic re-read does (it waits while the reader is busy
        // and retries a failed read), and the fresh region is watched anew.
        follow.dispatchEvent(new CustomEvent("parishkit:reread", {bubbles: true}));
        return;
      }
      if (follow) {
        // An in-place link naming only a fragment re-reads this page
        // (#869); one naming an address is clicked as it is (#519).
        if (follow.hasAttribute("data-in-place") && follow.getAttribute("href").startsWith("#")) refreshPage(follow);
        else if (follow.hasAttribute("data-in-place")) follow.click();
        else window.location.assign(follow.href);
        return;
      }
      const form = region.querySelector("form[data-live-autosubmit]");
      if (form) {
        form.querySelector("button")?.focus();
        form.requestSubmit();
      }
    }

    async function check() {
      if (stopped || gone() || inFlight || document.visibilityState !== "visible") return;
      // The page is hidden; parishkit:signed-in checks at once.
      if (document.documentElement.hasAttribute("data-signed-out")) return;
      inFlight = true;
      asked = Date.now();
      const { url: source, slow } = address();
      // A window timer, not AbortSignal.timeout, so a test's fake clock can
      // run it out. It also covers reading the answer's body.
      const hung = new AbortController();
      const limitMs = Math.min(CHECK_MS * 2 ** ended, CHECK_MAX_MS);
      const limit = window.setTimeout(() => {
        ended += 1;
        if (!stopped && !gone()) {
          console.warn(`Stewardship: ended a check for updates of "${name}": no whole answer, `
            + `limit ${limitMs} ms, elapsed ${Date.now() - asked} ms.`);
        }
        hung.abort();
      }, limitMs);
      try {
        const response = await fetch(source, {
          credentials: "same-origin",
          cache: "no-store",
          // An automatic read, as ui-v1.js's PASSIVE_READ: its answer brings
          // no new session cookie, so ending it above loses none (#3991).
          headers: { Accept: "text/html", "X-ParishKit-Read": "passive" },
          signal: hung.signal
        });
        // A reply that arrives after the page went away (pagehide), or after
        // an in-place refresh replaced the region, must not swap, finish or
        // navigate.
        if (stopped || gone()) return;
        // A settled region's quiet re-check stops at any failed read.
        if (once && (!response.ok || response.redirected)) {
          stop("");
          return;
        }
        if (response.status === 410) {
          // Gone for good, such as an export that ended while it was being
          // prepared (cancelled elsewhere, #1398): a settled answer, never
          // retried. Its page's [data-live-gone] notice takes the
          // region's place, so the page says why and links back.
          const parsed = new DOMParser().parseFromString(await response.text(), "text/html");
          if (stopped || gone()) return;
          const answer = parsed.querySelector("[data-live-gone]");
          if (answer) {
            region.replaceChildren(document.importNode(answer, true));
            region.removeAttribute("data-live-pending");
            region.setAttribute("data-live-state", "gone");
            stop("");
            return;
          }
        }
        if (response.status === 409) {
          // The page became unavailable while watched (see the header);
          // any other 409 falls through and is retried.
          const refusal = await unavailableRefusal(response);
          if (stopped || gone()) return;
          if (refusal) {
            settleUnavailable(refusal);
            return;
          }
        }
        if ([400, 401, 403, 404, 410].includes(response.status) || response.redirected) {
          // Signed out, no longer allowed, gone, or refused as a bad request
          // (such as Slack turned off): retrying cannot help.
          const settled = region.querySelector("template[data-live-refused]");
          denied.set(region, settled && {
            nodes: [...region.childNodes], state: region.getAttribute("data-live-state") });
          document.dispatchEvent(new Event("parishkit:session-doubt"));
          if (settled) {
            region.replaceChildren(settled.content.cloneNode(true));
            region.removeAttribute("data-live-pending");
            region.setAttribute("data-live-state", "unknown");
            stop("");
            return;
          }
          stop(saysCurrent ? undefined : UPDATES_REFUSED);
          current(false);
          return;
        }
        if (!response.ok) throw new Error("status unavailable");
        const parsed = new DOMParser().parseFromString(await response.text(), "text/html");
        if (stopped || gone()) return;
        const fresh = [...parsed.querySelectorAll("[data-live-status]")]
          .find((node) => node.getAttribute("data-live-status") === name);
        if (!fresh) throw new Error("status region missing");
        failures = 0;
        ended = 0;
        say("");
        // A slow answer's lasting copies and address are taken at once,
        // even while the swap below is held, and the slow check counts from
        // when it was sent (see the header).
        takeLasting(fresh);
        if (slow) {
          const own = fresh.getAttribute("data-live-url");
          if (own) region.setAttribute("data-live-url", own);
          slowChecked.set(region, asked);
        }
        if (busy()) {
          // Wait for the Admin; check again later without replacing their
          // input. "Last checked" stays put: the region was not brought up
          // to date.
          schedule();
          return;
        }
        // Back from not current: the sentence is read out again even if it
        // did not change (see current()).
        if (notCurrent.has(region)) spoken.delete(name);
        adopt(fresh);
        mirror();
        rekey();
        checked();
        current(true);
        if (region.hasAttribute("data-live-pending")) schedule();
        else finish();
      } catch {
        if (stopped) return;
        if (once) {
          stop("");
          return;
        }
        failures += 1;
        if (!saysCurrent) say(UPDATES_RETRYING);
        else if (failures >= 3) current(false);
        schedule();
      } finally {
        window.clearTimeout(limit);
        inFlight = false;
      }
    }

    const ticker = window.setInterval(elapsed, 1000);
    elapsed();
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible" && !stopped) check();
      else window.clearTimeout(timer);
    }, { signal });
    // Stop when the page goes away for good: an in-place answer shown as the
    // whole page (ui-v1.js) keeps this window, so this poller would otherwise
    // run beside the new page's own; check() also ignores a reply that
    // arrives after this (#562). A page kept in the back/forward cache
    // (persisted) resumes as before.
    window.addEventListener("pagehide", (event) => { if (!event.persisted) stop(); }, { signal });
    // Back from the back/forward cache: the page may be long out of date,
    // so check at once rather than wait for a timer frozen with it.
    window.addEventListener("pageshow", (event) => {
      if (event.persisted && !stopped) {
        window.clearTimeout(timer);
        check();
      }
    }, { signal });
    document.addEventListener("parishkit:signed-in", () => {
      window.clearTimeout(timer);
      check();
    }, { signal });
    // Check again at once (``now``), or watch from the region's first
    // delay: a stopped watcher hands over to a fresh one. Only a check at
    // once disturbs a watcher that is still running.
    restarts.set(region, (now = true) => {
      if (gone()) return;
      if (!stopped) {
        if (!now) return;
        window.clearTimeout(timer);
        check();
        return;
      }
      problem.remove();
      watch(region, now);
    });
    if (now) check();
    else schedule();
    watchers.add(gone);
  };
  // Check the region named ``name`` again now (see the header).
  const recheck = (name) => {
    const region = [...document.querySelectorAll("[data-live-status]")]
      .find((node) => node.getAttribute("data-live-status") === name);
    if (region) restarts.get(region)?.();
  };
  document.addEventListener("parishkit:signed-in", () => {
    const regions = [...denied];
    denied.clear();
    regions.forEach(([region, before]) => {
      if (before) {
        region.replaceChildren(...before.nodes);
        region.setAttribute("data-live-pending", "");
        if (before.state === null) region.removeAttribute("data-live-state");
        else region.setAttribute("data-live-state", before.state);
      }
      restarts.get(region)();
    });
  });
  // The id of the [data-live-recheck] region whose form was last submitted,
  // until its answer is swapped in.
  let answering = null;
  document.addEventListener("submit", (event) => {
    // A review dialog's Apply (#1356) answers the action whose button opened
    // it, inside the region, so it keeps that region as the one answering.
    if (event.target instanceof Element && event.target.closest("dialog")) return;
    const owner = event.target instanceof Element && event.target.closest("[data-live-recheck][id]");
    answering = owner ? owner.id : null;
  }, true);
  // Read each settled region marked data-live-recheck-shown once more.
  const recheckShown = () => {
    document.querySelectorAll("[data-live-status][data-live-recheck-shown]:not([data-live-pending])")
      .forEach((region) => { if (!watched.has(region)) watch(region, true, true); });
  };
  window.addEventListener("pageshow", (event) => { if (event.persisted) recheckShown(); });
  // ui-v1.js hands a report's figures status back after its follow-up
  // reads failed (#1586): the region, marked pending again with a slow
  // data-live-interval, is watched from its first delay.
  document.addEventListener("parishkit:live-watch", (event) => {
    const region = event.target;
    if (!(region instanceof Element) || !region.matches("[data-live-status]")) return;
    const restart = restarts.get(region);
    if (restart) restart(false);
    else if (!watched.has(region)) watch(region);
  });
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") recheckShown();
  });
  const first = document.querySelector("[data-live-status]");
  if (first) spoken.set(first.getAttribute("data-live-status"), first.getAttribute("data-live-announce") || "");
  watch(first);
  document.addEventListener("parishkit:swap", (event) => {
    // gone() stops (and so drops) each watcher whose region was replaced.
    [...watchers].forEach((gone) => gone());
    const fresh = event.target;
    if (!(fresh instanceof Element)) return;
    // An action region's answer: bring the rest of the page up to date.
    if (answering && fresh.id === answering && fresh.hasAttribute("data-live-recheck")) {
      answering = null;
      recheck(fresh.getAttribute("data-live-recheck"));
    }
    const region = fresh.matches("[data-live-status]") ? fresh : fresh.querySelector("[data-live-status]");
    if (!region) return;
    // An in-place swap reads out a changed coarse status, as a poll would.
    speak(region);
    watch(region);
  });

  // Download windows (#1398; UX conventions, "Point-in-time downloads"). A
  // ready export's Download form names its window's end (data-download-until).
  // When the end passes while the page is open, Download is disabled in
  // place, marked data-download-ended-gated (one of ui-v1.js's GATE_MARKS, so
  // no other gate enables it again), and the [data-download-window] line just
  // below it shows its expired sentence instead of "Ready to download until".
  // Both sentences share the line's one grid cell (stewardship-reports.css
  // .export-window), so its height never changes and nothing moves. The end is
  // a server time, so it is counted by the server's clock (``skew``, above).
  // It is checked when the page loads, when it is shown again (Back, or a
  // hidden tab), after every in-place swap and every live poll that changes a
  // region (adopt(), above), and every second only while some Download is
  // still open, so a copy shown at or after its end never offers Download and
  // a page with none runs no timer. This is a convenience: after the end the
  // server answers Download with its 410 "no longer available" page.
  let ticking = 0;
  const expire = () => {
    // Disable each Download whose window has ended and say so on its line.
    document.querySelectorAll("form[data-download-until]").forEach((form) => {
      const end = Date.parse(form.getAttribute("data-download-until"));
      if (!Number.isFinite(end) || Date.now() + skew < end) return;
      form.removeAttribute("data-download-until");
      const line = form.closest("[data-live-status]")?.querySelector("[data-download-window]");
      const ended = line?.querySelector("[data-window-ended]");
      let focused = false;
      form.querySelectorAll('button[type="submit"]').forEach((button) => {
        focused ||= document.activeElement === button;
        button.setAttribute("autocomplete", "off");
        button.disabled = true;
        button.setAttribute("data-download-ended-gated", "");
        if (ended?.id) button.setAttribute("aria-describedby", ended.id);
      });
      if (!line || !ended) return;
      line.querySelector("[data-window-open]")?.setAttribute("data-window-off", "");
      ended.removeAttribute("data-window-off");
      // A keyboard reader on Download keeps a place: the reason's link,
      // which sits just below it, so nothing scrolls.
      if (focused) ended.querySelector("a")?.focus({ preventScroll: true });
    });
    // Tick only while a Download is still open; a swap that brings a ready
    // form in starts the timer again.
    const open = document.querySelector("form[data-download-until]") !== null;
    if (open && !ticking) ticking = window.setInterval(expire, 1000);
    else if (!open && ticking) {
      window.clearInterval(ticking);
      ticking = 0;
    }
  };
  expire();
  window.addEventListener("pageshow", expire);
  document.addEventListener("visibilitychange", expire);
  document.addEventListener("parishkit:swap", expire);
})();
