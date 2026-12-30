// The content editor's Link dialog (#3268; components/link-dialog.html): where
// a link goes (a web or email address, a hosted file, the parish's own giving
// page or website, or in an email the sign-in page, #4400), and the words or
// the image's description that name it. A button (#3357) is asked about in the
// same dialog. Admin portal spec, "The content editor".
//
// ParishLinkDialog.open(about, finish) opens it. ``about`` is {href, words,
// alt}: the link's address as it is stored, "" for a new one; the words it is
// on, null to ask for them; and the description of the image it is on, null
// for words. For a button it is {href, button}: ``button`` is {words, old},
// the words its field starts with and whether the button is there already.
// ``finish`` is called once, after the dialog has closed, with
// {href, words, alt}, {remove: true}, or null for Cancel.
//
// The dialog never touches the text: content-editor-v1.js does that. What an
// address may be is checked here for the reader's sake; the server's
// sanitizer (web/content.py) decides what is stored.
(() => {
  "use strict";

  const template = document.querySelector("form template[data-link-dialog]");
  const form = template?.closest("form");
  if (!form) return;
  const words = template.dataset;
  // A text that differs for a button.
  const own = (key) => (state.about.button
    && words[`button${key[0].toUpperCase()}${key.slice(1)}`]) || words[key];
  const fill = (text, values) => text.replace(/\{(\w+)\}/g, (all, key) => values[key] ?? all);
  // The parish's and the site's own addresses, stored as placeholders so that
  // a link follows Parish settings, and the site if it moves.
  const OWN = {giving: "{{ online_giving_url }}", website: "{{ parish_website }}",
    signin: "{{ generic_family_url }}"};
  const FILE = /^\{\{ *file\.([a-z0-9-]+) *\}\}$/;
  const MAIL = /^[\w.+'-]+@[a-z0-9-]+(\.[a-z0-9-]+)+$/i;

  let dialog = null;
  let find = null;
  // The open dialog: {about, finish, kind, kept (what its address field showed
  // at first, which may stay though it could not be typed), targets (null
  // until read), url (the chosen file's link, which a rename never changes),
  // unread, lost, gone, busy, answer}. A late answer to an earlier one is told
  // by the object.
  let state = null;

  const say = (node, text) => { if (node.textContent !== text) node.textContent = text; };
  const kinds = () => [...dialog.querySelectorAll("[name=link-dialog-kind]")];
  const typed = (name) => find(name).value.replace(/\s+/g, " ").trim();
  const asked = () => (state.about.alt !== null ? "alt" : state.about.words === null ? "words" : "");
  const file = () => state.targets?.files.find(({url}) => url === state.url) || null;

  // ------------------------------------------------------------ the address
  // Each check answers {href}, or {refused} in words.
  const mail = (value) => {
    const address = value.replace(/^mailto:/i, "");
    return MAIL.test(address) ? {href: `mailto:${address}`} : {refused: words.badMail};
  };
  const web = (value) => {
    if (/^mailto:/i.test(value)) return mail(value);
    if (/^tel:\+?[\d().\- ]{3,}$/i.test(value)) {
      return {href: `tel:${value.slice(4).replace(/ /g, "")}`};
    }
    if (/\{\{|\}\}/.test(value)) return {refused: words.placeholder};
    if (MAIL.test(value)) return {refused: words.isMail};
    // A name and a port ("example.org:8080") is an address, not a scheme.
    const scheme = /^[a-z][a-z0-9+.-]*:(?!\d+([/?#]|$))/i.exec(value)?.[0].toLowerCase();
    if (scheme && scheme !== "http:" && scheme !== "https:") {
      return {refused: scheme.length > 12 ? words.badWeb : fill(own("badScheme"), {scheme})};
    }
    const whole = scheme ? scheme + value.slice(scheme.length) : `https://${value}`;
    // What could end the address early in an email or its plain text.
    const href = whole.replace(/[\s"<>`{}\\|^]/g, encodeURIComponent);
    let url = null;
    try { url = new URL(href); } catch { /* refused below */ }
    // A number such as 3.5 or 10:30 would be read as a computer's address.
    const number = url && /^[\d.]+$/.test(url.hostname) && !href.includes(url.hostname);
    return /^https?:\/\/[^/?#]/.test(href) && href.length <= 2048 && url && !url.username
      && !url.password && !number && /^[\w-]+(\.[\w-]+)+\.?$/.test(url.hostname)
      ? {href} : {refused: words.badWeb};
  };
  const address = () => {
    const {kind, kept} = state;
    if (OWN[kind]) return {href: OWN[kind]};
    if (kind === "file") return {href: `{{ file.${file().slug} }}`};
    const value = typed(kind);
    if (kept?.kind === kind && value === kept.value) return {href: state.about.href};
    return kind === "mail" ? mail(value) : web(value);
  };
  // What a stored address is shown as: {kind, value}.
  const shown = (href) => {
    const parish = Object.keys(OWN).find((kind) => (
      OWN[kind].replace(/ /g, "") === href.replace(/ /g, "")));
    const offers = (kind) => kinds().some(({value}) => value === kind);
    if (parish && offers(parish)) return {kind: parish};
    const slug = FILE.exec(href)?.[1];
    if (slug && offers("file")) return {kind: "file", slug};
    if (/^mailto:/i.test(href)) return {kind: "mail", value: href.slice(7).trim()};
    return {kind: "web", value: href.replace(/\s+/g, " ").trim()};
  };

  // ------------------------------------------------------------ what it shows
  const refuse = (name, text) => {
    say(find(`${name}-error`), text);
    if (text) find(name).setAttribute("aria-invalid", "true");
    else find(name).removeAttribute("aria-invalid");
  };
  const show = () => {
    const {kind, targets} = state;
    kinds().forEach((radio) => { radio.checked = radio.value === kind; });
    dialog.querySelectorAll("[data-link-part]").forEach((part) => {
      part.classList.toggle("is-chosen", part.dataset.linkPart === kind);
    });
    const need = asked();
    let why = "";
    if (need && !typed(need)) why = need === "alt" ? words.needAlt : own("needWords");
    else if (kind === "web" && !typed("web")) why = words.needWeb;
    else if (kind === "mail" && !typed("mail")) why = words.needMail;
    else if (kind === "file" && !file()) {
      why = state.unread ? words.unreadWhy : !targets ? words.loading
        : state.lost ? words.lost : state.gone ? own("gone") : words.needFile;
    }
    say(find("why"), why);
    if (why) find("accept").setAttribute("aria-disabled", "true");
    else find("accept").removeAttribute("aria-disabled");
  };
  // The files, and where the parish's own addresses go now.
  const draw = () => {
    const {targets, unread} = state;
    const part = (kind, text) => {
      const node = dialog.querySelector(`[data-link-part="${kind}"]`);
      if (node) say(node, text);
    };
    part("giving", !targets ? words.givingUnknown
      : fill(own(targets.giving ? "givingSet" : "givingUnset"),
        {address: targets.giving || targets.website}));
    part("website", !targets ? words.websiteUnknown
      : fill(own("websiteSet"), {address: targets.website}));
    const list = find("file");
    if (!list) return;
    const files = targets?.files || [];
    const first = new Option(unread ? words.unread : !targets ? words.loading
      : files.length ? words.choose : words.none, "");
    // Two files of one name are told apart by their placeholder names.
    const twin = (row) => files.some((other) => (
      other !== row && other.name === row.name && other.type === row.type));
    list.replaceChildren(first, ...files.map((row) => (
      new Option(fill(twin(row) ? words.twin : words.file, row), row.url))));
    list.value = file() ? state.url : "";
  };

  const read = async () => {
    try {
      const response = await fetch(words.targetsUrl, {credentials: "same-origin",
        cache: "no-store", headers: {"Accept": "application/json"}});
      const data = response.ok && await response.json();
      return Array.isArray(data?.files) ? data : null;
    } catch {
      return null;
    }
  };
  const load = async (mine, slug) => {
    const data = await read();
    if (state !== mine || state.targets) return;
    if (data) {
      state.targets = data;
      if (slug && !state.url) {
        state.url = data.files.find((row) => row.slug === slug)?.url || null;
        state.gone = !state.url;
      }
    } else state.unread = true;
    draw();
    show();
  };

  // Add link: the address is checked, and a file is looked for once more,
  // since someone may have deleted or renamed it meanwhile. When that can't be
  // read the choice stands, and the save checks it.
  const accept = async () => {
    const mine = state;
    if (find("accept").getAttribute("aria-disabled") === "true" || mine.busy) return;
    const need = asked();
    const name = need && typed(need);
    const theirs = need === "alt" ? /\{\{\s*family_(url|code)\s*\}\}/
      : /\{\{\s*family_url\s*\}\}/;
    if (need && theirs.test(name)) {
      refuse(need, need === "alt" ? words.ownAlt : words.ownWords);
      find(need).focus();
      return;
    }
    if (mine.kind === "file") {
      mine.busy = true;
      find("accept").setAttribute("aria-busy", "true");
      const data = await read();
      mine.busy = false;
      find("accept").removeAttribute("aria-busy");
      if (state !== mine) return;
      if (data) {
        state.targets = data;
        state.lost = !file();
        draw();
        show();
        if (state.lost) return;
      }
    }
    const {href, refused} = address();
    if (refused) {
      refuse(state.kind, refused);
      find(state.kind).focus();
      return;
    }
    state.answer = {href, words: need === "words" ? name : undefined,
      alt: need === "alt" ? name : undefined};
    leave();
  };
  // Close it and give the answer at once, for Cancel and Escape too: the
  // browser's close event comes a moment later, and until then the text has no
  // caret for a tool chosen in between.
  const leave = () => {
    if (dialog.open) dialog.close();
    if (!state) return;
    const {finish, answer} = state;
    state = null;
    finish(answer || null);
  };

  const build = () => {
    dialog = document.importNode(template.content, true).querySelector("dialog");
    const parts = new Map();
    find = (name) => {
      if (!parts.has(name)) parts.set(name, dialog.querySelector(`[data-link-${name}]`));
      return parts.get(name);
    };
    form.after(dialog);
    // The shared dialogs' Tab wrap and Cancel (ui-v1.js).
    window.ParishConfirm.wire(dialog);
    kinds().forEach((radio) => radio.addEventListener("change", () => {
      state.kind = radio.value;
      show();
    }));
    ["words", "alt", "web", "mail"].forEach((name) => {
      find(name).addEventListener("input", () => {
        refuse(name, "");
        show();
      });
      find(name).addEventListener("keydown", (event) => {
        if (event.key !== "Enter" || event.isComposing || event.keyCode === 229) return;
        event.preventDefault();
        accept();
      });
    });
    find("file")?.addEventListener("change", () => {
      state.url = find("file").value || null;
      state.lost = false;
      show();
    });
    find("accept").addEventListener("click", accept);
    find("remove").addEventListener("click", () => {
      state.answer = {remove: true};
      leave();
    });
    dialog.querySelector("[data-confirm-cancel]").addEventListener("click", leave);
    dialog.addEventListener("cancel", (event) => {
      event.preventDefault();
      leave();
    });
    // Late, it may come when the dialog is open again for another link.
    dialog.addEventListener("close", () => { if (!dialog.open) leave(); });
  };

  const open = ({words: chosen = null, alt = null, href, button = null}, finish) => {
    if (!dialog) build();
    leave();
    const about = {href, words: chosen, alt, button};
    state = {about, finish, kind: "web", kept: null, targets: null, url: null, unread: false,
      lost: false, gone: false, busy: false, answer: null};
    ["words", "alt", "web", "mail"].forEach((name) => {
      find(name).value = "";
      refuse(name, "");
    });
    const old = href ? shown(href) : null;
    const given = chosen || button?.words || "";
    if (old) {
      state.kind = old.kind;
      if (old.value !== undefined) {
        state.kept = old;
        find(old.kind).value = old.value;
      }
    } else if (/^(https?:\/\/|www\.)\S+$/i.test(given) && web(given).href) {
      // Words that are an address themselves most likely lead there.
      find("web").value = given;
    } else if (MAIL.test(given)) {
      state.kind = "mail";
      find("mail").value = given;
    }
    find("alt").value = alt || "";
    if (button) find("words").value = button.words;
    say(find("chosen"), chosen || "");
    const part = alt !== null ? "image" : chosen === null ? "words" : "chosen";
    dialog.querySelectorAll("[data-link-on]").forEach((node) => {
      node.hidden = node.dataset.linkOn !== part;
    });
    dialog.querySelectorAll("[data-link-for]").forEach((node) => {
      node.hidden = node.dataset.linkFor !== (button ? "button" : "link");
    });
    // A button made from a link's words starts with its address.
    const change = button ? button.old : Boolean(old);
    say(dialog.querySelector("h2"), own(change ? "changeTitle" : "addTitle"));
    say(find("accept"), own(change ? "changeAccept" : "addAccept"));
    find("remove").hidden = !change;
    draw();
    show();
    dialog.showModal();
    dialog.querySelector(".dialog-body").scrollTop = 0;
    // Where there is something to type first; else the choice itself.
    const first = part === "words" ? find("words") : part === "image" && !old ? find("alt")
      : OWN[state.kind] || state.kind === "file" ? kinds().find(({checked}) => checked)
        : find(state.kind);
    first.focus();
    first.select?.();
    load(state, old?.slug);
  };

  window.ParishLinkDialog = Object.freeze({open});
})();
