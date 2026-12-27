"use strict";

// One floating tip for every unavailable control and every cut-short name
// in the Admin (#2656; UX conventions, "Row actions and confirmation"). The
// sidebar's unavailable entries show their reason in view instead
// (admin-shell.html, #2662). This file is deferred and runs once the whole
// page is parsed. The menu's remembered scroll position is
// admin-menu-state-v1.js, which must run earlier. This file is kept out of
// ui-v1.js, which every page loads, and the Admin portal requires
// JavaScript (#565, UI-R-001), so there is no no-script fallback here.
//
// Three kinds of element share the tip:
//
// - [data-menu-tip]: an unavailable in-page control (a link without href,
//   components/disabled-control.html; an unavailable tab,
//   components/tabs.html, #1712; Clear filters while it has nothing to do,
//   components/filter-actions.html, #1651). Its reason is its own
//   role="tooltip" element, named by its aria-describedby, so screen
//   readers announce it with the control (UI-R-013). Its tip opens BESIDE
//   it, just past it, so it never covers the controls below it; with no
//   room there it opens above, or below if above does not fit either. An
//   unavailable tab's tip opens BELOW the tab instead, or above with no
//   room: beside it, the tip would lie past the next tab, a .25rem gap
//   away, so the pointer moving to the tip would cross that tab and hide
//   it. A control that names no tip (Clear filters while available) shows
//   none.
// - [data-unavailable-tip]: an unavailable (aria-disabled) icon button in a
//   table row (#2613: review worklist decision toggles, Report emails' row
//   actions). Its accessible name or description already carries the
//   reason, so the tip, holding the attribute's words, is aria-hidden and
//   never heard twice. It opens BELOW the icon, or above with no room.
// - [data-clip-tip]: a name or value cut short, in a table on the page or
//   in a review dialog (#1136, #2124, #3786; UI-R-030). Its whole text is
//   already the element's text, so the tip repeats it on screen only,
//   aria-hidden, BELOW the name, or above with no room. A name that fits
//   shows no tip. A clipped name that is not a link joins the tab
//   order (mark(), below); one inside a link is reached through the link.
//   Campaign setup's status line (data-clip-tip="status", #4054) is one too:
//   ui-v1.js moves focus to it as the page opens, before this script runs,
//   so its tip then opens here. Focus shows it in tapped mode (below), so
//   the next tap or click anywhere hides it and still does its own work,
//   although the tip lies over the step's heading. The line rests at
//   tabindex -1, not none, so that it can always take that focus.
//
// The two aria-hidden kinds share one tip element, made on first use and
// kept in the open dialog while its control is in one, since a modal dialog
// covers the rest of the page; a menu tip is its control's own element.
// Every listener is on the document, so a control a page draws after load
// (a row redrawn in place by a decision, Report emails' periodic re-read,
// an in-place filter, sort or page change) behaves as one present at load,
// with no rebinding (UI-R-010).
//
// Pointer: the tip shows after the pointer rests on the control for
// SHOW_DELAY, so passing over it pops nothing. It stays while the pointer
// is over the control or its tip (HIDE_GRACE covers the gap between them,
// so the pointer can move onto the tip, WCAG 1.4.13) or while the control
// has focus. The pointer reaching another link or control hides an
// unavailable control's tip at once, even while the control keeps focus; a
// cut-short name's tip hides HIDE_GRACE after the pointer leaves it.
// Keyboard: focus shows it at once. Escape hides it without moving focus or
// the pointer (WCAG 1.4.13). In a modal dialog, or with the Help panel open,
// that Escape is the tip's alone, and the next one closes the dialog or the
// panel (#3202, #3786).
// Touch: a tap shows it at once, in tapped mode: a tapped tip ignores the
// pointer, so the next tap anywhere, even on a control under the tip, both
// hides it and acts on whatever was tapped. Only a tap or Escape hides a
// tapped tip: the mouse events browsers emulate around a tap must not.
// Activating an unavailable control (a click, which WebKit does not follow
// with focus, or Enter or Space) does nothing but show its tip. A tip is
// position: fixed, so it moves nothing on the page (UI-R-011), and it
// follows its control as the page, a scroll area or the window changes.
(() => {
  const SHOW_DELAY = 350;
  const HIDE_GRACE = 150;
  const GAP = 6;
  const CLIPS = "[data-clip-tip]";
  const SELECTOR = `[data-menu-tip], [data-unavailable-tip], ${CLIPS}`;
  const CONTROLS = "a, button, summary, input, select, textarea";
  let shared = null;
  let shown = null;
  let shownTip = null;
  let tapped = false;
  let showTimer = null;
  let hideTimer = null;
  // The control whose tip showTimer will show, so the pointer moving onto
  // a child of that control (an icon's glyph) does not restart the delay.
  let pending = null;
  // How the reader last pointed: "mouse", "pen", "touch", or "keyboard"
  // after any key press, so Enter on an unavailable control after an
  // earlier tap shows its tip in focus mode, not tapped mode.
  let lastPointer = "mouse";
  // Whether the pointer last used was a finger. A tap leaves :hover on
  // what it touched, which must not keep a tip shown when focus leaves.
  let touched = false;

  const isMenu = (control) => control.hasAttribute("data-menu-tip");
  const isClip = (control) => !isMenu(control) && !control.hasAttribute("data-unavailable-tip");
  const isStatus = (control) => control.getAttribute("data-clip-tip") === "status";
  const clipped = (name) =>
    name.scrollWidth > name.clientWidth + 1 || name.scrollHeight > name.clientHeight + 1;
  const menuTipOf = (control) => {
    const id = control.getAttribute("aria-describedby");
    return id ? document.getElementById(id) : null;
  };
  // Whether ``control`` has a tip to show now: a menu control while it
  // names its tip, an unavailable icon while it is unavailable, a clipped
  // name while it is cut short.
  const wanted = (control) => {
    if (isMenu(control)) return Boolean(menuTipOf(control));
    if (isClip(control)) return clipped(control);
    return control.getAttribute("aria-disabled") === "true";
  };
  // The control a pointer or focus target belongs to. A clipped name inside
  // a link (a review worklist's shared name link, #1709, wraps its cell) is
  // reached through that link: focus on the link shows the name's tip.
  const controlOf = (target) => {
    if (!target || !target.closest) return null;
    const control = target.closest(SELECTOR);
    if (control) return control;
    return target.matches("a") ? target.querySelector(CLIPS) : null;
  };
  // The element that holds focus for a control: a clipped name's link, or
  // the control itself.
  const holderOf = (control) => (isClip(control) && control.closest("a")) || control;
  const onTip = (target) => Boolean(shownTip && target && shownTip.contains(target));
  const hovered = () => !touched && (shown.matches(":hover") || shownTip.matches(":hover"));
  const clearTimers = () => {
    clearTimeout(showTimer);
    clearTimeout(hideTimer);
    pending = null;
  };

  const hide = () => {
    clearTimers();
    if (shownTip) shownTip.classList.remove("is-shown", "is-tapped");
    shown = null;
    shownTip = null;
    tapped = false;
  };
  // ui-v1.js hides Clear filters' tip itself when the button becomes
  // available (gateClear). Forget a tip hidden that way, so hovering,
  // focusing or choosing a control (Clear filters too, once it is
  // unavailable again) shows its tip as usual.
  const forgetHidden = () => {
    if (shownTip && !shownTip.classList.contains("is-shown")) hide();
  };
  // Hide after HIDE_GRACE unless the control keeps focus or the pointer
  // reaches the control or its tip first.
  const hideSoon = () => {
    clearTimeout(hideTimer);
    if (shown && document.activeElement !== holderOf(shown)) hideTimer = setTimeout(hide, HIDE_GRACE);
  };
  // Whether ``control``'s tip opens beside it: an in-page control's does;
  // a tab's, an icon's and a cut-short name's open below.
  const beside = (control) => isMenu(control) && !control.matches("[role=tab]");
  // Place the shown tip: beside or below its control (beside()), each with
  // the fallbacks above, kept inside the viewport. Rerun on scroll and
  // resize, since a fixed tip stays put.
  const place = () => {
    const box = shown.getBoundingClientRect();
    // Not under a scrollbar or its reserved gutter, which innerWidth, and
    // clientWidth for a gutter alone, count (as toggletip.js measures it).
    // The stylesheet's widest tip counts them too (100vw), so in a narrow
    // window the tip is also made to fit what is left.
    const root = document.documentElement;
    const room = Math.min(root.clientWidth, root.offsetWidth);
    shownTip.style.maxWidth = "";
    if (shownTip.offsetWidth > room - 2 * GAP) shownTip.style.maxWidth = `${room - 2 * GAP}px`;
    const width = shownTip.offsetWidth;
    const height = shownTip.offsetHeight;
    const above = box.top - height - GAP;
    const below = box.bottom + GAP;
    let farthest = room - GAP - width;
    // With the Help panel open, a page control's tip beside it keeps clear
    // of the panel too, which would draw over it (z-index) and leave a reason
    // nobody can read, and an Escape spent on it (takesEscape). The panel's
    // own controls, and any control under or right of its edge, are as before.
    const panel = document.querySelector(".help-panel:not([hidden])");
    if (panel && !panel.contains(shown)) {
      const edge = panel.getBoundingClientRect().left;
      if (edge > box.left) farthest = Math.min(farthest, edge - GAP - width);
    }
    let left = Math.max(GAP, Math.min(box.left, farthest));
    let top;
    if (!beside(shown)) {
      top = below + height > window.innerHeight - GAP ? above : below;
    } else if (box.right + GAP <= farthest) {
      left = box.right + GAP;
      top = box.top + (box.height - height) / 2;
    } else {
      top = above < GAP ? below : above;
    }
    shownTip.style.left = `${Math.round(left)}px`;
    shownTip.style.top = `${Math.round(Math.max(GAP, top))}px`;
  };
  // The tip element for ``control``: its own (a menu control's), or the
  // shared aria-hidden one, filled with the control's words.
  const tipFor = (control) => {
    if (isMenu(control)) return menuTipOf(control);
    if (!shared) {
      shared = document.createElement("span");
      shared.className = "admin-tip";
      shared.setAttribute("aria-hidden", "true");
    }
    const home = control.closest("dialog:modal") || document.body;
    if (shared.parentNode !== home) home.append(shared);
    shared.textContent = isClip(control)
      ? control.textContent.trim() : control.getAttribute("data-unavailable-tip");
    return shared;
  };
  const show = (control, byTap) => {
    clearTimers();
    if (shown && shown !== control) hide();
    if (!control.isConnected || !wanted(control)) return;
    shownTip = tipFor(control);
    shown = control;
    tapped = Boolean(byTap);
    shownTip.classList.add("is-shown");
    shownTip.classList.toggle("is-tapped", tapped);
    place();
  };
  // Keep a shown tip by its control as anything scrolls or resizes; a
  // control redrawn away, or no longer wanting its tip, hides it. So does a
  // status line scrolled out of view: its tip opened by itself, and must not
  // stay over the page.
  const follow = () => {
    if (!shown) return;
    const box = shown.getBoundingClientRect();
    const gone = isStatus(shown) && (box.bottom < 0 || box.top > window.innerHeight);
    if (shown.isConnected && wanted(shown) && !gone) place();
    else hide();
  };

  // Clipped names that are not links join the tab order; a name that fits
  // again leaves it, except the focused one, which focusout releases. A
  // clamped review value (data-clip-tip="hover") never does: its Show all
  // is the keyboard's way to it, so it adds no tab stop (#2124). Each is
  // measured again whenever its own width or height changes (#3786): a tab
  // chosen, a column squeezed, the window resized.
  const release = (name) => {
    if (isStatus(name)) name.setAttribute("tabindex", "-1");
    else name.removeAttribute("tabindex");
  };
  const measure = (name) => {
    if (clipped(name)) name.setAttribute("tabindex", "0");
    else if (name !== document.activeElement) release(name);
  };
  const sizes = new ResizeObserver((entries) => entries.forEach(({target}) => measure(target)));
  // It starts over each time, so that no value redrawn away is kept.
  const mark = () => {
    sizes.disconnect();
    document.querySelectorAll(`${CLIPS}:not(a):not([data-clip-tip=hover])`).forEach((name) => {
      if (name.closest("a")) return;
      measure(name);
      sizes.observe(name);
    });
  };
  mark();
  // An in-place swap hides the tip of a control it replaced or holds; a tip
  // shown elsewhere on the page (an unavailable tab beside a panel that
  // just loaded) stays, placed again, since the swap may have moved its
  // control. A review dialog filled with an answer (ui-v1.js, openReview) is
  // taken the same way.
  ["parishkit:swap", "parishkit:review-shown"].forEach((name) => document.addEventListener(name, (event) => {
    if (shown && (!shown.isConnected || event.target.contains(shown))) hide();
    else follow();
    mark();
  }));

  document.addEventListener("mouseover", (event) => {
    forgetHidden();
    if (onTip(event.target)) { clearTimeout(hideTimer); return; }
    if (tapped) return;
    const control = controlOf(event.target);
    if (!control) {
      // The pointer reaching another link or control hides an unavailable
      // control's tip at once, even while that control keeps focus.
      if (shown && !isClip(shown) && event.target.closest && event.target.closest(CONTROLS)) hide();
      return;
    }
    if (control === shown) { clearTimeout(hideTimer); return; }
    if (control === pending) return;
    hide();
    pending = control;
    showTimer = setTimeout(() => show(control, false), SHOW_DELAY);
  });
  document.addEventListener("mouseout", (event) => {
    const from = onTip(event.target) ? shown : controlOf(event.target);
    const to = event.relatedTarget;
    if (!from || from.contains(to) || (from === shown && onTip(to))) return;
    clearTimeout(showTimer);
    pending = null;
    if (from === shown && !tapped) hideSoon();
  });
  // A tap focuses the control it shows; the tip that tap opened is already
  // shown and keeps its tapped mode, so it never swallows the next tap.
  document.addEventListener("focusin", (event) => {
    forgetHidden();
    const control = controlOf(event.target);
    // New words do not resize a status line, so it is measured here.
    if (control && isStatus(control)) measure(control);
    if (control && control !== shown) show(control, isStatus(control));
  });
  // Focus leaving hides the tip unless the pointer still rests on the
  // control or its tip (a tapped tip ignores the pointer, so it hides).
  document.addEventListener("focusout", (event) => {
    const control = controlOf(event.target);
    if (!control) return;
    if (control === shown && (tapped || !hovered())) hide();
    if (isClip(control) && holderOf(control) === control && !control.matches("a") && !clipped(control)) {
      release(control);
    }
  });
  // pointerdown, not click: touch browsers send no click for a tap on
  // content that is not interactive, and that tap must still dismiss.
  document.addEventListener("pointerdown", (event) => {
    forgetHidden();
    lastPointer = event.pointerType;
    touched = event.pointerType === "touch";
    if (onTip(event.target)) return;
    const control = controlOf(event.target);
    if (event.pointerType === "touch" && control && wanted(control)) show(control, true);
    else if (shown && control !== shown) hide();
  });
  // Activating an unavailable control only shows its reason; a tip a tap
  // already opened keeps its tapped mode. A control that is only sometimes
  // unavailable (Clear filters: ui-v1.js marks it aria-disabled only while
  // it has nothing to do) acts normally while it is available, and a
  // clipped name's link opens as usual.
  document.addEventListener("click", (event) => {
    forgetHidden();
    const control = controlOf(event.target);
    if (!control || isClip(control) || control.getAttribute("aria-disabled") !== "true") return;
    event.preventDefault();
    if (control !== shown) show(control, lastPointer === "touch");
  });
  // Whether hiding the tip is all that an Escape pressed on ``target`` does:
  // while a tip shows in a modal dialog, which a refused key does not close
  // (#3786), or with the Help panel open, whose script (help.js, heard last)
  // leaves alone an Escape another handler used. With neither, or with the
  // tip behind the dialog, the key does the rest of its work too.
  const takesEscape = (target) => {
    if (!shownTip?.getClientRects().length) return false;
    const dialog = target.closest?.("dialog:modal") || shownTip.closest("dialog:modal");
    return dialog ? dialog.contains(shownTip) : Boolean(document.querySelector(".help-panel:not([hidden])"));
  };
  // A key press means the keyboard is in use (see lastPointer). This runs
  // before the click that Enter or Space sends.
  document.addEventListener("keydown", (event) => {
    lastPointer = "keyboard";
    if (event.key !== "Escape") return;
    if (takesEscape(event.target)) event.preventDefault();
    hide();
  });
  // Moving a mouse or pen ends touched; a finger's drag sets it.
  document.addEventListener("pointermove", (event) => {
    touched = event.pointerType === "touch";
  }, {passive: true});
  window.addEventListener("scroll", follow, {capture: true, passive: true});
  window.addEventListener("resize", () => { follow(); mark(); });
  // The status line focused before this script ran (see the top).
  const arrived = controlOf(document.activeElement);
  if (arrived && isStatus(arrived)) show(arrived, true);
})();
