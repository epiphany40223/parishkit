// The content editor's Insert image dialog (#3268;
// components/image-dialog.html): choose an image from Hosted files or upload
// one there, describe it or say it is only decoration, and say how wide it is.
// Admin portal spec, "The content editor".
//
// ParishImageDialog.open(image, finish) opens it. ``image`` is the image to
// change ({slug, url, alt, width}; alt null where it has none, width 0 where
// none is written), or null to insert one. ``finish`` is called once, after
// the dialog has closed, with what was chosen ({slug, url, alt, width,
// height}), {remove: true}, or null for Cancel; its second argument is "kept"
// when an upload was made here, which Hosted files then keeps, "sending" when
// one was still on its way, and "" otherwise.
//
// The dialog never touches the text: content-editor-v1.js does that.
(() => {
  "use strict";

  const template = document.querySelector("form template[data-image-dialog]");
  const form = template?.closest("form");
  if (!form) return;
  const words = template.dataset;
  const fill = (text, values) => text.replace(/\{(\w+)\}/g, (all, key) => values[key] ?? all);
  const number = (value) => value.toLocaleString(document.documentElement.lang || undefined);

  let dialog = null;
  let find = null;
  let sight = null;
  // The open dialog: {old, finish, images (null until read), url (the chosen
  // image's link, which a rename never changes), size (the size asked for),
  // sized (whether it was asked for here), lost, full, unread, uploading, added,
  // busy, answer, opened (when), clicked (whether a click of its own has come)}.
  // A late answer to an earlier one is told by the object.
  let state = null;

  const chosen = () => state.images?.find(({url}) => url === state.url) || null;
  const sizes = () => [...dialog.querySelectorAll("[name=image-dialog-size]")];
  const widthOf = (radio) => Number(radio.dataset.width);
  // A size is there to choose while it differs from the one below it: no
  // image is ever drawn wider than it is.
  const offered = (image) => sizes().filter((radio, index, all) => (
    !index || !image || image.width > widthOf(all[index - 1])));
  // The size nearest to a width written by hand or by an earlier version.
  const sizeOf = (width) => {
    const all = sizes();
    const full = all[all.length - 1];
    if (!width || width >= widthOf(full)) return full.value;
    const far = (radio) => Math.abs(widthOf(radio) - width);
    return all.reduce((near, radio) => (far(radio) < far(near) ? radio : near)).value;
  };
  const description = () => find("alt").value.replace(/\s+/g, " ").trim();

  const say = (node, text) => { if (node.textContent !== text) node.textContent = text; };
  const uploadLine = (text, refused = false) => {
    const line = find("upload-line");
    line.classList.toggle("is-refused", refused);
    line.replaceChildren(text);
    // The shared working mark, drawn by the template (data-image-busy-mark).
    if (text === words.uploading) line.prepend(find("busy-mark").content.cloneNode(true), " ");
  };

  // Show what is chosen, which sizes fit it and why Insert waits.
  const show = () => {
    const image = chosen();
    const all = sizes();
    const open = offered(image);
    const wanted = open.find((radio) => radio.value === state.size) || open[open.length - 1];
    all.forEach((radio) => {
      radio.disabled = !open.includes(radio);
      radio.checked = radio === wanted;
    });
    say(find("size-help"), image && image.width < widthOf(all[all.length - 1])
      ? fill(words.sizeMost, {width: number(image.width)}) : words.sizeAny);
    const decoration = find("decoration").checked;
    find("alt").disabled = decoration;
    let why = "";
    if (state.lost) why = words.lost;
    else if (!state.images && !state.unread) why = words.loading;
    else if (!image) why = state.images && state.old ? words.gone : words.choose;
    else if (state.uploading) why = words.wait;
    else if (!decoration && !description()) why = words.describe;
    say(find("why"), why);
    if (why) find("accept").setAttribute("aria-disabled", "true");
    else find("accept").removeAttribute("aria-disabled");
    const upload = find("upload");
    if (state.full || state.uploading) upload.setAttribute("aria-disabled", "true");
    else upload.removeAttribute("aria-disabled");
    upload.setAttribute("aria-busy", String(state.uploading));
  };

  const card = (image) => {
    const label = document.createElement("label");
    label.className = "image-card";
    const radio = document.createElement("input");
    radio.type = "radio";
    radio.name = "image-dialog-choice";
    radio.checked = image.url === state.url;
    radio.addEventListener("change", () => choose(image.url));
    const picture = document.createElement("img");
    picture.alt = "";
    picture.dataset.src = image.url;
    sight.observe(picture);
    const name = document.createElement("span");
    name.className = "image-card-name";
    name.textContent = image.name;
    name.title = image.name;
    const size = document.createElement("span");
    size.className = "image-card-size";
    size.textContent = fill(words.pixels, {width: number(image.width), height: number(image.height)});
    label.append(radio, picture, name, " ", size);
    return label;
  };
  const draw = () => {
    const list = find("list");
    const focused = list.contains(document.activeElement);
    sight.disconnect();
    if (state.images?.length) list.replaceChildren(...state.images.map(card));
    else {
      const line = document.createElement("p");
      line.className = "help";
      line.setAttribute("role", "status");
      line.textContent = !state.images ? words.loading : words.none;
      list.replaceChildren(line);
    }
    // The cards are new, so the keyboard's place in the list is given back.
    if (focused) {
      (list.querySelector("input:checked") || list.querySelector("input"))
        ?.focus({preventScroll: true});
    }
    if (state.full && !state.uploading) uploadLine(words.full);
  };
  // The description goes with the image it describes: another image starts
  // with none, and the one in the text gets its own back. Words written before
  // any image is chosen stay. One that is gone from Hosted files leaves its
  // description, since its place is most often taken by the same picture
  // uploaded again.
  function choose(url) {
    const {old} = state;
    const alt = find("alt");
    if (state.url && state.url !== url) alt.value = "";
    state.url = url;
    state.lost = false;
    if (old?.alt && url === old.url && !alt.value) alt.value = old.alt;
    show();
  }

  // Hosted files' images now; null when they can't be read.
  const read = async () => {
    try {
      const response = await fetch(words.imagesUrl, {credentials: "same-origin",
        cache: "no-store", headers: {"Accept": "application/json"}});
      const data = response.ok && await response.json();
      return Array.isArray(data?.images) ? data : null;
    } catch {
      return null;
    }
  };
  const load = async (mine) => {
    const data = await read();
    if (state !== mine || state.images) return;
    if (!data) {
      const line = find("list").firstElementChild;
      line.textContent = words.unread;
      mine.unread = true;
      show();
      return;
    }
    state.images = data.images;
    state.full = data.full;
    // The image to change, by its link, or by its name if the page drew none.
    const {old} = state;
    if (old) {
      state.url = data.images.find((image) => image.url === old.url
        || (!old.url && image.slug === old.slug))?.url || null;
      old.url = state.url;
    }
    draw();
    show();
    find("list").querySelector("input:checked")?.closest("label").scrollIntoView({block: "nearest"});
  };

  const upload = async (file) => {
    const mine = state;
    if (!file || mine.uploading || mine.full) return;
    if (!file.size) { uploadLine(words.empty, true); return; }
    if (file.size > Number(words.maxBytes)) { uploadLine(words.tooLarge, true); return; }
    mine.uploading = true;
    uploadLine(words.uploading);
    show();
    const body = new FormData();
    body.set("file", file);
    body.set("image_only", "1");
    let data = null;
    let refused = words.failed;
    try {
      const response = await fetch(words.uploadUrl, {method: "POST", credentials: "same-origin",
        headers: {"Accept": "application/json",
          "X-CSRFToken": form.elements.namedItem("csrfmiddlewaretoken").value}, body});
      if (response.status === 413) refused = words.tooLarge;
      const answer = await response.json();
      if (response.ok && Array.isArray(answer.images)) data = answer;
      else if (typeof answer.refused === "string") refused = answer.refused;
      else if (answer.refusal?.message) {
        refused = [answer.refusal.message, answer.refusal.fix].filter(Boolean).join(" ");
      }
    } catch { /* said below */ }
    mine.uploading = false;
    if (data) mine.added = true;
    if (state !== mine) return;
    if (data) {
      const image = data.images.find(({slug}) => slug === data.uploaded);
      state.images = data.images;
      state.full = data.full;
      choose(image.url);
      draw();
      find("list").scrollTop = 0;
      uploadLine(fill(words.uploaded, {name: image.name}));
    } else uploadLine(refused, true);
    show();
  };

  // Insert: the image is looked for once more, since someone may have deleted
  // or renamed it meanwhile. When that can't be read the choice stands, and
  // the save checks it.
  const accept = async () => {
    const mine = state;
    if (find("accept").getAttribute("aria-disabled") === "true" || mine.busy) return;
    mine.busy = true;
    find("accept").setAttribute("aria-busy", "true");
    const data = await read();
    mine.busy = false;
    find("accept").removeAttribute("aria-busy");
    if (state !== mine) return;
    if (data) {
      state.images = data.images;
      state.full = data.full;
      if (!chosen()) {
        state.lost = true;
        state.url = null;
        draw();
        show();
        return;
      }
    }
    const image = chosen();
    const {old} = state;
    const radio = sizes().find((node) => node.checked);
    let width = Math.min(widthOf(radio), image.width);
    // A width written by hand stays while nobody chooses another.
    if (old?.width && old.url === image.url && !state.sized
      && old.width <= Math.min(widthOf(sizes().pop()), image.width)) width = old.width;
    state.answer = {
      slug: image.slug, url: image.url, width,
      height: Math.max(Math.round(image.height * width / image.width), 1),
      alt: find("decoration").checked ? "" : description()
    };
    leave();
  };
  // Close it and give the answer at once: the browser's close event, which is
  // all that Cancel and Escape have, comes a moment later.
  const leave = () => {
    if (dialog.open) dialog.close();
    if (!state) return;
    const {finish, answer, added, uploading} = state;
    state = null;
    sight.disconnect();
    find("list").replaceChildren();
    finish(answer || null, added ? "kept" : uploading ? "sending" : "");
  };

  const build = () => {
    dialog = document.importNode(template.content, true).querySelector("dialog");
    const parts = new Map();
    find = (name) => {
      if (!parts.has(name)) parts.set(name, dialog.querySelector(`[data-image-${name}]`));
      return parts.get(name);
    };
    form.after(dialog);
    // The pictures are the files themselves, so each is asked for as it comes
    // into the list's view. A browser's own lazy loading starts far ahead.
    sight = new IntersectionObserver((entries) => entries.forEach(({isIntersecting, target}) => {
      if (!isIntersecting) return;
      sight.unobserve(target);
      target.src = target.dataset.src;
    }), {root: find("list")});
    // A double click on an image in the text opens the dialog with its first
    // click. The rest of it lands on whatever the dialog put there, Remove
    // image for one, and must do nothing: until a first click of its own, the
    // dialog takes no later one, nor a tap sooner than anyone could mean it.
    dialog.addEventListener("click", (event) => {
      const rest = state && !state.clicked && (event.detail > 1
        || (event.pointerType === "touch" && performance.now() - state.opened < 500));
      if (rest) {
        event.preventDefault();
        event.stopImmediatePropagation();
      } else if (state && event.detail) state.clicked = true;
    }, true);
    // The shared dialogs' Tab wrap and Cancel (ui-v1.js).
    window.ParishConfirm.wire(dialog);
    find("upload").addEventListener("click", () => {
      if (find("upload").getAttribute("aria-disabled") !== "true") find("file").click();
    });
    find("file").addEventListener("change", () => {
      const [file] = find("file").files;
      upload(file);
      find("file").value = "";
    });
    find("alt").addEventListener("input", show);
    find("alt").addEventListener("keydown", (event) => {
      if (event.key !== "Enter" || event.isComposing || event.keyCode === 229) return;
      event.preventDefault();
      accept();
    });
    find("decoration").addEventListener("change", show);
    sizes().forEach((radio) => radio.addEventListener("change", () => {
      state.size = radio.value;
      state.sized = true;
    }));
    find("accept").addEventListener("click", accept);
    find("remove").addEventListener("click", () => {
      state.answer = {remove: true};
      leave();
    });
    // Late, it may come when the dialog is open again for another image.
    dialog.addEventListener("close", () => { if (!dialog.open) leave(); });
  };

  const open = (image, finish) => {
    if (!dialog) build();
    leave();
    state = {old: image && {...image}, finish, images: null, url: null, full: false, unread: false,
      size: sizeOf(image?.width), sized: false, lost: false, uploading: false,
      added: false, busy: false, answer: null, opened: performance.now(), clicked: false};
    say(dialog.querySelector("h2"), image ? words.changeTitle : words.insertTitle);
    say(find("accept"), image ? words.changeAccept : words.insertAccept);
    find("remove").hidden = !image;
    find("alt").value = image?.alt || "";
    find("decoration").checked = image?.alt === "";
    uploadLine("");
    draw();
    show();
    dialog.showModal();
    dialog.querySelector(".dialog-body").scrollTop = 0;
    dialog.querySelector("h2").focus();
    load(state);
  };

  window.ParishImageDialog = Object.freeze({open});
})();
