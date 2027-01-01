// Pages and emails' Family pages list (#1063; page-order-list.html).
//
// Moves a row by its Position menu, and all of them with Use the usual
// order; the family's parishkit/reorder.js makes each move and drags
// (UI-R-019). Saving, the review and the change gate are ui-v1.js's, which
// this only tells of a move. A page that is always first or last has no menu.
//
// Rename opens a dialog of the list; its form, and Delete's, ask for the same
// review. While a move isn't saved they wait and say why: the change redraws the
// list, which would lose the move. A change of the "cannot" boxes and the questions
// under the list, which are in the same form, holds them too (data-holds-change).
//
// Its listeners are on the document, so the list drawn again after a change
// works with no call.
(() => {
  const rowsOf = (form) => [...form.querySelectorAll("[data-page]")]
    .filter((row) => row.querySelector("[data-page-position]"));
  const fill = (text, values) =>
    text.replace(/\{(\w+)\}/g, (whole, key) => String(values[key] ?? whole));

  // Rename and Delete: held while a move is `unsaved`. The reason shares its room
  // with the count of the pages, so nothing moves.
  const hold = (form, unsaved) => {
    form.toggleAttribute("data-unsaved", unsaved);
    form.querySelectorAll("[data-own-page-action]").forEach((button) => {
      button.setAttribute("aria-disabled", String(unsaved));
      if (unsaved) button.setAttribute("aria-describedby", "own-page-wait");
      else button.removeAttribute("aria-describedby");
    });
  };

  // Whether the rows stand as saved.
  const orderOf = (form) => rowsOf(form).map((row) => row.dataset.page).join(" ");
  // The shared gate, whose listeners are first, has just said whether the form is as
  // saved.
  ["input", "change"].forEach((type) => document.addEventListener(type, (event) => {
    const form = event.target instanceof Element && event.target.closest("form[data-page-order]");
    if (form) hold(form, form.hasAttribute("data-holds-change"));
  }));

  // The rows moved: each menu shows its row's place, and the status line says
  // it once. `change` tells the shared gates, as typing would.
  const settle = (form, said) => {
    const rows = rowsOf(form);
    rows.forEach((row, at) => { row.querySelector("[data-page-position]").selectedIndex = at; });
    const usual = orderOf(form) === form.dataset.usual;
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
  // A box, or its page: the page's menu waits while "cannot attend Mass" is off.
  // The gates are told again, since the menu counts only while it can be used.
  document.addEventListener("change", (event) => {
    const form = event.target.form;
    if (!form?.matches("[data-page-order]") || !event.target.matches("[name=box], [name=attend_page]")) return;
    const page = form.elements.namedItem("attend_page");
    page.disabled = !form.querySelector("[name=box][value=cannot_attend]").checked;
    form.dispatchEvent(new Event("change", {bubbles: true}));
  });
  // Enter in a field of the boxes or the questions presses that panel's Save. The
  // browser would press the first one, and what was applied would then be said under
  // the list, out of sight (#4493).
  document.addEventListener("keydown", (event) => {
    const field = event.target;
    if (event.key !== "Enter" || event.isComposing || event.defaultPrevented
      || !(field instanceof HTMLInputElement) || !field.form?.matches("[data-page-order]")) return;
    const save = field.closest(".panel")?.querySelector("button[name=save]");
    if (!save) return;
    event.preventDefault();
    save.click();
  });
  document.addEventListener("parishkit:reorder", (event) => {
    const form = event.target.closest("form[data-page-order]");
    if (form && event.target.matches("[data-page]")) moved(form, event.target);
  });
  document.addEventListener("click", (event) => {
    const button = event.target instanceof Element && event.target.closest("[data-page-order-usual]");
    if (!button || button.getAttribute("aria-disabled") === "true") return;
    const form = button.form;
    const rows = new Map(rowsOf(form).map((row) => [row.dataset.page, row]));
    form.dataset.usual.split(" ").forEach((page) => window.ParishKitReorder.move(rows.get(page), null));
    settle(form, () => form.dataset.saidUsual);
  });

  // The dialogs. A held button does nothing: Delete's would submit. Cancel and
  // Escape put the saved title back, and focus returns to the button.
  document.addEventListener("click", (event) => {
    const at = event.target instanceof Element ? event.target : null;
    const button = at?.closest("[data-own-page-action]");
    if (button?.getAttribute("aria-disabled") === "true") {
      event.preventDefault();
      return;
    }
    const dialog = button?.dataset.ownPageOpen && document.getElementById(button.dataset.ownPageOpen);
    if (dialog) {
      dialog.showModal();
      const title = dialog.querySelector("[name=title]");
      title.focus();
      title.select();
    }
    at?.closest("[data-own-page-cancel]")?.closest("dialog").close();
  });
  const ours = (node) => node instanceof HTMLDialogElement && node.matches("[data-own-page-dialog]");
  // Not while its review is being prepared.
  document.addEventListener("cancel", (event) => {
    if (ours(event.target) && event.target.querySelector("form[aria-busy=true]")) event.preventDefault();
  }, true);
  document.addEventListener("close", (event) => {
    if (!ours(event.target)) return;
    const form = event.target.querySelector("form");
    form.reset();
    // The shared script clears its refusal and sets its gates by this.
    form.elements.namedItem("title").dispatchEvent(new Event("change", {bubbles: true}));
  }, true);
})();
