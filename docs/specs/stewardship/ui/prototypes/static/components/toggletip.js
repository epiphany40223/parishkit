/*
 * The "i" toggletip (#2617, UI-R-005), prototype version. The shared script
 * ships with #2610 and has the same markup: a button with data-tip-toggle,
 * and the note its aria-controls names. Click or Enter opens it; its button,
 * Escape or a press elsewhere closes it. One polite live region says the
 * note once, as it opens.
 *
 * As in the approved mockup, a press on the note leaves it open and so does
 * focus moving on. The decided rule (UI-R-005, 2026-12-05) differs on the
 * first: a press on the note closes it. The shared script follows that
 * rule; this prototype does not (docs/specs/stewardship/ui/spec.md,
 * Prototypes).
 */
(function () {
  "use strict";
  var said = document.createElement("div");
  said.className = "visually-hidden";
  said.setAttribute("aria-live", "polite");
  document.body.append(said);
  var open = null; // The open tip's button, or null.

  /** Returns a button's note. */
  function noteOf(button) {
    return document.getElementById(button.getAttribute("aria-controls"));
  }
  /** Closes the open note, if any. */
  function close() {
    if (open) {
      noteOf(open).hidden = true;
      open.setAttribute("aria-expanded", "false");
      said.textContent = "";
      open = null;
    }
  }
  /** Opens a button's note and says it. */
  function show(button) {
    close();
    open = button;
    noteOf(button).hidden = false;
    button.setAttribute("aria-expanded", "true");
    said.textContent = noteOf(button).textContent;
  }

  document.addEventListener("click", function (event) {
    var button = event.target.closest("[data-tip-toggle]");
    if (button) {
      if (button === open) {
        close();
      } else {
        show(button);
      }
    } else if (open && (event.target.closest("[data-open-help]") || !noteOf(open).contains(event.target))) {
      close();
    }
  });
  // Capture, so Escape closes the note alone and not the Help panel too.
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && open) {
      var button = open;
      close();
      button.focus();
      event.stopPropagation();
    }
  }, true);
})();
