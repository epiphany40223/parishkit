"use strict";

// Create the campaign's Check this file (#4465; campaign-setup-choice.html). A file
// that can be used opens its own page and then fills in the campaign's form anew, so
// what was typed into that form is lost. While it holds typing, the shared
// confirmation dialog asks first (#campaign-file-discard, campaign-create.html), as
// the links out of a form that was filled in from the file do (data-discard-form,
// ui-v1.js). Discard and check sends the file as before; Stay changes nothing. A file
// that is refused loses nothing either way.
(() => {
  const dialog = document.getElementById("campaign-file-discard");
  if (!dialog) return;

  // Whether a control differs from what the page drew. How to start is no typing, nor
  // is the Basic panel, which only drives the Advanced fields, or a zone that the page
  // script chose (data-saved-value).
  const changed = (node) => {
    if (!node.name || node.name === "start" || node.type === "hidden"
      || node.closest("[data-not-a-change]")) return false;
    if (node.type === "checkbox" || node.type === "radio") return node.checked !== node.defaultChecked;
    if (node instanceof HTMLSelectElement) {
      const options = [...node.options];
      const drawn = options.filter((option) => option.defaultSelected);
      // A single select drawn with nothing selected shows its first option.
      if (!node.multiple && !drawn.length) drawn.push(...options.slice(0, 1));
      const saved = node.dataset.savedValue;
      return options.some((option) => option.selected
        !== (saved === undefined ? drawn.includes(option) : option.value === saved));
    }
    if (!(node instanceof HTMLInputElement || node instanceof HTMLTextAreaElement)) return false;
    return node.value.trim() !== node.defaultValue.trim();
  };

  let opener = null; // the button that asked
  let agreed = false; // the next submission was answered Discard and check
  // At the window, on the way down: ui-v1.js sends the file in place from the document
  // on the way down, so a listener there would come after it.
  window.addEventListener("submit", (event) => {
    if (event.target.id !== "campaign-setup-form") return;
    const answered = agreed;
    agreed = false;
    const typed = document.getElementById("settings-form");
    // Without the shared dialog's script the file is checked unasked.
    if (answered || !window.ParishConfirm || !typed || ![...typed.elements].some(changed)) return;
    event.preventDefault();
    opener = event.submitter || event.target.querySelector("[type=submit]");
    window.ParishConfirm.wire(dialog);
    dialog.showModal();
    // The safe choice takes focus first.
    dialog.querySelector("[data-confirm-cancel]").focus();
  }, true);
  dialog.querySelector("[data-confirm-accept]").addEventListener("click", () => {
    dialog.close();
    agreed = true;
    opener.form.requestSubmit(opener);
    agreed = false;
  });
  dialog.addEventListener("close", () => opener?.focus());
})();
