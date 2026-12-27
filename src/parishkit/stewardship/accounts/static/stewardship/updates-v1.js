// The Updates page's window of hours (#3214): the line under From and To says
// how long it is, or refuses one under an hour, as the server does
// (update_policy.SHORTEST). Loaded after ui-v1.js, which reads the typed times
// (ParishTimeEntry), fills the saved ones in the browser's zone, and holds Save
// with a field's data-client-error. To is then marked in error and described by
// the line (UI-R-015).
(() => {
  "use strict";
  const DAY = 24 * 60;
  const SHORTEST = 60;
  const fill = (text, values) => text.replace(/\{(\w+)\}/g, (whole, name) => values[name] ?? whole);
  // Mark To as refused by the line, or take that mark away. A mark for the
  // server's own refusal is left alone.
  const mark = (end, line, refused) => {
    const own = end.dataset.fieldError === "client";
    if (refused === own || (refused && end.hasAttribute("data-field-error"))) return;
    if (refused) end.dataset.fieldError = "client";
    else delete end.dataset.fieldError;
    end.setAttribute("aria-invalid", String(refused));
    const others = (end.getAttribute("aria-describedby") || "").split(/\s+/)
      .filter((id) => id && id !== line.id);
    end.setAttribute("aria-describedby", (refused ? [...others, line.id] : others).join(" "));
  };
  // Say the form's window; both times must be readable, each field says itself
  // what is wrong with it. ``form`` is the present one, as an applied save
  // redraws it.
  const say = (form) => {
    const line = form?.querySelector("[data-updates-window]");
    if (!line) return;
    const {parseTime, timeReading} = window.ParishTimeEntry;
    const end = form.elements.end;
    const [from, to] = [form.elements.start, end].map((field) => parseTime(field.value).value);
    end.removeAttribute("data-client-error");
    line.classList.remove("is-error");
    line.textContent = "";
    if (!from || !to) {
      mark(end, line, false);
      return;
    }
    const words = line.dataset;
    const minutes = (value) => value.hour * 60 + value.minute;
    const length = (minutes(to) - minutes(from) + DAY) % DAY;
    mark(end, line, length > 0 && length < SHORTEST);
    if (!length) {
      line.textContent = words.wholeDay;
      return;
    }
    if (length < SHORTEST) {
      line.textContent = words.tooShort;
      line.classList.add("is-error");
      end.setAttribute("data-client-error", words.tooShort);
      return;
    }
    const [hours, rest] = [Math.floor(length / 60), length % 60];
    line.textContent = fill(minutes(to) < minutes(from) ? words.nextDay : words.sameDay, {
      start: timeReading(from),
      end: timeReading(to),
      length: rest ? fill(words.hoursMinutes, {hours, minutes: rest})
        : hours === 1 ? words.oneHour : fill(words.hours, {hours}),
    });
  };
  const own = () => document.getElementById("updates-form");
  // Before the form's own gate reads the fields (the capture phase).
  document.addEventListener("input", (event) => {
    if (event.target.form === own()) say(own());
  }, true);
  // Said again at the two times themselves, since ui-v1.js clears a field's mark
  // there on every edit, before the gate reads it.
  const again = (event) => say(event.target.form);
  const start = () => {
    const form = own();
    ["start", "end"].forEach((name) => ["input", "change"].forEach((type) =>
      form?.elements[name].addEventListener(type, again)));
    say(form);
  };
  ["parishkit:swap", "pageshow"].forEach((type) => window.addEventListener(type, start));
  start();
})();
