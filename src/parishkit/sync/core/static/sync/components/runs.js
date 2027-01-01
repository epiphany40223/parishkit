/*
 * The Runs page (#2214): counts how long each running step has run.
 *
 * The server sends the moment a step started (<time data-runs-since>), as an
 * answer that held the elapsed time would differ at every read (UI spec,
 * "Self-updating regions"). No live region holds it, so nothing is announced.
 */
(function () {
  "use strict";

  /** ``seconds`` in words, as jobs/views.py's ``took`` has them. */
  function words(seconds) {
    var minutes = Math.floor(seconds / 60);
    var hours = Math.floor(minutes / 60);
    if (hours) {
      return hours + " h " + (minutes % 60) + " min";
    }
    return minutes ? minutes + " min " + (seconds % 60) + " s" : seconds + " s";
  }

  /** Writes how long each running step has run by now. A browser's clock that
   * is behind the server's never shows less than nothing. */
  function count() {
    document.querySelectorAll("time[data-runs-since]").forEach(function (el) {
      var since = new Date(el.getAttribute("datetime")).getTime();
      el.textContent = words(Math.max(0, Math.floor((Date.now() - since) / 1000)));
    });
  }

  document.addEventListener("DOMContentLoaded", count);
  document.addEventListener("parishkit:drawn", count);
  window.setInterval(count, 1000);
})();
