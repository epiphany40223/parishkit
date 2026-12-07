/*
 * The Help panel (#2617, UI-R-006), prototype version. The shared component
 * ships with #2616.
 *
 * - A control with aria-controls="help-panel" opens the panel, at the section
 *   its data-help-anchor names; [data-open-help] does so from a toggletip's
 *   note. Focus moves to the panel's heading or that section's.
 * - Escape, Close or the control that opened it closes it and focus returns
 *   to that control. Nothing on the page moves.
 * - Keyboard or script focus that lands on a control under the panel closes
 *   it and stays on that control (Administrator, 2026-12-03, #2420); pointer
 *   use leaves the panel open.
 *
 * Not drawn: remembering the open panel per browser, and reading topics from
 * the server. Both topics here are in the page.
 */
(function () {
  "use strict";
  var panel = document.getElementById("help-panel");
  var body = panel.querySelector(".help-body");
  var helpButton = document.querySelector(".help-btn");
  var opener = null;
  var pointer = false; // Whether the press under way is a pointer's.

  /** Returns true while the panel is open. */
  function isOpen() {
    return panel.hasAttribute("data-open");
  }
  /** Marks the control that opened the panel as expanded, and no other. */
  function setExpanded() {
    document.querySelectorAll("[aria-controls=help-panel]").forEach(function (button) {
      button.setAttribute("aria-expanded", isOpen() && button === opener ? "true" : "false");
    });
  }
  /** Shows one topic. */
  function showTopic(name) {
    panel.querySelectorAll("[data-topic]").forEach(function (topic) {
      topic.hidden = topic.getAttribute("data-topic") !== name;
    });
  }
  /** Opens the page's topic, at a section's heading when one is named. */
  function open(from, anchor) {
    opener = from;
    showTopic(body.querySelector("[data-topic]").getAttribute("data-topic"));
    panel.setAttribute("data-open", "");
    setExpanded();
    var heading = panel.querySelector(anchor || "h2");
    // The panel is visible as soon as this layout read applies data-open, so
    // focus needs no delay.
    body.scrollTop = anchor ? heading.offsetTop - body.offsetTop - 16 : 0;
    heading.focus({ preventScroll: true });
  }
  /** Closes the panel; focus returns to its opener unless told otherwise. */
  function close(returnFocus) {
    panel.removeAttribute("data-open");
    setExpanded();
    if (returnFocus) {
      opener.focus();
    }
  }
  /** Returns true when an element is drawn under the panel, even partly. */
  function covered(element) {
    var box = element.getBoundingClientRect();
    var over = panel.getBoundingClientRect();
    return box.right > over.left && box.left < over.right && box.bottom > over.top && box.top < over.bottom;
  }

  document.addEventListener("click", function (event) {
    var button = event.target.closest("[aria-controls=help-panel]");
    var link = event.target.closest("[data-open-help]");
    if (link) {
      event.preventDefault();
      open(helpButton, link.getAttribute("data-open-help"));
    } else if (button && isOpen() && opener === button) {
      close(true);
    } else if (button) {
      open(button, button.getAttribute("data-help-anchor"));
    }
  });
  panel.querySelector("[data-help-close]").addEventListener("click", function () {
    close(true);
  });
  panel.addEventListener("click", function (event) {
    var link = event.target.closest("[data-topic-link]");
    if (link) {
      event.preventDefault();
      showTopic(link.getAttribute("data-topic-link"));
      body.scrollTop = 0;
      panel.querySelector("[data-topic]:not([hidden]) h2").focus({ preventScroll: true });
    }
  });
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && isOpen()) {
      close(true);
    }
  });

  // A pointer press moves focus between its pointerdown and its click.
  document.addEventListener("pointerdown", function () { pointer = true; }, true);
  document.addEventListener("click", function () { pointer = false; }, true);
  document.addEventListener("keydown", function () { pointer = false; }, true);
  /** Closes the panel when the focused control is under it. */
  function closeIfCovering(element) {
    if (isOpen() && document.activeElement === element && !panel.contains(element) && covered(element)) {
      close(false);
    }
  }
  document.addEventListener("focusin", function (event) {
    var element = event.target;
    if (!pointer) {
      closeIfCovering(element);
      // A browser scrolls a focused control into view after this event, which
      // may bring it under the panel, so look again once it has.
      window.requestAnimationFrame(function () { closeIfCovering(element); });
    }
  });
})();
