"use strict";

// The help centre's search and its audience filter (#2614, #3196;
// help-centre.html). Both filter what the page already holds, so nothing is
// sent and nothing a role may not read is found; neither is kept beyond the
// page. Every word typed, or its singular or plural, must start a word of the
// item: its title, its summary, its text or a heading over it
// (data-help-words, help/centre.py's search_words, which splits and folds
// words as terms() does here).
(() => {
  const field = document.querySelector("[data-help-search]");
  const results = document.querySelector("[data-help-results]");
  const status = document.querySelector("[data-help-status]");
  if (!field || !results || !status) return;
  const items = [...results.querySelectorAll("[data-help-item]")];
  const groups = [...results.querySelectorAll("[data-help-group]")];
  // The Questions and Page help parts' panels, which the filter chooses
  // among, and its radios beside the search (none for a reader whose
  // questions and page topics are all of one audience).
  const panels = [...results.querySelectorAll("[data-help-audiences]")];
  const radios = [...document.querySelectorAll("input[name=help-show]")];

  // A word as typed, then its other number: reminders and reminder, families
  // and family, addresses and address.
  const forms = (word) => {
    if (word.length < 4) return [word];
    if (word.endsWith("ies")) return [word, `${word.slice(0, -3)}y`, word.slice(0, -1)];
    if (/[^aeiou]y$/.test(word)) return [word, `${word.slice(0, -1)}ies`];
    if (/(?:ss|x|z|ch|sh)es$/.test(word)) return [word, word.slice(0, -2)];
    return /[^s]s$/.test(word) ? [word, word.slice(0, -1)] : [word];
  };

  const terms = (text) =>
    (text.normalize("NFKD").replace(/\p{M}/gu, "").toLowerCase().match(/[\p{L}\p{N}]+/gu) || []).map(forms);

  const message = (count) => {
    if (count === 0) return status.dataset.none;
    return count === 1 ? status.dataset.one : status.dataset.many.replace("{n}", count);
  };

  const update = () => {
    const wanted = terms(field.value);
    const audience = radios.find((radio) => radio.checked)?.value || "";
    // What is hidden leaves its height: the whole results' during a search,
    // each filtered part's panels' under the filter. So the page gets no
    // shorter, and neither the controls nor what follows a part moves. The
    // height kept is the fractional one: offsetHeight rounds, so the page
    // could lose up to half a pixel and what follows would move by one.
    const height = (element) => `${element.getBoundingClientRect().height}px`;
    results.style.minHeight = "";
    for (const panel of panels) panel.style.minHeight = "";
    for (const element of [...items, ...groups]) element.hidden = false;
    if (wanted.length) results.style.minHeight = height(results);
    else if (audience) for (const panel of panels) panel.style.minHeight = height(panel);

    const found = items.filter(({ dataset: { helpWords } }) =>
      wanted.every((words) => words.some((word) => helpWords.includes(` ${word}`))),
    );
    const kept = found.filter((item) => {
      const panel = item.closest("[data-help-audience]");
      return !audience || !panel || panel.dataset.helpAudience === audience;
    });
    for (const item of items) item.hidden = !kept.includes(item);
    for (const group of groups) {
      // A filtered part stays while the search finds any of its items, so
      // choosing the other audience shows them where they were.
      const shown = "helpFiltered" in group.dataset ? found : kept;
      group.hidden = !shown.some((item) => group.contains(item));
    }
    // A filtered part whose panels the choice all hides says so in a line,
    // inside the height it keeps, rather than showing a heading over
    // nothing.
    for (const panel of panels) {
      const audiences = [...panel.querySelectorAll(":scope > [data-help-audience]")];
      panel.querySelector("[data-help-none]").hidden =
        !audience || audiences.some((part) => !part.hidden);
    }
    // Unchanged words are not set again, so they are not announced again.
    const words = wanted.length ? message(kept.length) : "";
    if (status.textContent !== words) status.textContent = words;
  };

  field.addEventListener("input", update);
  for (const radio of radios) radio.addEventListener("change", update);
  // The heights kept are those of this width.
  window.addEventListener("resize", update);
  // A browser that restores the field's text (Back, a reload) searches again.
  window.addEventListener("pageshow", update);
  // A link to what the search hides, a glossary term's to another term or
  // one of the line of links over the search to a part, ends the search
  // first.
  document.addEventListener("click", (event) => {
    const link = event.target.closest("a[href^='#']");
    const target = link && document.getElementById(link.hash.slice(1));
    if (!target?.closest("[hidden]")) return;
    field.value = "";
    update();
  });
})();
