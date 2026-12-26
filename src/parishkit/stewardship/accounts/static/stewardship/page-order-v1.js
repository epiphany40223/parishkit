// Pages and emails' Family pages list (#1063; page-order-list.html).
//
// Moves a row by its Position menu, and all of them with Use the usual
// order; the family's parishkit/reorder.js makes each move and drags
// (UI-R-019). Saving, the review and the change gate are ui-v1.js's, which
// this only tells of a move. A page that is always first or last has no menu.
//
// Its listeners are on the document, so the list drawn again after a change
// works with no call.
(() => {
  const rowsOf = (form) => [...form.querySelectorAll("[data-page]")]
    .filter((row) => row.querySelector("[data-page-position]"));
  const fill = (text, values) =>
    text.replace(/\{(\w+)\}/g, (whole, key) => String(values[key] ?? whole));

  // The rows moved: each menu shows its row's place, and the status line says
  // it once. `change` tells the shared gates, as typing would.
  const settle = (form, said) => {
    const rows = rowsOf(form);
    rows.forEach((row, at) => { row.querySelector("[data-page-position]").selectedIndex = at; });
    const usual = rows.map((row) => row.dataset.page).join(" ") === form.dataset.usual;
    const button = form.querySelector("[data-page-order-usual]");
    button.setAttribute("aria-disabled", String(usual));
    // The reason describes the button only while it is true: a screen reader
    // reads a description that is hidden, too.
    if (usual) button.setAttribute("aria-describedby", "page-order-usual-hint");
    else button.removeAttribute("aria-describedby");
    form.querySelector("[data-page-order-said]").textContent = said(rows);
    form.dispatchEvent(new Event("change", {bubbles: true}));
  };
  const moved = (form, row) => settle(form, (rows) => fill(form.dataset.saidMoved, {
    name: row.querySelector(".page-order-name").textContent,
    position: rows.indexOf(row) + 1,
    count: rows.length,
  }));

  document.addEventListener("change", (event) => {
    const menu = event.target;
    if (!(menu instanceof HTMLSelectElement) || !menu.matches("[data-page-position]")) return;
    const row = menu.closest("[data-page]");
    const form = menu.form;
    const others = rowsOf(form).filter((other) => other !== row);
    // With no row to stand before, it goes to the end, which the shared code
    // keeps before the rows that stay last.
    window.ParishKitReorder.move(row, others[menu.selectedIndex] || null);
    moved(form, row);
    // The page moves only if the row went out of view.
    row.scrollIntoView({block: "nearest", behavior: "instant"});
  });
  document.addEventListener("parishkit:reorder", (event) => {
    const form = event.target.closest("form[data-page-order]");
    if (form) moved(form, event.target);
  });
  document.addEventListener("click", (event) => {
    const button = event.target instanceof Element && event.target.closest("[data-page-order-usual]");
    if (!button || button.getAttribute("aria-disabled") === "true") return;
    const form = button.form;
    const rows = new Map(rowsOf(form).map((row) => [row.dataset.page, row]));
    form.dataset.usual.split(" ").forEach((page) => window.ParishKitReorder.move(rows.get(page), null));
    settle(form, () => form.dataset.saidUsual);
  });
})();
