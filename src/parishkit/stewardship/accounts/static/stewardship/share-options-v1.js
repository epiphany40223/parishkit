// Share options' table editor (#2995; share-fields.html, share-row.html).
// Moves a row by its Position menu or its drag handle, adds a row, and marks
// one for deletion or takes a blank new one away. Saving, the change and
// complete gates and the fields' live checks are ui-v1.js's, which this only
// tells of each change; the drag is the family's parishkit/reorder.js
// (UI-R-019).
//
// What a row posts never depends on where it stands: its fields keep the
// index they were drawn with, and its Position menu, which posts ORDER, says
// its place. So moving a row rewrites the menus and nothing else, and a
// message stays with its field. The page is wired at load and again after an
// in-place redraw (parishkit:swap).
(() => {
  // A browser that sizes a text box by its text needs no script for it.
  const GROWS = window.CSS?.supports?.("field-sizing", "content");
  const wired = new WeakMap(); // form -> its number(), for pageshow

  // Write only what changed: ui-v1.js watches the form's nodes, and a screen
  // reader says a rewritten name again.
  const setText = (node, text) => { if (node.textContent !== text) node.textContent = text; };
  const fill = (template, values) =>
    template.replace(/\{(\w+)\}/g, (whole, key) => String(values[key] ?? whole));

  const wire = (form) => {
    const list = form.querySelector("[data-share-rows]");
    if (!list || wired.has(form)) return;
    const part = (row, name) => row.querySelector(`[name$="-${name}"]`);
    const labels = () => [...list.querySelectorAll("textarea")];

    // ---- The full label's box ----------------------------------------------
    // As tall as its text, without moving the page as it is measured.
    const fit = (box) => {
      if (GROWS || box.closest("[hidden]")) return;
      const top = window.scrollY;
      box.style.height = "auto";
      box.style.height = `${box.scrollHeight + box.offsetHeight - box.clientHeight}px`;
      if (window.scrollY !== top) window.scrollTo({top, behavior: "instant"});
    };
    labels().forEach(fit);
    if (!GROWS) {
      let width = list.clientWidth;
      new ResizeObserver(() => {
        if (list.clientWidth === width) return;
        width = list.clientWidth;
        labels().forEach(fit);
      }).observe(list);
    }
    const add = form.querySelector("[data-share-add]");
    // A locked campaign: the rows only show, and short labels are plain boxes.
    if (!add) {
      wired.set(form, () => {});
      return;
    }

    // ---- Reading the rows --------------------------------------------------
    const said = form.querySelector("[data-share-said]");
    const limit = document.getElementById("share-limit");
    const total = form.elements["options-TOTAL_FORMS"];
    const words = list.dataset;
    const shown = () => [...list.children].filter((row) => !row.hidden);
    const removed = (row) => part(row, "DELETE").checked;
    const kept = () => shown().filter((row) => !removed(row));
    const isNew = (row) => row.hasAttribute("data-share-new");
    // A new row with nothing in it: ignored on save, as the server ignores it.
    const blank = (row) => isNew(row) && !part(row, "label").value.trim()
      && !part(row, "short_label").value.trim() && !part(row, "free_text").checked;
    // At most 30 characters, so the status line keeps to its room even with
    // a short label past its limit.
    const nameOf = (row) => (part(row, "short_label").value.trim()
      || part(row, "label").value.trim()).slice(0, 30).trim() || words.newName;
    const say = (text) => { said.textContent = text; };

    // Bring every row's menu and words up to date. Each menu offers one
    // number for each kept row and shows the row's own. What it posts is the
    // row's place among the rows that will be saved: a blank new row posts
    // none (with an order number Django would ask it for a label), and does
    // not shift the others, which would count as a change.
    const number = () => {
      const keep = kept();
      let place = 0;
      shown().forEach((row) => {
        const gone = removed(row);
        const empty = !gone && blank(row);
        const at = keep.indexOf(row);
        const select = part(row, "ORDER");
        const own = empty ? "" : String(place + 1);
        if (!gone && !empty) place += 1;
        row.classList.toggle("is-removed", gone);
        // A deleted new row was never saved, so it posts nothing, as if it
        // had never been added, and is no change by itself.
        part(row, "DELETE").disabled = gone && isNew(row);
        select.toggleAttribute("data-change-ignore", empty);
        part(row, "label").required = !gone && !empty;
        if (!gone) {
          while (select.options.length > keep.length) select.remove(keep.length);
          while (select.options.length < keep.length) select.add(new Option());
          [...select.options].forEach((option, index) => {
            setText(option, String(index + 1));
            const value = index === at ? own : String(index + 1);
            if (option.value !== value) option.value = value;
          });
          select.selectedIndex = at;
        }
        row.querySelectorAll("[data-share-name]").forEach((node) => setText(node, nameOf(row)));
        row.querySelectorAll("[data-share-which]").forEach((node) =>
          setText(node, gone ? words.whichRemoved : fill(words.which, {number: at + 1})));
      });
      const full = shown().length >= Number(words.limit);
      limit.hidden = !full;
      add.setAttribute("aria-disabled", String(full));
      if (full) add.setAttribute("aria-describedby", limit.id);
      else add.removeAttribute("aria-describedby");
    };
    wired.set(form, number);

    // ---- Moving a row ------------------------------------------------------
    const moved = (row) => {
      number();
      const keep = kept();
      say(fill(words.saidMoved,
        {name: nameOf(row), number: keep.indexOf(row) + 1, count: keep.length}));
    };
    const moveTo = (row, index) => {
      const others = kept().filter((other) => other !== row);
      const before = index < others.length ? others[index]
        : others[others.length - 1].nextElementSibling;
      window.ParishKitReorder.move(row, before);
      moved(row);
      // The menu stays in use where its row went; the page moves only if
      // that is out of view.
      row.scrollIntoView({block: "nearest", behavior: "instant"});
    };
    list.addEventListener("parishkit:reorder", (event) => moved(event.target));

    // ---- Deleting a row ----------------------------------------------------
    // A row marked for deletion shows no error, since nothing in it is
    // sent; a live one comes back with Undo if it still holds.
    const holdErrors = (row, gone) => ["label", "short_label"].forEach((name) => {
      const field = part(row, name);
      if (gone && field.getAttribute("aria-invalid") === "true") {
        field.setAttribute("data-share-held", "");
        field.setAttribute("aria-invalid", "false");
      } else if (!gone && field.hasAttribute("data-share-held")) {
        field.removeAttribute("data-share-held");
        field.setAttribute("aria-invalid", String(!field.validity.valid));
      }
    });
    list.addEventListener("change", (event) => {
      const row = event.target.closest("[data-share-row]");
      if (event.target === part(row, "ORDER")) moveTo(row, event.target.selectedIndex);
      else if (event.target === part(row, "DELETE")) {
        // First, so a label is required again before it is checked.
        number();
        holdErrors(row, event.target.checked);
      } else if (event.target === part(row, "free_text")) number();
    });
    // A new row with nothing in it has nothing to lose, so it goes at once,
    // any message with it. It stays in the form, empty and hidden, for the
    // next Add an option.
    const takeAway = (row) => {
      ["label", "short_label"].forEach((name) => { part(row, name).value = ""; });
      part(row, "free_text").checked = false;
      part(row, "label").required = false;
      part(row, "ORDER").replaceChildren(new Option("", ""));
      part(row, "ORDER").setAttribute("data-change-ignore", "");
      row.hidden = true;
      number();
      // The fields' own listeners clear their marks, and the gates follow.
      ["label", "short_label"].forEach((name) =>
        part(row, name).dispatchEvent(new Event("input", {bubbles: true})));
      say(words.saidGone);
      add.focus();
    };
    list.addEventListener("click", (event) => {
      const button = event.target.closest("[data-share-delete]");
      if (!button) return;
      const row = button.closest("[data-share-row]");
      if (!removed(row) && blank(row)) {
        takeAway(row);
        return;
      }
      const box = part(row, "DELETE");
      box.checked = !box.checked;
      box.dispatchEvent(new Event("change", {bubbles: true}));
      say(fill(box.checked ? words.saidRemoved : words.saidBack,
        {name: nameOf(row), number: kept().indexOf(row) + 1}));
    });

    // ---- Adding a row ------------------------------------------------------
    // A copy of a blank row at the form's next index.
    const pattern = list.querySelector("[data-share-new][hidden]")?.cloneNode(true);
    const copy = () => {
      const row = pattern.cloneNode(true);
      const from = `options-${part(row, "label").name.split("-")[1]}-`;
      const to = `options-${total.value}-`;
      row.querySelectorAll("*").forEach((node) => {
        ["name", "id", "for", "aria-describedby", "data-enabled-when"].forEach((name) => {
          const value = node.getAttribute(name);
          if (value?.includes(from)) node.setAttribute(name, value.replaceAll(from, to));
        });
      });
      total.value = String(Number(total.value) + 1);
      return row;
    };
    add.addEventListener("click", () => {
      if (add.getAttribute("aria-disabled") === "true") return;
      // A row still blank is the one to fill in.
      let row = shown().find(blank);
      if (!row) {
        row = list.querySelector("[data-share-new][hidden]");
        const fresh = !row;
        if (fresh) row = copy();
        row.hidden = false;
        list.append(row);
        if (fresh) window.ParishRegions.enhance(row);
        number();
        fit(part(row, "label"));
      }
      part(row, "label").focus();
    });

    // ---- Typing ------------------------------------------------------------
    // A label is one line: Enter does nothing in its box, and a line break or
    // tab that arrives another way (a paste) becomes a space, one for one, so
    // the caret keeps its place.
    list.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && event.target.matches("textarea") && !event.isComposing) {
        event.preventDefault();
      }
    });
    list.addEventListener("input", (event) => {
      const field = event.target;
      const row = field.closest("[data-share-row]");
      // A menu or a box says what changed in its change event, which comes
      // after this one: renumbering now would put the menu back.
      if (!field.matches("textarea, [type=text]")) return;
      if (field.matches("textarea")) {
        if (event.inputType && /[\n\t]/.test(field.value)) {
          const caret = field.selectionStart;
          field.value = field.value.replace(/[\n\t]/g, " ");
          field.setSelectionRange(caret, caret);
          field.dispatchEvent(new Event("input", {bubbles: true}));
          return;
        }
        fit(field);
      }
      // Names follow the labels, and a new row counts once it holds text.
      if (!row.hidden) number();
    });

    // A browser or the server may draw the rows with positions that are not
    // their order on the page (a refused form drawn again): the menus win.
    const order = (row) => Number(part(row, "ORDER").value) || Infinity;
    const sorted = shown().sort((one, other) => order(one) - order(other));
    if (shown().some((row, index) => row !== sorted[index])) list.prepend(...sorted);
    number();
  };

  const wireAll = (root) => root.querySelectorAll?.("form[data-share-editor]").forEach(wire);
  wireAll(document);
  document.addEventListener("parishkit:swap", (event) => wireAll(event.target));
  // A browser may bring back Delete boxes with no event (ui-v1.js greys
  // their rows then).
  window.addEventListener("pageshow", () => {
    document.querySelectorAll("form[data-share-editor]").forEach((form) => wired.get(form)?.());
  });
})();
