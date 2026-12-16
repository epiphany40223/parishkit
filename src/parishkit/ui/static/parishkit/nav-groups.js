/*
 * ParishKit collapsible menu groups (#2685, UI-R-008).
 *
 * An opt-in part of the sidebar shell (docs/specs/ui-conventions/spec.md,
 * "The shell"). A product opts in by marking its navigation with
 * data-nav-collapse="<product>" and each group that has a heading with
 * data-nav-group="<id>". For each such group this script moves the
 * heading's text into a button inside the heading, so the heading keeps
 * its role and the button carries aria-expanded and aria-controls (the
 * group's list). Without script there is no button and every group is
 * open; nothing in the markup is collapsed to begin with.
 *
 * Every group starts open. Each browser remembers the groups a person
 * collapsed, under the one localStorage key pk-nav-collapsed:<product>,
 * as a JSON object {"<group id>": true}. A value that is not such an
 * object (corrupt, or written by an older version) is ignored, and an id
 * no group has (a group that went away, or one this page does not show)
 * changes nothing. A group with no stored entry is open. The group that
 * holds the current page (an entry with aria-current) always starts open,
 * whatever is stored, and the stored value is left as it was, so other
 * pages still show the person's choice. Storage can be unavailable
 * (private windows, blocked site data): every access is guarded and the
 * groups then simply start open. Collapsing moves nothing above the
 * group and leaves its button where it was, even in a menu scrolled to its
 * end (UI-R-011); so does opening a group while another is still collapsed.
 * The room this takes below the menu is never negative and is gone once the
 * menu is long enough without it.
 *
 * Load it without defer, right after the navigation, so the remembered
 * groups are set once the menu is parsed and before the page content is,
 * rather than the menu jumping after the page shows (as Stewardship's
 * classic menu did, #620). It does not need shell.js, and the drawer below
 * 60rem behaves the same. The look is nav-groups.css. No dependencies and
 * no build step (UI-S-002); it writes no markup from text (UI-S-001).
 */
(function () {
  "use strict";

  var PREFIX = "pk-nav-collapsed:";

  /** The stored {id: true} object for a key, or an empty one when storage
      is unavailable or the value is not such an object. */
  function read(key) {
    var state = Object.create(null);
    try {
      var value = JSON.parse(window.localStorage.getItem(key));
      if (value && typeof value === "object" && !Array.isArray(value)) {
        Object.keys(value).forEach(function (id) {
          if (value[id] === true) {
            state[id] = true;
          }
        });
      }
    } catch (error) {
      /* Nothing stored, or nothing usable: every group starts open. */
    }
    return state;
  }

  /** Records one group's state, merged into what is stored now (another
      tab may have changed other groups); an empty state removes the key. */
  function save(key, id, collapsed) {
    var state = read(key);
    if (collapsed) {
      state[id] = true;
    } else {
      delete state[id];
    }
    try {
      if (Object.keys(state).length) {
        window.localStorage.setItem(key, JSON.stringify(state));
      } else {
        window.localStorage.removeItem(key);
      }
    } catch (error) {
      /* Nothing to remember without storage. */
    }
  }

  /** Shows or hides a group's list and sets its button's aria-expanded. */
  function show(button, list, open) {
    button.setAttribute("aria-expanded", open ? "true" : "false");
    list.hidden = !open;
  }

  /** The element whose scrolling moves the menu: the nearest ancestor
      that scrolls (the sidebar, or the open drawer), else the page. */
  function scroller(el) {
    for (var node = el.parentElement; node; node = node.parentElement) {
      if (
        node.scrollHeight > node.clientHeight &&
        /auto|scroll/.test(window.getComputedStyle(node).overflowY)
      ) {
        return node;
      }
    }
    return document.scrollingElement || document.documentElement;
  }

  /** Makes one group collapsible: the button in its heading, its start
      state, and the click (Enter and Space click a button too). */
  function wire(nav, room, product, key, stored, group) {
    var id = group.getAttribute("data-nav-group");
    var heading = group.firstElementChild;
    var list = heading && heading.nextElementSibling;
    if (!id || !list || !/^H[1-6]$/.test(heading.tagName)) {
      return; // Not a heading and its list: leave the group as it is.
    }
    if (heading.querySelector("[data-nav-group-toggle]")) {
      return; // Already wired: the script was loaded twice.
    }
    if (!list.id) {
      list.id = "pk-nav-group-" + product + "-" + id;
    }
    var button = document.createElement("button");
    button.type = "button";
    button.setAttribute("data-nav-group-toggle", "");
    button.setAttribute("aria-controls", list.id);
    while (heading.firstChild) {
      button.appendChild(heading.firstChild);
    }
    heading.appendChild(button);
    var current = group.querySelector('[aria-current="page"], [aria-current="true"]');
    show(button, list, Boolean(current) || !stored[id]);

    button.addEventListener("click", function () {
      var open = list.hidden;
      // Focus inside the list would be lost when it hides (and in the
      // drawer would fall out of it), so it moves to the button. A click
      // usually focuses the button anyway, but Safari, and Firefox on
      // macOS, leave focus where it was.
      var held = !open && list.contains(document.activeElement);
      var top = button.getBoundingClientRect().top;
      var menu = scroller(nav); // Found now: shorter, it may not scroll.
      var at = menu.scrollTop;
      if (open) {
        // Start from none: what is still needed is worked out again below,
        // after the group has grown back, so none is left over.
        room.set(0);
      }
      show(button, list, open);
      if (held) {
        button.focus();
      }
      // A menu scrolled to its end would be pulled back by the browser
      // when it gets shorter, moving the button just pressed down under
      // the pointer (UI-R-011). Room below the menu lets it scroll back to
      // where it was, before any paint. Opening a group can do the same:
      // the room dropped above may still be needed by other collapsed
      // groups, so it is fitted again, and is left empty once the menu is
      // long enough without it.
      if (button.getBoundingClientRect().top - top > 0.5) {
        room.fit(menu, at);
        menu.scrollTop = at;
      }
      save(key, id, !open);
    });
  }

  /** The room added below a navigation (its bottom margin, set through
      the style object, never a style attribute in the markup) that keeps a
      collapsed group's button in place in a menu scrolled to its end. */
  function roomBelow(nav) {
    var room = {
      px: 0,
      set: function (px) {
        room.px = px;
        nav.style.marginBottom = px ? px + "px" : "";
      },
      /** Just enough room for ``menu`` to scroll to ``at``. How far the
          button moved is not enough when the shorter menu fits its
          scroller: the shell stretches the navigation there, and that slack
          takes up room first. So add more than can be needed, which leaves
          no slack, and take back what the menu's height then shows to be
          too much (less a pixel: scrollHeight is a whole number). Never
          less than none: a button that moved down because focus scrolled
          its heading into view (not because the menu got shorter) leaves
          a menu that is long enough, and "too much" is then more than the
          room. */
      fit: function (menu, at) {
        room.set(room.px + at + menu.clientHeight);
        room.set(Math.max(0, room.px - (menu.scrollHeight - menu.clientHeight - at - 1)));
      },
    };
    return room;
  }

  Array.prototype.forEach.call(
    document.querySelectorAll("[data-nav-collapse]"),
    function (nav) {
      var product = nav.getAttribute("data-nav-collapse");
      if (!product) {
        return;
      }
      var key = PREFIX + product;
      var stored = read(key);
      var room = roomBelow(nav);
      Array.prototype.forEach.call(nav.querySelectorAll("[data-nav-group]"), function (group) {
        wire(nav, room, product, key, stored, group);
      });
    }
  );
})();
