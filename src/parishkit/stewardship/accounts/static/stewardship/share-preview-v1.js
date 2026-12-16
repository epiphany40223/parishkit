// What Families will see, on Share options (#2995; share-preview.html): the
// options as a Family reads them, drawn from the table's rows as they stand,
// saved or not. It only reads the form, which share-options-v1.js edits and
// ui-v1.js checks, and it writes every label as text, never as HTML.
(() => {
  const preview = document.querySelector("[data-share-preview]");
  if (!preview) return;
  const words = JSON.parse(preview.dataset.words); // household -> word -> value
  const seen = preview.querySelector(".share-seen");
  const list = seen.querySelector("ul");
  const none = seen.querySelector("[data-share-seen-none]");
  const template = (name) => preview.querySelector(`template[data-share-seen-${name}]`);
  const option = template("option"), unfinished = template("unfinished");
  let household = "many", drawn = null;

  // The kept rows with a full label, in order. A label the page refuses has
  // no text here: a Family could never read it, so its braces are not shown
  // as if one would. The field's own check decides (ui-v1.js), so the panel
  // and the mark at the field always agree.
  const read = () => {
    const rows = [...document.querySelectorAll("form[data-share-editor] [data-share-row]:not([hidden])")];
    const part = (row, name) => row.querySelector(`[name$="-${name}"]`);
    return rows.filter((row) => !part(row, "DELETE").checked).map((row, index) => {
      const label = part(row, "label"), text = label.value.trim();
      return {
        number: index + 1,
        blank: !text,
        text: label.validity.valid ? text.replace(/\{\{\s*([a-z_]+)\s*\}\}/g,
          (whole, word) => words[household][word] ?? whole) : null,
        details: part(row, "free_text").checked,
      };
    }).filter((row) => !row.blank);
  };
  const build = ({number, text, details}) => {
    const item = (text === null ? unfinished : option).content.cloneNode(true);
    const write = (name, value) => item.querySelectorAll(`[data-share-seen-${name}]`)
      .forEach((node) => { node.textContent = value; });
    if (text === null) write("number", number);
    else {
      write("label", text);
      if (!details) item.querySelector("[data-share-seen-details]").remove();
    }
    return item;
  };

  // Drawn again only when something a Family would see changed. The page must
  // not get shorter than what is in view, or the browser would scroll it and
  // move the field being typed in (UI-R-011): the panel keeps as much of its
  // old height as that takes, until the next change.
  const draw = () => {
    const rows = read(), key = JSON.stringify(rows);
    if (key === drawn) return;
    drawn = key;
    const below = document.documentElement.scrollHeight - window.innerHeight - window.scrollY;
    const spare = Math.max(0, Math.floor(below));
    const body = seen.parentElement, old = body.getBoundingClientRect().height;
    body.style.minHeight = `${old}px`;
    list.replaceChildren(...rows.map(build));
    none.hidden = rows.length > 0;
    // The room left over: the body is padded alike above and below.
    const outer = body.getBoundingClientRect(), inner = seen.getBoundingClientRect();
    const over = (outer.bottom - inner.bottom) - (inner.top - outer.top);
    body.style.minHeight = over > spare ? `${old - spare}px` : "";
  };

  // Once a frame, after the page's other listeners have moved the rows and
  // checked the labels.
  let waiting = false;
  const later = () => {
    if (waiting) return;
    waiting = true;
    requestAnimationFrame(() => { waiting = false; draw(); });
  };
  ["input", "change", "parishkit:reorder", "parishkit:swap"].forEach((name) =>
    document.addEventListener(name, later));
  window.addEventListener("pageshow", later);

  const choices = [...preview.querySelectorAll("[data-share-household]")];
  choices.forEach((choice) => choice.addEventListener("click", () => {
    household = choice.dataset.shareHousehold;
    choices.forEach((other) => other.setAttribute("aria-pressed", String(other === choice)));
    draw();
  }));
  draw();
})();
