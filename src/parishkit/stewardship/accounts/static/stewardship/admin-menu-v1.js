"use strict";

// The tips of unavailable in-page controls (components/disabled-control.html,
// navigation rule 10). The sidebar's unavailable entries show their reason in
// view instead (admin-shell.html, #2662). A tip of the same look shows a
// table name cut short (clipped names, at the end), so this file is deferred
// and runs once the whole page is parsed. The menu's remembered scroll
// position is admin-menu-state-v1.js, which must run earlier. This file is
// kept out of ui-v1.js, which every page loads, and the Admin portal requires
// JavaScript (#565), so there is no no-script fallback here.
(() => {
  // Unavailable in-page controls. Each is a link without href, in the tab
  // order, whose reason sits in a role="tooltip" element named by its
  // aria-describedby, so screen readers announce it with the entry.
  //
  // The tip opens BESIDE the entry, just past it, so it never covers the
  // controls below it; with no room there (narrow screens) it opens above
  // the entry instead, or below if above does not fit. It is fixed-
  // positioned from the entry's box, so a scroll area round the control
  // cannot clip it.
  //
  // Pointer: the tip shows after the pointer rests on the entry for SHOW_DELAY,
  // so passing over an entry pops nothing. It stays while the pointer is over
  // the entry or its tip (both sit in one wrapper; HIDE_GRACE covers the gap
  // between them) or while the entry has focus, and hides at once when the
  // pointer reaches another link or control.
  // Keyboard: focus shows it at once. Escape hides it without moving focus or
  // the pointer (WCAG 1.4.13).
  // Touch: a tap shows it at once. A tapped tip ignores pointer events, so
  // the next tap anywhere, even on another entry under the tip, both hides
  // it and acts on whatever was tapped. Only a tap or Escape hides it: the
  // mouse events browsers emulate around a tap must not.
  const SHOW_DELAY = 350;
  const HIDE_GRACE = 150;
  const GAP = 6;
  const entries = Array.from(document.querySelectorAll("[data-menu-tip]"));
  const tipOf = (entry) => document.getElementById(entry.getAttribute("aria-describedby"));
  // The areas the pointer may rest on while the tip stays: the wrapper that
  // holds the entry and its tip (the menu's list item, or an in-page
  // control's span), or, for an unavailable tab (components/tabs.html,
  // #1712), the tab and its tip, since the tab row may hold only tabs and
  // its tip sits after the row (WCAG 1.4.13: the pointer can move onto it).
  const areasOf = (entry) => (entry.matches("[role=tab]")
    ? [entry, tipOf(entry)].filter(Boolean) : [entry.parentElement]);
  const inside = (entry, node) => areasOf(entry).some((area) => area.contains(node));
  const hovered = (entry) => areasOf(entry).some((area) => area.matches(":hover"));
  let shown = null;
  let showTimer = null;
  let hideTimer = null;
  let lastPointer = "mouse";
  let tapped = false;
  const clearTimers = () => {
    clearTimeout(showTimer);
    clearTimeout(hideTimer);
  };

  const place = (entry, tip) => {
    const box = entry.getBoundingClientRect();
    const right = box.right;
    const width = tip.offsetWidth;
    const height = tip.offsetHeight;
    let left = right + GAP;
    let top = box.top + (box.height - height) / 2;
    if (left + width > window.innerWidth - GAP) {
      left = Math.max(GAP, Math.min(box.left, window.innerWidth - GAP - width));
      top = box.top - height - GAP;
      if (top < GAP) top = box.bottom + GAP;
    }
    tip.style.left = `${Math.round(left)}px`;
    tip.style.top = `${Math.round(Math.max(GAP, top))}px`;
  };
  const hide = () => {
    clearTimers();
    if (shown) {
      const tip = tipOf(shown);
      if (tip) tip.classList.remove("is-shown", "is-tapped");
    }
    shown = null;
    tapped = false;
  };
  const show = (entry, byTap) => {
    clearTimers();
    if (shown && shown !== entry) hide();
    const tip = tipOf(entry);
    if (!tip) return;
    tip.classList.add("is-shown");
    tip.classList.toggle("is-tapped", Boolean(byTap));
    place(entry, tip);
    shown = entry;
    tapped = Boolean(byTap);
  };

  entries.forEach((entry) => {
    areasOf(entry).forEach((area) => area.addEventListener("mouseenter", () => {
      if (tapped || lastPointer === "touch") return;
      if (shown === entry) { clearTimers(); return; }
      if (shown) hide();
      clearTimers();
      showTimer = setTimeout(() => show(entry, false), SHOW_DELAY);
    }));
    areasOf(entry).forEach((area) => area.addEventListener("mouseleave", () => {
      clearTimeout(showTimer);
      if (tapped) return;
      if (shown === entry && document.activeElement !== entry) {
        hideTimer = setTimeout(hide, HIDE_GRACE);
      }
    }));
    entry.addEventListener("focus", () => show(entry, false));
    entry.addEventListener("blur", () => {
      if (shown === entry && (tapped || !hovered(entry))) hide();
    });
    entry.addEventListener("pointerdown", (event) => { lastPointer = event.pointerType; });
    // Activating an unavailable entry does nothing but show its reason. A
    // control that is only sometimes unavailable (Clear filters, #1651:
    // ui-v1.js marks it aria-disabled and names its tip only while it has
    // nothing to do) acts normally while it is available.
    entry.addEventListener("click", (event) => {
      if (entry.getAttribute("aria-disabled") !== "true") return;
      event.preventDefault();
      show(entry, lastPointer === "touch");
    });
  });
  if (entries.length) {
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape") hide();
    });
    // pointerdown, not click: touch browsers send no click for a tap on
    // content that is not interactive, and that tap must still dismiss.
    document.addEventListener("pointerdown", (event) => {
      lastPointer = event.pointerType;
      if (shown && !inside(shown, event.target)) hide();
    });
    // Reaching another link or control hides the tip at once.
    document.addEventListener("mouseover", (event) => {
      if (
        shown && !tapped && !inside(shown, event.target) &&
        event.target.closest && event.target.closest("a, button, summary, input, select, textarea")
      ) {
        hide();
      }
    });
    // Keep a shown tip beside its entry while the page or sidebar scrolls.
    const follow = () => { if (shown) place(shown, tipOf(shown)); };
    window.addEventListener("scroll", follow, {capture: true, passive: true});
    window.addEventListener("resize", follow);
  }
})();

// Clipped names (#1136): a name in a table cell that its column cuts short
// ([data-clip-tip], such as the Ministry follow-up queue's Member and a
// Ministry name too long for two lines, and a review work table's clamped
// value, #2124) shows whole in a tip styled like
// the menu's. The whole name is already the element's text, so screen
// readers hear it; the tip only repeats it on screen and is aria-hidden.
// A name that fits shows no tip. One document-level listener serves every
// row, including rows an in-place filter, sort or page change brings in.
//
// Pointer: the tip shows after the pointer rests on the name for
// SHOW_DELAY. It stays while the pointer is over the name or the tip, so
// the pointer can move onto it (WCAG 1.4.13); HIDE_GRACE covers the gap
// between them, and leaving both hides it.
// Keyboard: focus shows it at once. A clipped name that is not a link is
// made focusable so the keyboard reaches it (mark(), rerun after an
// in-place swap and on resize, since what is clipped depends on the
// width); the focused name keeps its place in the tab order until focus
// leaves it, so a resize never drops focus.
// Touch: a tap shows it (a tap on a link also opens the link, whose page
// shows the name whole). A tapped tip ignores the pointer, so the next tap
// anywhere both hides it and acts on whatever was tapped.
// Escape, or a tap or click elsewhere, hides it. The tip is fixed under the
// name, or above it with no room below, and follows it as the page, the
// table or the window changes; it moves nothing on the page.
//
// Unavailable icon buttons (#2613; UX conventions, "Row actions and
// confirmation"): an icon button that is unavailable (aria-disabled) and
// marked [data-unavailable-tip] shows those words in the same tip, in the
// same ways (hover, keyboard focus, tap), and a click or Enter or Space on
// it shows the tip too, since it does nothing else. Its accessible name or
// description already carries the reason, so screen readers hear it; the
// tip repeats it on screen for sighted keyboard and touch users, who never
// see a native title tooltip (UI-R-005, UI-R-013). The icon is a button,
// always in the tab order, so it needs no tabindex. Rows redrawn in place
// (a review worklist's decision, Report emails' periodic re-read) are
// served by the same document-level listeners.
//
// Why not data-menu-tip (above), which already does all of this for
// unavailable menu entries and in-page controls: it binds listeners to each
// element once, at page load, so it cannot serve icons in rows redrawn in
// place. Only this delegated tip can. Merging the two into one delegated
// mechanism is #2656.
(() => {
  const SHOW_DELAY = 350;
  const HIDE_GRACE = 150;
  const GAP = 6;
  const CLIPS = "[data-clip-tip]";
  const SELECTOR = `${CLIPS}, [data-unavailable-tip]`;
  let tip = null;
  let shown = null;
  let showTimer = null;
  let hideTimer = null;
  let lastPointer = "mouse";
  const clipped = (name) =>
    name.scrollWidth > name.clientWidth + 1 || name.scrollHeight > name.clientHeight + 1;
  // An unavailable icon's tip, rather than a clipped name's.
  const reasoned = (name) => name.hasAttribute("data-unavailable-tip");
  // Whether ``name`` has a tip to show now: an unavailable icon while it is
  // unavailable, a clipped name while it is cut short.
  const wanted = (name) => (reasoned(name)
    ? name.getAttribute("aria-disabled") === "true" : clipped(name));
  const wordsOf = (name) => (reasoned(name)
    ? name.getAttribute("data-unavailable-tip") : name.textContent.trim());
  // A clipped name inside a link (a review worklist's shared name link,
  // #1709, wraps its cell) is reached through that link: focus on the link
  // shows the name's tip, and the name never joins the tab order itself.
  const nameOf = (target) => {
    if (!target || !target.closest) return null;
    const name = target.closest(SELECTOR);
    if (name) return name;
    return target.matches("a") ? target.querySelector(CLIPS) : null;
  };
  // The element that holds focus for a name: its link, or the name.
  const holderOf = (name) => name.closest("a") || name;
  const onTip = (target) => Boolean(tip && target && tip.contains(target));
  const clearTimers = () => {
    clearTimeout(showTimer);
    clearTimeout(hideTimer);
  };
  const hide = () => {
    clearTimers();
    if (tip) tip.classList.remove("is-shown", "is-tapped");
    shown = null;
  };
  // Hide after HIDE_GRACE unless the name keeps focus or the pointer
  // reaches the name or the tip first.
  const hideSoon = () => {
    clearTimeout(hideTimer);
    if (shown && document.activeElement !== holderOf(shown)) hideTimer = setTimeout(hide, HIDE_GRACE);
  };
  // Put the shown tip under its name, or above it with no room below, kept
  // inside the viewport; rerun on scroll and resize, since a fixed tip
  // stays put.
  const place = () => {
    const box = shown.getBoundingClientRect();
    const width = tip.offsetWidth;
    const height = tip.offsetHeight;
    let top = box.bottom + GAP;
    if (top + height > window.innerHeight - GAP) top = box.top - height - GAP;
    tip.style.left = `${Math.round(Math.max(GAP, Math.min(box.left, window.innerWidth - GAP - width)))}px`;
    tip.style.top = `${Math.round(Math.max(GAP, top))}px`;
  };
  const show = (name, byTap) => {
    clearTimers();
    if (!name.isConnected || !wanted(name)) return;
    if (!tip) {
      tip = document.createElement("span");
      tip.className = "admin-tip";
      tip.setAttribute("aria-hidden", "true");
      document.body.append(tip);
      // Over the tip the pointer keeps it shown; leaving it hides it,
      // unless the pointer went back to its name.
      tip.addEventListener("mouseenter", () => clearTimeout(hideTimer));
      tip.addEventListener("mouseleave", (event) => {
        if (shown && !shown.contains(event.relatedTarget)) hideSoon();
      });
    }
    tip.textContent = wordsOf(name);
    tip.classList.add("is-shown");
    tip.classList.toggle("is-tapped", Boolean(byTap));
    shown = name;
    place();
  };
  // Clipped names that are not links join the tab order; a name that fits
  // again leaves it, except the focused one, which focusout releases. A
  // clamped review value (data-clip-tip="hover") never does: its Show all
  // is the keyboard's way to it, so it adds no tab stop (#2124).
  const mark = (root) => {
    root.querySelectorAll(`${CLIPS}:not(a):not([data-clip-tip=hover])`).forEach((name) => {
      if (name.closest("a")) return;
      if (clipped(name)) name.setAttribute("tabindex", "0");
      else if (name !== document.activeElement) name.removeAttribute("tabindex");
    });
  };
  mark(document);
  document.addEventListener("parishkit:swap", (event) => { hide(); mark(event.target); });
  window.addEventListener("resize", () => {
    if (shown && wanted(shown)) place();
    else hide();
    mark(document);
  });
  document.addEventListener("mouseover", (event) => {
    if (onTip(event.target)) return;
    const name = nameOf(event.target);
    // As with an unavailable menu entry, the pointer reaching another link
    // or control hides an unavailable icon's tip at once, even while the
    // icon keeps focus.
    if (!name && shown && reasoned(shown) && !tip.classList.contains("is-tapped")
      && event.target.closest && event.target.closest("a, button, summary, input, select, textarea")) {
      hide();
    }
    if (!name) return;
    if (name === shown) { clearTimeout(hideTimer); return; }
    hide();
    showTimer = setTimeout(() => show(name, false), SHOW_DELAY);
  });
  document.addEventListener("mouseout", (event) => {
    const name = nameOf(event.target);
    if (!name || name.contains(event.relatedTarget) || onTip(event.relatedTarget)) return;
    clearTimeout(showTimer);
    if (name === shown && !tip.classList.contains("is-tapped")) hideSoon();
  });
  // A tap focuses the name it shows; the tip that tap opened is already
  // shown and keeps its tapped mode, so it never swallows the next tap.
  document.addEventListener("focusin", (event) => {
    const name = nameOf(event.target);
    if (name && name !== shown) show(name, false);
  });
  document.addEventListener("focusout", (event) => {
    const name = nameOf(event.target);
    if (!name) return;
    if (name === shown) hide();
    if (!reasoned(name) && holderOf(name) === name && !name.matches("a") && !clipped(name)) {
      name.removeAttribute("tabindex");
    }
  });
  document.addEventListener("pointerdown", (event) => {
    lastPointer = event.pointerType;
    if (onTip(event.target)) return;
    const name = nameOf(event.target);
    if (event.pointerType === "touch" && name) show(name, true);
    else if (shown && name !== shown) hide();
  });
  // Activating an unavailable icon (a click, which WebKit does not follow
  // with focus, or Enter or Space) only shows its reason; a tip a tap
  // already opened keeps its tapped mode.
  document.addEventListener("click", (event) => {
    const name = nameOf(event.target);
    if (!name || !reasoned(name) || !wanted(name)) return;
    event.preventDefault();
    if (name !== shown) show(name, lastPointer === "touch");
  });
  // A key press means the keyboard is in use, so Enter or Space on an
  // unavailable icon after an earlier tap opens its tip in focus mode, not
  // tapped mode (which would ignore the pointer). This runs before the
  // click that Enter or Space sends.
  document.addEventListener("keydown", (event) => {
    lastPointer = "keyboard";
    if (event.key === "Escape") hide();
  });
  window.addEventListener("scroll", () => { if (shown) place(); }, {capture: true, passive: true});
})();

// An Escape pressed in a dialog belongs to the dialog (#2662). Below 60rem a
// dialog can open from the drawer (Sign out's setup dialog), and the shared
// shell.js closes the drawer on an Escape that reaches the document, using
// it up (preventDefault), which would leave the dialog open. Stopping the
// Escape at the body, before the document, only while the drawer is open,
// lets the browser close the dialog as usual, while the dialog's own
// listeners still see it; the drawer stays open behind. One listener on the
// body covers a dialog a script adds later too.
(() => {
  const drawerOpen = () => document.querySelector("[data-shell][data-nav-open]");
  document.body.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && event.target.closest?.("dialog") && drawerOpen()) {
      event.stopPropagation();
    }
  });
})();
