/*
 * ParishKit pinned row actions (UI-R-033, #3277).
 *
 * pinned-actions.css alone keeps a table's actions column at the end of its
 * scrolling box (the table's parent). This script, which changes no layout,
 * adds two things:
 *
 * - The box has data-columns-under while other columns are under the column,
 *   and the sheet draws the column's edge then.
 * - A control that takes keyboard focus under the column is scrolled clear
 *   of it (UI-A-005). A browser counts such a control as in view, whatever
 *   scroll margin it has, so a sheet cannot do this.
 *
 * Load it with <script src defer>, beside pinned-actions.css. A table drawn
 * after the page loaded (a region swapped in place) works with no call, and
 * one that is removed leaves nothing behind.
 */
(function () {
  "use strict";
  const TABLES = "table:has(> tbody > tr > .table-actions)";
  // Room for the focus ring beside the column, in px.
  const RING = 4;

  /** The pinned cell of the table ``box`` holds, or null. */
  function pinnedCell(box) {
    const cell = box.querySelector(":scope > table > tbody > tr > .table-actions");
    return cell && getComputedStyle(cell).position === "sticky" ? cell : null;
  }

  /** Marks ``box`` while its pinned column has other columns under it. */
  function mark(box) {
    // scrollLeft counts down from 0 where text runs right to left. A part of
    // a pixel left over is rounding, not a column.
    const left = box.scrollWidth - box.clientWidth - Math.abs(box.scrollLeft);
    box.toggleAttribute("data-columns-under", left > 1 && pinnedCell(box) !== null);
  }

  // Runs when a table or its box is first seen or changes size. The box is
  // read in the next frame, not here: WebKit calls this before the page's
  // sheets are in, and a read then lays the page out again, which it reports
  // as an error ("undelivered notifications").
  const sizes = new ResizeObserver(function (entries) {
    requestAnimationFrame(function () {
      for (const { target } of entries) {
        const box = target.matches("table") ? target.parentElement : target;
        // A table taken out of its box changes size too.
        if (box) mark(box);
      }
    });
  });

  // The tables already watched; a removed one is dropped with its box.
  const watched = new WeakSet();

  /** Watches each table with row actions that is not watched yet. */
  function watch() {
    for (const table of document.querySelectorAll(TABLES)) {
      if (watched.has(table)) continue;
      watched.add(table);
      sizes.observe(table);
      sizes.observe(table.parentElement);
    }
  }

  /**
   * Scrolls the focused control clear of the pinned column, but never past
   * its own start. Only for focus the browser shows (a key's, or a text
   * field's): after a press nothing moves under the pointer (UI-R-011).
   */
  function clear(event) {
    const control = event.target;
    const box = control.closest(TABLES)?.parentElement;
    const cell = box && pinnedCell(box);
    if (!cell || control.closest(".table-actions") || !control.matches(":focus-visible")) return;
    const at = control.getBoundingClientRect();
    const column = cell.getBoundingClientRect();
    // The box's inside edges: counting its border as room would scroll a
    // focused row, which starts at the inside edge, by that border.
    const start = box.getBoundingClientRect().left + box.clientLeft;
    const back = getComputedStyle(box).direction === "rtl";
    const under = (back ? column.right - at.left : at.right - column.left) + RING;
    const room = back ? start + box.clientWidth - at.right : at.left - start;
    const by = Math.min(under, room);
    if (by > 0) box.scrollLeft += back ? -by : by;
  }

  document.addEventListener("focusin", clear);
  document.addEventListener("scroll", function (event) {
    const box = event.target;
    if (box instanceof Element && box.querySelector(`:scope > ${TABLES}`)) mark(box);
  }, { capture: true, passive: true });
  new MutationObserver(watch).observe(document.body, { childList: true, subtree: true });
  watch();
})();
