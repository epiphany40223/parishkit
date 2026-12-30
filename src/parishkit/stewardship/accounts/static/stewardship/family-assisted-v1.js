/*
 * The Family form in a session Open form started (#4352): Staff's part of the
 * page, which family.html loads only there, so a Family's form gets no heavier.
 *
 * It writes the time of the Family's earlier response, in the notice at the
 * top, in this browser's zone (date-format-v1.js), as the form's own times
 * are, before family-v1.js has the notice read out. After an accepted Submit,
 * which family-v1.js announces, it hides that paragraph: a newer response
 * counts now. The Family's name stays: it is part of the page, so it is
 * always about the form this page opened.
 */
(() => {
  "use strict";
  const notice = document.querySelector("[data-assisted]");
  if (!notice) return;
  if (window.ParishDates) window.ParishDates.localize(notice);
  document.addEventListener("stewardship:family-finished", () => {
    const earlier = document.getElementById("family-assisted-earlier");
    if (!earlier) return;
    earlier.hidden = true;
    // What is left is information, as for a Family that had not answered.
    notice.classList.replace("notice-warning", "notice-info");
    const icon = notice.querySelector("use");
    icon.setAttribute("href", icon.getAttribute("href").replace("#i-warning", "#i-info"));
  });
})();
