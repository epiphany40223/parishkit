/*
 * Mockup controls (#2617). Not part of the design and never shipped: the
 * pages and their components know nothing about this file, and it only does
 * what a person could (choose, type, press).
 *
 * - Links to nowhere and forms stay on the page.
 * - Family pages get a bar with a scheme switch (the real ones follow the
 *   device), and the Member page's also shows a field error and says where
 *   Next and Leave would go.
 * - The navigation sketch's hub shows its sections in place; in the portal
 *   each is its own page and address.
 */
(function () {
  "use strict";
  document.addEventListener("click", function (event) {
    if (event.target.closest("a[href='#']")) {
      event.preventDefault();
    }
  });
  document.addEventListener("submit", function (event) { event.preventDefault(); });

  /** Returns an element with attributes and children. */
  function make(tag, attributes, children) {
    var el = document.createElement(tag);
    Object.keys(attributes).forEach(function (name) { el.setAttribute(name, attributes[name]); });
    el.append.apply(el, children || []);
    return el;
  }
  /** Sends an event as the browser would. */
  function send(el, type) {
    el.dispatchEvent(new Event(type, { bubbles: true }));
  }

  /** The scheme switch: Device, Light or Dark for this page only. */
  function schemeSwitch() {
    var labels = ["Device", "Light", "Dark"].map(function (name) {
      var radio = make("input", { type: "radio", name: "proto-theme", value: name.toLowerCase() });
      radio.checked = name === "Device";
      radio.addEventListener("change", function () {
        if (radio.value === "device") {
          document.documentElement.removeAttribute("data-theme");
        } else {
          document.documentElement.setAttribute("data-theme", radio.value);
        }
      });
      return make("label", {}, [radio, name]);
    });
    return make("fieldset", {}, [make("legend", {}, ["Scheme"]), make("div", { class: "segmented" }, labels)]);
  }
  /** The Member page's "Show a field error", on First name. */
  function errorSwitch(first) {
    var box = make("input", { type: "checkbox", id: "proto-error" });
    box.addEventListener("change", function () {
      if (box.checked) {
        document.querySelector("input[name=confirm][value=edit]").click();
        first.value = "";
        send(first, "blur");
        first.scrollIntoView({ block: "center" });
      } else {
        first.value = first.getAttribute("data-orig");
        send(first, "input");
      }
    });
    return make("label", { class: "check" }, [box, "Show a field error"]);
  }
  /** Says where a control would go, when the page has no field error. */
  function sayOnClick(selector, say, words) {
    var el = document.querySelector(selector);
    if (el) {
      el.addEventListener("click", function () {
        say.textContent = document.querySelector("[aria-invalid=true]:not(#code)") ? "" : words;
      });
    }
  }

  if (document.body.classList.contains("fam")) {
    var first = document.getElementById("first");
    var say = make("span", { role: "status" });
    var row = make("div", { class: "proto-row" }, [schemeSwitch()].concat(first ? [errorSwitch(first)] : []));
    var summary = make("summary", {}, [make("strong", {}, ["Mockup controls"]), " (not part of the design)"]);
    document.body.prepend(make("div", { class: "proto-bar", role: "region", "aria-label": "Mockup controls" }, [
      make("div", { class: "fam-col proto-inner" }, [make("details", {}, [summary, row]), say])
    ]));
    sayOnClick("#next", say, "Mockup: Next would open Rose Bell (step 4).");
    sayOnClick("#cancel-dialog [data-answer=leave]", say, "Mockup: this would sign out and return to the sign-in page.");
  }

  var hub = document.querySelectorAll(".hub-frame .tabs a");
  hub.forEach(function (link) {
    link.addEventListener("click", function (event) {
      event.preventDefault();
      hub.forEach(function (other) { other.removeAttribute("aria-current"); });
      link.setAttribute("aria-current", "page");
      document.querySelectorAll(".hub-section").forEach(function (section) {
        section.hidden = "#" + section.id !== link.getAttribute("href");
      });
    });
  });
})();
