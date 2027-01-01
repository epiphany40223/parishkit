/*
 * ParishKit tab rows: the end fade's mark (.tabs; #3423, UI-R-011), and a
 * section navigation's current link in view (#2517).
 *
 * A .tabs row wider than its box scrolls sideways, and parishkit.css fades
 * its end while more tabs follow there. This script, which changes no
 * layout, marks each row with data-more while it can scroll further toward
 * its end, so the fade is drawn only then: never on a row that fits,
 * however little room it has to spare, nor on one scrolled to its end. The
 * fade takes no room, so nothing moves when the mark comes or goes.
 *
 * A row of links (a <nav>, each link a page) opens scrolled so that the
 * link of the page it is on shows, clear of the fade: the last section of a
 * long row would otherwise be out of sight on a phone. Only the row
 * scrolls, never the page, and only when the row is first seen or its size
 * changes, so one scrolled by hand stays where it was left. A row of ARIA
 * tabs is left alone: it opens on its first tab, or its page moves it.
 *
 * Load it with <script src defer> on a page that draws tabs. A row drawn
 * after the page loaded is watched with no call, and one that is removed
 * leaves nothing behind. No dependencies and no build step (UI-S-002).
 */
(function () {
  "use strict";
  const ROWS = ".tabs";

  /** Marks ``row`` while it can scroll further toward its end. */
  function mark(row) {
    // scrollLeft counts down from 0 where text runs right to left. A part
    // of a pixel left over is rounding, not a tab.
    const more = row.scrollWidth - row.clientWidth - Math.abs(row.scrollLeft) > 1;
    if (more !== row.hasAttribute("data-more")) row.toggleAttribute("data-more", more);
  }

  /** Scrolls a navigation ``row`` just enough to show its current link. */
  function reveal(row) {
    const link = row.querySelector('a[aria-current="page"]');
    if (!link) return;
    const box = row.getBoundingClientRect();
    const at = link.getBoundingClientRect();
    // The room the fade may cover, kept at both ends so the row's text
    // direction does not matter. The browser stops at the row's own ends.
    const style = getComputedStyle(row);
    const room = parseFloat(style.scrollPaddingInlineEnd) || 0;
    if (at.width > box.width - 2 * room) {
      // Too wide for that room at both ends (large text on a phone): its
      // start shows, at every call, rather than one end and then the other.
      row.scrollLeft += style.direction === "rtl" ? at.right - box.right : at.left - box.left;
    } else if (at.right > box.right - room) row.scrollLeft += at.right - box.right + room;
    else if (at.left < box.left + room) row.scrollLeft -= box.left + room - at.left;
  }

  // Runs when a row or one of its tabs is first seen or changes size (the
  // window, a font, a tab's count). The row is read in the next frame, as
  // pinned-actions.js reads its box: WebKit calls this before the page's
  // sheets are in.
  const sizes = new ResizeObserver(function (entries) {
    requestAnimationFrame(function () {
      for (const { target } of entries) {
        const row = target.closest(ROWS);
        if (!row) continue;
        reveal(row);
        mark(row);
      }
    });
  });

  // The rows already watched; a removed one is dropped with its tabs.
  const watched = new WeakSet();

  /** Watches each row, and each of its tabs, not watched yet. */
  function watch() {
    for (const row of document.querySelectorAll(ROWS)) {
      if (watched.has(row)) continue;
      watched.add(row);
      sizes.observe(row);
      for (const tab of row.children) sizes.observe(tab);
    }
  }

  document.addEventListener("scroll", function (event) {
    const row = event.target;
    if (row instanceof Element && row.matches(ROWS)) mark(row);
  }, { capture: true, passive: true });
  new MutationObserver(watch).observe(document.body, { childList: true, subtree: true });
  watch();
})();
