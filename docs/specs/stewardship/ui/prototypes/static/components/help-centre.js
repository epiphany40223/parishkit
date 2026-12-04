/*
 * The help centre's audience filter (#2617), prototype version: shows one
 * audience's topics, or both. The topics sit below the control.
 */
(function () {
  "use strict";
  document.querySelectorAll("input[name=aud]").forEach(function (radio) {
    radio.addEventListener("change", function () {
      document.querySelectorAll(".aud").forEach(function (group) {
        group.hidden = radio.value !== "all" && group.getAttribute("data-aud") !== radio.value;
      });
    });
  });
})();
