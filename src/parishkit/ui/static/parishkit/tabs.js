/*
 * ParishKit tab rows: the end fade's mark (.tabs; #3423, UI-R-011).
 *
 * A .tabs row wider than its box scrolls sideways, and parishkit.css fades
 * its end while more tabs follow there. This script, which changes no
 * layout, marks each row with data-more while it can scroll further toward
 * its end, so the fade is drawn only then: never on a row that fits,
 * however little room it has to spare, nor on one scrolled to its end. The
 * fade takes no room, so nothing moves when the mark comes or goes.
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

  // Runs when a row or one of its tabs is first seen or changes size (the
  // window, a font, a tab's count). The row is read in the next frame, as
  // pinned-actions.js reads its box: WebKit calls this before the page's
  // sheets are in.
  const sizes = new ResizeObserver(function (entries) {
    requestAnimationFrame(function () {
      for (const { target } of entries) {
        const row = target.closest(ROWS);
        if (row) mark(row);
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
