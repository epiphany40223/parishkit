/*
 * ParishKit drag to reorder (#2995, UI-R-019).
 *
 * Moves a row of a list by its drag handle. Load it with
 * <script src defer>, beside reorder.css. The markup is the interface
 * (docs/specs/ui-conventions/spec.md, Family components): a list with
 * data-reorder, its rows with data-reorder-item, and in each row that may
 * move a handle with data-reorder-handle. A row that must stay first has
 * data-reorder-first, one that must stay last data-reorder-last, and neither
 * has a handle: no drop and no move() goes past one. A list may have several.
 *
 * Dragging is an extra for a mouse or a pen. Each row must also have a
 * control that moves it by keyboard, touch or a single press (a Position
 * menu), so the handle is aria-hidden and never takes focus. That control
 * calls ParishKitReorder.move(row, before), the same move a drop makes; a
 * drop then sends "parishkit:reorder" from the row it moved, for the page to
 * renumber and say so. Nothing is saved here.
 *
 * Its listeners are on the document, so a row or list drawn later works with
 * no call. Nothing slides or fades, so reduced motion needs no second path
 * (UI-A-007).
 */
(function () {
  "use strict";
  if (window.ParishKitReorder) return; // A second copy would move rows twice.

  const root = document.documentElement;
  // How far, in px, a press moves before it is a drag.
  const THRESHOLD = 4;
  // How near the edge of the view, in px, a drag scrolls it, and the most
  // it scrolls in one frame.
  const EDGE = 56;
  const FASTEST = 14;

  // The drag under way, or null: the pointer's id, where it started and is,
  // the row and its list, whether it passed THRESHOLD (active), and where a
  // drop would put the row (changes, before).
  let drag = null;

  /** The list's rows that show, in order. */
  function rowsOf(list) {
    return Array.from(list.children).filter((row) => row.matches("[data-reorder-item]") && !row.hidden);
  }

  /** Whether ``row`` stays last in its list, so that no other goes after it. */
  function staysLast(row) {
    return row.hasAttribute("data-reorder-last");
  }

  /** Whether ``row`` stays first in its list, so that no other goes before it. */
  function staysFirst(row) {
    return row.hasAttribute("data-reorder-first");
  }

  /** Whether ``other`` comes after ``node`` in the document. */
  function follows(node, other) {
    return Boolean(node.compareDocumentPosition(other) & Node.DOCUMENT_POSITION_FOLLOWING);
  }

  /** The element whose scrolling moves ``node``: the nearest that scrolls, else the page. */
  function scrollerOf(node) {
    for (let at = node.parentElement; at && at !== document.body; at = at.parentElement) {
      if (at.scrollHeight > at.clientHeight && /auto|scroll/.test(getComputedStyle(at).overflowY)) return at;
    }
    return document.scrollingElement || root;
  }

  /**
   * Moves ``row`` before ``before`` (a child of its list), or to the end with
   * null; the rows that stay first or last keep their ends. Moving an
   * element takes focus from what is in it, so a row that holds focus stays
   * where it is and the rows between move past it: the order is the same and
   * focus, with its caret, is never lost.
   */
  function move(row, before) {
    const list = row.parentElement;
    const first = rowsOf(list).filter(staysFirst).pop();
    const last = rowsOf(list).find(staysLast);
    if (last && !(before && follows(before, last))) before = last;
    if (first && before && !follows(first, before)) before = first.nextElementSibling;
    if (before === row) return;
    if (!row.contains(document.activeElement)) {
      list.insertBefore(row, before);
      return;
    }
    const all = Array.from(list.children);
    const from = all.indexOf(row);
    const to = before ? all.indexOf(before) : all.length;
    const after = row.nextSibling;
    if (to > from) all.slice(from + 1, to).forEach((other) => list.insertBefore(other, row));
    else all.slice(to, from).forEach((other) => list.insertBefore(other, after));
  }

  /** Takes the drop line away. */
  function unmark() {
    drag.list.querySelectorAll("[data-reorder-drop]").forEach((row) => row.removeAttribute("data-reorder-drop"));
  }

  /**
   * Works out where a drop would put the row, from the pointer's height
   * against the middle of each other row, and draws the line there: at the
   * highest, after the rows that stay first, and at the lowest, before one
   * that stays last. A drop that would change nothing draws none.
   */
  function aim() {
    const rows = rowsOf(drag.list);
    const others = rows.filter((row) => row !== drag.item);
    const next = others.find((row) => {
      if (staysFirst(row)) return false;
      if (staysLast(row)) return true;
      const box = row.getBoundingClientRect();
      return drag.y < box.top + box.height / 2;
    });
    const last = others[others.length - 1];
    drag.changes = others.length > 0 && next !== rows[rows.indexOf(drag.item) + 1];
    drag.before = next || (last && last.nextElementSibling) || null;
    const marked = next || last;
    const side = next ? "before" : "after";
    if (drag.changes && marked.getAttribute("data-reorder-drop") === side) return;
    unmark();
    if (drag.changes) marked.setAttribute("data-reorder-drop", side);
  }

  /**
   * Each frame of a drag: near the top or bottom of the view, scrolls
   * toward the rows still out of it, and aims again, since a wheel may have
   * scrolled the page under a still pointer.
   */
  function follow() {
    const page = drag.scroller === document.scrollingElement;
    const box = drag.scroller.getBoundingClientRect();
    const top = page ? 0 : Math.max(0, box.top);
    const bottom = page ? root.clientHeight : Math.min(root.clientHeight, box.bottom);
    const list = drag.list.getBoundingClientRect();
    let by = 0;
    if (drag.y < top + EDGE && list.top < top) by = drag.y - top - EDGE;
    else if (drag.y > bottom - EDGE && list.bottom > bottom) by = drag.y - bottom + EDGE;
    if (by) {
      drag.scroller.scrollBy({
        top: Math.max(-FASTEST, Math.min(FASTEST, by / 4)), behavior: "instant",
      });
    }
    aim();
    drag.frame = requestAnimationFrame(follow);
  }

  /** Ends the drag, moving nothing. */
  function end() {
    cancelAnimationFrame(drag.frame);
    unmark();
    drag.item.removeAttribute("data-reorder-dragging");
    root.removeAttribute("data-reorder-active");
    drag = null;
  }

  /** The handle ``event`` is on, or null. */
  function handleOf(event) {
    return event.target instanceof Element ? event.target.closest("[data-reorder-handle]") : null;
  }

  document.addEventListener("pointerdown", function (event) {
    // A finger scrolls the page, from the handle too. Only the main button
    // drags: on a Mac, Control with it is the right click, whose menu can
    // keep the release from coming here.
    if (drag || !event.isPrimary || event.button !== 0 || event.ctrlKey
      || event.pointerType === "touch") return;
    const handle = handleOf(event);
    const item = handle && handle.closest("[data-reorder-item]");
    const list = item && item.parentElement.closest("[data-reorder]");
    if (!list) return;
    // Focus stays in the field it is in, and no text is selected.
    event.preventDefault();
    // Moves and the release come here even from outside the window.
    handle.setPointerCapture(event.pointerId);
    drag = {
      id: event.pointerId, x: event.clientX, y: event.clientY,
      startX: event.clientX, startY: event.clientY,
      item, list, scroller: scrollerOf(list),
      active: false, changes: false, before: null, frame: 0,
    };
  });

  document.addEventListener("pointermove", function (event) {
    if (!drag || event.pointerId !== drag.id) return;
    // No button is down, so the release never came here: the drag is over,
    // and the next click must not drop the row.
    if (!(event.buttons & 1)) {
      end();
      return;
    }
    drag.x = event.clientX;
    drag.y = event.clientY;
    if (drag.active || Math.hypot(drag.x - drag.startX, drag.y - drag.startY) < THRESHOLD) return;
    drag.active = true;
    drag.item.setAttribute("data-reorder-dragging", "");
    root.setAttribute("data-reorder-active", "");
    follow();
  });

  document.addEventListener("pointerup", function (event) {
    if (!drag || event.pointerId !== drag.id) return;
    drag.y = event.clientY;
    if (drag.active) aim();
    const { active, changes, item, before } = drag;
    end();
    if (!active || !changes) return;
    move(item, before);
    item.dispatchEvent(new CustomEvent("parishkit:reorder", { bubbles: true }));
  });

  // The browser took the pointer (a pen that scrolls), or the handle lost
  // it (the list was redrawn, or its release went elsewhere): nothing moves.
  ["pointercancel", "lostpointercapture"].forEach(function (type) {
    document.addEventListener(type, function (event) {
      if (drag && event.pointerId === drag.id) end();
    });
  });

  // Escape cancels the drag, and does nothing else meanwhile.
  document.addEventListener("keydown", function (event) {
    if (!drag || !drag.active || event.key !== "Escape") return;
    event.preventDefault();
    event.stopPropagation();
    end();
  }, true);

  // A pen on a handle drags it instead of scrolling (reorder.css), which the
  // browser decides as the pen lands; a pen is over the handle before that.
  // A finger is not, so its scrolling is never taken.
  document.addEventListener("pointerover", function (event) {
    const handle = event.pointerType === "pen" && handleOf(event);
    if (handle) handle.setAttribute("data-reorder-pen", "");
  });
  document.addEventListener("pointerout", function (event) {
    const handle = handleOf(event);
    if (handle) handle.removeAttribute("data-reorder-pen");
  });

  window.ParishKitReorder = Object.freeze({ move });
})();
