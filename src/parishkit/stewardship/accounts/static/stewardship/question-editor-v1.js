// Pages and emails' own questions (#1063; page-questions.html).
//
// Opens a question's fields in its row, adds a question or a choice, moves one by its
// Position menu or its drag handle (the family's parishkit/reorder.js, UI-R-019), and
// takes a deleted one out of the list. Saving, the review and the change gate are ui-v1.js's, which
// this only tells of a change.
//
// The questions and the choices of each are lists that work alike: data-list-rows with
// data-list-row in it, each with its hidden number field, whose order in the form is
// what is saved. Every place of a choice is drawn, so Add a choice shows the next one;
// Add a question shows the spare row, and copies of it after that. The hidden new rows
// are always last.
//
// Its listeners are on the document, so the list drawn again after a change works with
// no call.
(() => {
  const PANEL = "[data-questions][data-limit]";
  // Write only what changed: a screen reader says a rewritten name again.
  const setText = (node, text) => { if (node && node.textContent !== text) node.textContent = text; };
  const fill = (text, values) =>
    text.replace(/\{(\w+)\}/g, (whole, key) => String(values[key] ?? whole));
  const say = (panel, text) => { panel.querySelector("[data-question-said]").textContent = text; };
  // The shared gates hear of a change that no field made, as of typing.
  const tell = (panel) => panel.closest("form").dispatchEvent(new Event("change", {bubbles: true}));

  // ---- The rows of a list ----------------------------------------------------
  // A question's own parts, never those of its choices.
  const own = (row, name) => [...row.querySelectorAll(`[data-list-${name}]`)]
    .find((node) => node.closest("[data-list-row]") === row);
  const isQuestion = (row) => row.hasAttribute("data-question");
  const isNew = (row) => row.hasAttribute("data-list-new");
  const keyOf = (row) => Number(own(row, "key").value);
  const shown = (list) => [...list.children].filter((row) => !row.hidden);
  const words = (row) => own(row, "words").value.trim().replace(/\s+/g, " ");
  const nameOf = (panel, row) => {
    const text = words(row);
    if (!text) return isQuestion(row) ? panel.dataset.newQuestion : panel.dataset.newChoice;
    return text.length > 40 ? `${text.slice(0, 39).trim()}…` : text;
  };

  // Every row's menu offers one number for each row, and shows its own.
  const number = (panel, list) => {
    const rows = shown(list);
    rows.forEach((row, at) => {
      const menu = own(row, "position");
      while (menu.options.length > rows.length) menu.remove(rows.length);
      while (menu.options.length < rows.length) menu.add(new Option());
      [...menu.options].forEach((option, index) => setText(option, String(index + 1)));
      menu.selectedIndex = at;
      setText(own(row, "place"), String(at + 1));
      const name = nameOf(panel, row);
      row.querySelectorAll("[data-list-name]").forEach((node) => {
        if (node.closest("[data-list-row]") === row) setText(node, name);
      });
    });
    if (list.matches(".question-rows")) count(panel, rows.length);
  };
  // The header's note: how many there are, and what they cost once there are many.
  const count = (panel, total) => {
    panel.querySelectorAll("[data-question-count]").forEach((node) => setText(node, String(total)));
    const many = total >= Number(panel.dataset.many);
    panel.querySelector("[data-question-few]").toggleAttribute("data-unsaid", many);
    panel.querySelector("[data-question-many]").toggleAttribute("data-unsaid", !many);
    panel.querySelector("[data-question-add]")
      .setAttribute("aria-disabled", String(total >= Number(panel.dataset.limit)));
  };

  // ---- A question's row ------------------------------------------------------
  const kindOf = (row) => {
    const at = row.querySelector("[data-question-kind]:checked, p[data-question-kind]");
    return at.dataset.questionKind;
  };
  // What the row says of its question, once its fields are closed.
  const sum = (panel, row) => {
    const box = row.querySelector("[data-question-choice-box]:not([hidden])");
    const facts = [kindOf(row), row.querySelector("[data-question-page]").selectedOptions[0].textContent];
    const must = row.querySelector("[data-question-must]");
    if (must.checked && !must.disabled) facts.push(panel.dataset.mandatory);
    setText(row.querySelector("[data-question-words]"), words(row) || panel.dataset.newQuestion);
    setText(row.querySelector("[data-question-facts]"), facts.join(" · "));
    const line = row.querySelector("[data-question-choices]");
    const choices = box ? shown(box.querySelector("[data-list-rows]")).map(words).filter(Boolean) : [];
    setText(line, choices.join(" · "));
    line.hidden = !choices.length;
  };
  const open = (panel, row, opened) => {
    row.querySelector("[data-question-editor]").hidden = !opened;
    row.querySelector("[data-question-edit]").setAttribute("aria-expanded", String(opened));
    const choices = row.querySelector("[data-list-rows]");
    if (!opened) sum(panel, row);
    // Each choice's menu is drawn with its own place only.
    else if (choices) number(panel, choices);
  };
  // A tick box can't be mandatory: the line under the box says which rule holds. The
  // box itself follows data-enabled-when.
  const noteKind = (row) => {
    const tick = row.querySelector("[data-question-kind][value=tick]")?.checked;
    if (tick === undefined) return;
    row.querySelector("[data-question-must-note]").toggleAttribute("data-unsaid", tick);
    row.querySelector("[data-question-tick-note]").toggleAttribute("data-unsaid", !tick);
  };
  // A new question in which nothing was typed or chosen: the server passes it over.
  const blank = (row) => isNew(row) && [...row.querySelectorAll("[data-question-editor] [name]")]
    .every((field) => (field.matches("[type=radio], [type=checkbox]")
      ? field.checked === field.defaultChecked
      : field instanceof HTMLSelectElement ? field.selectedOptions[0].defaultSelected
        : field.type === "hidden" || !field.value.trim()));

  // ---- Adding ----------------------------------------------------------------
  // A copy of the spare row under the next free number, taken before it is used.
  const copyOf = (spare) => {
    const from = `q${spare.dataset.question}-`;
    const key = String(Math.max(...[...spare.parentElement.children].map(keyOf)) + 1);
    const copy = spare.cloneNode(true);
    copy.dataset.question = key;
    copy.querySelector("[name=question]").value = key;
    copy.querySelectorAll("*").forEach((node) => {
      ["name", "id", "for", "aria-describedby", "aria-controls", "aria-labelledby",
        "data-enabled-when", "data-show-when"].forEach((name) => {
        const value = node.getAttribute(name);
        if (value?.includes(from)) node.setAttribute(name, value.replaceAll(from, `q${key}-`));
      });
    });
    return copy;
  };
  const addQuestion = (panel) => {
    const list = panel.querySelector(".question-rows");
    // One that is still blank is the one to fill in.
    let row = shown(list).find(blank);
    if (!row) {
      const spare = [...list.children].filter((other) => other.hidden && isNew(other));
      row = spare[0];
      const next = spare.length === 1 && copyOf(row);
      row.hidden = false;
      if (next) {
        list.append(next);
        window.ParishRegions.enhance(next);
      }
      number(panel, row.querySelector("[data-list-rows]"));
      number(panel, list);
      say(panel, panel.dataset.saidAdded);
      tell(panel);
    }
    open(panel, row, true);
    own(row, "words").focus();
  };
  const addChoice = (panel, button) => {
    const list = button.closest("[data-question-choice-box]").querySelector("[data-list-rows]");
    const row = [...list.children].find((other) => other.hidden && isNew(other));
    row.hidden = false;
    settleChoices(panel, list);
    say(panel, panel.dataset.saidChoice);
    own(row, "words").focus();
  };
  const settleChoices = (panel, list) => {
    number(panel, list);
    const full = shown(list).length >= Number(panel.dataset.most)
      || ![...list.children].some((row) => row.hidden && isNew(row));
    list.parentElement.querySelector("[data-choice-add]").setAttribute("aria-disabled", String(full));
  };

  // ---- Deleting --------------------------------------------------------------
  const clear = (row) => row.querySelectorAll("[aria-invalid=true]")
    .forEach((field) => window.ParishFields.clear(field));
  // Hidden new rows wait behind the others, in the order they were drawn: a list whose
  // new rows were all taken away again is as saved.
  const restock = (list) => [...list.children].filter((row) => row.hidden && isNew(row))
    .sort((one, two) => keyOf(one) - keyOf(two))
    .forEach((row) => list.append(row));
  // A new row as it was drawn, for the next one added. A question's choices too, of
  // which it shows as many as it needs.
  const reset = (panel, row) => {
    row.querySelectorAll("[name]").forEach((field) => {
      if (field.matches("[type=radio], [type=checkbox]")) field.checked = field.defaultChecked;
      else if (field instanceof HTMLSelectElement) {
        [...field.options].forEach((option) => { option.selected = option.defaultSelected; });
      } else if (field.type !== "hidden") field.value = field.defaultValue;
    });
    if (!isQuestion(row)) return;
    const choices = row.querySelector("[data-list-rows]");
    [...choices.children].forEach((choice) => { choice.hidden = true; });
    restock(choices);
    [...choices.children].slice(0, Number(panel.dataset.fewest))
      .forEach((choice) => { choice.hidden = false; });
    settleChoices(panel, choices);
    noteKind(row);
    open(panel, row, false);
  };
  // A deleted row leaves the list at once, and the review names it before the save. A
  // saved one is still sent, hidden and marked, so that the server tells a deletion from
  // a list that isn't complete. Focus goes to the row that takes the place, or to the
  // one before it, or to the button that adds one.
  const remove = (panel, row) => {
    const list = row.parentElement;
    const rows = shown(list);
    const at = rows.indexOf(row);
    const beside = rows[at + 1] || rows[at - 1];
    const said = isNew(row) ? panel.dataset.saidGone : panel.dataset.saidDeleted;
    const name = nameOf(panel, row);
    clear(row);
    row.hidden = true;
    if (isNew(row)) {
      reset(panel, row);
      restock(list);
    } else {
      own(row, "drop").checked = true;
      if (isQuestion(row)) row.querySelector("[data-question-editor]").disabled = true;
    }
    if (isQuestion(row)) number(panel, list);
    else settleChoices(panel, list);
    say(panel, fill(said, {name}));
    tell(panel);
    const add = isQuestion(row) ? panel.querySelector("[data-question-add]")
      : list.parentElement.querySelector("[data-choice-add]");
    (beside ? own(beside, "delete") : add).focus();
  };

  // ---- Moving ----------------------------------------------------------------
  const moved = (panel, row) => {
    const list = row.parentElement;
    number(panel, list);
    const rows = shown(list);
    say(panel, fill(panel.dataset.saidMoved,
      {name: nameOf(panel, row), position: rows.indexOf(row) + 1, count: rows.length}));
    tell(panel);
  };

  const panelOf = (event) => event.target instanceof Element && event.target.closest(PANEL);
  document.addEventListener("change", (event) => {
    const panel = panelOf(event);
    const menu = event.target;
    if (!panel) return;
    if (menu.matches("[data-question-kind]")) noteKind(menu.closest("[data-question]"));
    if (!menu.matches("[data-list-position]")) return;
    const row = menu.closest("[data-list-row]");
    const others = shown(row.parentElement).filter((other) => other !== row);
    const last = others[others.length - 1];
    window.ParishKitReorder.move(row, others[menu.selectedIndex] || last?.nextElementSibling || null);
    moved(panel, row);
    row.scrollIntoView({block: "nearest", behavior: "instant"});
  });
  document.addEventListener("parishkit:reorder", (event) => {
    const panel = panelOf(event);
    if (panel && event.target.matches("[data-list-row]")) moved(panel, event.target);
  });
  document.addEventListener("input", (event) => {
    const panel = panelOf(event);
    if (panel && event.target.matches("[data-list-words]")) {
      number(panel, event.target.closest("[data-list-row]").parentElement);
    }
  });
  // A question is one line: Enter would add a line that the save takes out.
  document.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.isComposing && panelOf(event)
      && event.target.matches("textarea[data-list-words]")) event.preventDefault();
  });
  document.addEventListener("click", (event) => {
    const panel = panelOf(event);
    const button = panel && event.target.closest("button");
    if (!button || button.getAttribute("aria-disabled") === "true") return;
    const row = button.closest("[data-list-row]");
    if (button.matches("[data-question-add]")) addQuestion(panel);
    else if (button.matches("[data-choice-add]")) addChoice(panel, button);
    else if (button.matches("[data-list-delete]")) {
      // The next row is under the pointer now: a double click deletes one.
      if (event.detail < 2) remove(panel, row);
    }
    else if (button.matches("[data-question-edit]")) {
      open(panel, row, button.getAttribute("aria-expanded") !== "true");
    }
  });
  // A refused Save: the questions to correct open, and a place that is still to be
  // filled in shows, so the summary's links reach them.
  document.addEventListener("review-refused", (event) => {
    const form = event.target;
    const panel = form instanceof Element && form.querySelector(PANEL);
    if (!panel) return;
    say(panel, "");
    panel.querySelectorAll("[data-question]").forEach((row) => {
      if (!row.querySelector("[data-question-editor] [aria-invalid=true]")) return;
      const list = row.querySelector("[data-list-rows]");
      [...(list?.children || [])].forEach((choice) => {
        if (isNew(choice) && own(choice, "words").matches("[aria-invalid=true]")) choice.hidden = false;
      });
      if (list) settleChoices(panel, list);
      open(panel, row, true);
    });
  }, true);
})();
