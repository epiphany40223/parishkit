"use strict";

// The help centre's search and its topics' audience filter (#2614;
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
  // The topics' panels, which the filter chooses among, and its radios (none
  // for a reader with one audience's topics).
  const panels = results.querySelector("[data-help-audiences]");
  const radios = [...results.querySelectorAll("input[name=help-show]")];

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
    // the topics' panels' under the filter. So the page gets no shorter, and
    // neither the controls nor what follows the topics moves. The height
    // kept is the fractional one: offsetHeight rounds, so the page could
    // lose up to half a pixel and what follows would move by one.
    const height = (element) => `${element.getBoundingClientRect().height}px`;
    results.style.minHeight = "";
    if (panels) panels.style.minHeight = "";
    for (const element of [...items, ...groups]) element.hidden = false;
    if (wanted.length) results.style.minHeight = height(results);
    else if (audience) panels.style.minHeight = height(panels);

    const found = items.filter(({ dataset: { helpWords } }) =>
      wanted.every((words) => words.some((word) => helpWords.includes(` ${word}`))),
    );
    const kept = found.filter((item) => {
      const panel = item.closest("[data-help-audience]");
      return !audience || !panel || panel.dataset.helpAudience === audience;
    });
    for (const item of items) item.hidden = !kept.includes(item);
    for (const group of groups) {
      // The filter's own section stays while the search finds any topic, so
      // the filter never hides itself.
      const shown = "helpFiltered" in group.dataset ? found : kept;
      group.hidden = !shown.some((item) => group.contains(item));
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
  // A glossary term's link to one the search hides ends the search first.
  results.addEventListener("click", (event) => {
    const link = event.target.closest("a[href^='#']");
    const target = link && document.getElementById(link.hash.slice(1));
    if (!target?.closest("[hidden]")) return;
    field.value = "";
    update();
  });
})();
