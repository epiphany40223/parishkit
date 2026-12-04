/*
 * Ministry requests (#2617), prototype version: ticking rows drives the
 * always-drawn bulk bar, so nothing moves.
 */
(function () {
  "use strict";
  var boxes = Array.prototype.slice.call(document.querySelectorAll("tbody .sel input"));
  var all = document.getElementById("all");
  var count = document.getElementById("bulk-count");
  var why = document.getElementById("bulk-why");
  var bulk = document.querySelectorAll(".bulk .btn");

  /** Redraws the count, the Select all box and the bulk buttons. */
  function update() {
    var ticked = boxes.filter(function (box) { return box.checked; }).length;
    count.textContent = ticked + " selected";
    all.checked = ticked === boxes.length;
    all.indeterminate = ticked > 0 && ticked < boxes.length;
    bulk.forEach(function (button, i) {
      // Back to review needs a decided request; none are, on this stage.
      button.setAttribute("aria-disabled", ticked === 0 || i === 2 ? "true" : "false");
    });
    why.textContent = ticked === 0 ? "Tick requests to decide them together." : "Back to review needs a decided request.";
  }
  boxes.forEach(function (box) { box.addEventListener("change", update); });
  all.addEventListener("change", function () {
    boxes.forEach(function (box) { box.checked = all.checked; });
    update();
  });
})();
