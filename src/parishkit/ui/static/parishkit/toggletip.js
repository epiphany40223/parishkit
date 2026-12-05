/*
 * ParishKit "i" toggletip (#2610, UI-R-005).
 *
 * A small button beside a label that shows or hides one short note, on
 * click, tap, Enter or Space; never on hover. Load it with
 * <script src defer>, beside toggletip.css. The markup is
 * the whole interface (docs/specs/ui-conventions/spec.md, Family
 * components): a button with data-tip-toggle, and the note its
 * aria-controls names.
 *
 * Its listeners are on the document, not on each button, so a tip drawn
 * after the page loaded (a region swapped in place, a form a script builds)
 * works with no call, and one that is removed leaves nothing behind. The
 * listeners an open note needs (scroll, resize, its observer) go when it
 * closes. Only one note is open at a time.
 *
 * The note is said once, by the one polite live region this script makes;
 * the note itself is not live and does not describe its button. No timing
 * decides where focus goes: focus stays on the button.
 */
(function () {
  "use strict";
  const root = document.documentElement;
  // A second copy of this file would toggle each note twice.
  if (root.hasAttribute("data-tips")) return;
  root.setAttribute("data-tips", "");

  // How near the viewport's edge, and its button, a note may come, in px.
  const EDGE = 8;
  const GAP = 6;
  // How long the said words stay in the live region: long enough to be
  // said, then gone, so the note is the one copy met when reading on.
  const SAID_MS = 1500;

  const POPOVER = "showPopover" in HTMLElement.prototype;

  // The open tip, {button, note}, or null.
  let open = null;
  // What a press in the note may be on instead of the note's words: a link
  // or control there does what it does, and the note stays open for it.
  const CONTROLS = "a[href], button, input, select, textarea, summary, label, [tabindex], [contenteditable]";

  // Whether the press under way began outside the open tip, or on its note.
  let pressedOutside = false;
  let pressedNote = false;
  let saidTimer = 0;

  // Not role="status": a page's status lines are its controls' own.
  const said = document.createElement("div");
  said.className = "visually-hidden";
  said.setAttribute("aria-live", "polite");
  said.setAttribute("aria-atomic", "true");
  said.setAttribute("data-tip-said", "");
  document.body.append(said);

  /** The toggletip button that ``event`` is on, or null. */
  function buttonOf(event) {
    const target = event.target;
    return target instanceof Element ? target.closest("[data-tip-toggle]") : null;
  }

  /** Whether ``node`` is in the open tip: its button or its note. */
  function within(node) {
    return node instanceof Node && (open.button.contains(node) || open.note.contains(node));
  }

  /**
   * Puts the live region where assistive technology can hear it. Everything
   * outside an open modal dialog is inert, so a tip there needs the region
   * inside. Called as focus or a press reaches a button, before its note
   * opens, so the region is already in the page when it is written to.
   */
  function moveRegion(button) {
    const home = button.closest("dialog[open], [aria-modal='true']") || document.body;
    if (said.parentNode !== home) home.append(said);
  }

  /** Says ``text`` once, or (with "") says nothing more. */
  function say(text) {
    window.clearTimeout(saidTimer);
    said.textContent = text;
    if (text) {
      saidTimer = window.setTimeout(function () {
        said.textContent = "";
      }, SAID_MS);
    }
  }

  /**
   * Puts the note under its button, or above where only there it fits, its
   * start at the button's, and kept inside the viewport either way.
   */
  function place() {
    const anchor = open.button.getBoundingClientRect();
    const box = open.note.getBoundingClientRect();
    const right = getComputedStyle(open.note).direction === "rtl";
    const start = right ? anchor.right - box.width : anchor.left;
    const below = anchor.bottom + GAP;
    const above = anchor.top - GAP - box.height;
    const lowest = root.clientHeight - EDGE - box.height;
    const top = below > lowest && above >= EDGE ? above : below;
    // The root's own width leaves out a reserved scrollbar gutter
    // (scrollbar-gutter), which clientWidth may count.
    const farthest = Math.min(root.clientWidth, root.offsetWidth) - EDGE - box.width;
    open.note.style.left = Math.max(EDGE, Math.min(start, farthest)) + "px";
    open.note.style.top = Math.max(EDGE, Math.min(top, lowest)) + "px";
  }

  // Closes a note that is removed or hidden, or whose button is, or whose
  // button scrolls out of view (of the page or of a scrolling box), since
  // it would point at nothing. A note is always in view by its place.
  const sight = new IntersectionObserver(function (entries) {
    if (open && entries.some((entry) => !entry.isIntersecting && within(entry.target))) close();
  });

  /**
   * Closes the open note. ``keepFocus`` puts focus on its button; focus
   * that was in the note always goes there rather than be lost with it.
   */
  function close(keepFocus) {
    const { button, note } = open;
    const lost = note.contains(document.activeElement);
    document.removeEventListener("scroll", place, true);
    window.removeEventListener("resize", place);
    sight.disconnect();
    open = null;
    say("");
    button.setAttribute("aria-expanded", "false");
    if (POPOVER && note.matches(":popover-open")) note.hidePopover();
    note.hidden = true;
    if (keepFocus || lost) takeFocus(button);
  }

  /**
   * Puts focus on a tip's own button, without scrolling. Some browsers do
   * not focus a button that is clicked; Escape and Tab go on from here.
   */
  function takeFocus(button) {
    if (document.activeElement !== button) button.focus({ preventScroll: true });
  }

  /** Opens ``button``'s note, says it, and keeps it by its button. */
  function show(button, note) {
    open = { button, note };
    button.setAttribute("aria-expanded", "true");
    note.hidden = false;
    if (POPOVER) {
      note.popover = "manual";
      note.showPopover();
    }
    place();
    document.addEventListener("scroll", place, true);
    window.addEventListener("resize", place);
    sight.observe(button);
    sight.observe(note);
    say(note.textContent.trim());
  }

  document.addEventListener("click", function (event) {
    const button = buttonOf(event);
    if (!button) return;
    const note = document.getElementById(button.getAttribute("aria-controls"));
    if (!note) return;
    const again = open && open.button === button;
    if (open) close();
    moveRegion(button);
    // Pressed by a key or assistive technology, which may not have scrolled
    // to it: its note needs it in view. A pointer's press scrolls nothing.
    if (event.detail === 0) {
      button.scrollIntoView({ block: "nearest", inline: "nearest", behavior: "instant" });
    }
    if (!again) show(button, note);
    takeFocus(button);
  });

  /**
   * Whether a press at ``node`` is on the open note itself: inside it, and
   * not on a link or control there, which does what it does instead. Only
   * controls inside the note count: a focusable box around the tip does not.
   */
  function onNote(node) {
    if (!(node instanceof Element) || !open.note.contains(node)) return false;
    const control = node.closest(CONTROLS);
    // A note that is itself focusable (a tabindex) is still the note.
    return !control || control === open.note || !open.note.contains(control);
  }

  /** Forgets the press under way. */
  function forgetPress() {
    pressedOutside = false;
    pressedNote = false;
  }

  // A press outside closes the note as it ends, not as it starts, and so
  // does a press that begins and ends on the note itself, unless it selected
  // some of the note's words (Administrator, 2026-12-05, #2727): a floating
  // note may cover the next field, so a tap on it is how a person reaches
  // what lies under it. Pointer events, not click, because iPhone and iPad
  // Safari send no click to the document for a tap on plain text (#2706).
  // A finger that scrolls the page or long-presses to select (the browser
  // cancels that press) and a drag that selects the note's words leave it
  // open. Only the primary pointer counts, so a second finger cannot close
  // it, and of a mouse only its main button: a right click opens a context
  // menu, and a middle click opens a link in a new tab, and neither sends a
  // click (a touch or pen contact reports button 0 too). Focus stays where
  // the press puts it, and the press goes on to what it is on.
  function counts(event) {
    return event.isPrimary && event.button === 0;
  }
  document.addEventListener("pointerdown", function (event) {
    const button = buttonOf(event);
    if (button) moveRegion(button);
    if (!counts(event)) return;
    pressedOutside = Boolean(open) && !within(event.target);
    pressedNote = Boolean(open) && onNote(event.target);
  }, true);
  document.addEventListener("pointerup", function (event) {
    if (!counts(event)) return;
    if (open && pressedOutside) close();
    else if (open && pressedNote && onNote(event.target) && document.getSelection().isCollapsed) close();
    forgetPress();
  }, true);
  document.addEventListener("pointercancel", function (event) {
    if (event.isPrimary) forgetPress();
  }, true);

  // Focus moving on closes the note, so it never covers the control in use
  // (WCAG 2.2, 2.4.11). A press on the note's words may focus a box around
  // the tip, which is not moving on.
  document.addEventListener("focusin", function (event) {
    if (open && !within(event.target) && !event.target.contains(open.button)) close();
    const button = buttonOf(event);
    if (button) moveRegion(button);
  });

  // Escape closes the note and nothing else: not a dialog or a panel around
  // it (unless that listens in the capture phase too, which none may).
  document.addEventListener("keydown", function (event) {
    if (!open || event.key !== "Escape") return;
    event.preventDefault();
    event.stopPropagation();
    close(true);
  }, true);
})();
