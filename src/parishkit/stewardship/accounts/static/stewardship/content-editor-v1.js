// The HTML content editor (#3268; components/html-content-editor.html): the
// writing area and its tools, drawn by Pages and emails and by a report
// email's Introduction. Admin portal spec, "The content editor".
//
// The writing area starts from the stored text as the server's sanitizer
// leaves it, and only ever shows that, the reader's own typing, or the
// sanitizer's copy of an edited HTML source: never raw source. Each change
// writes the HTML source field, which is what the form posts. Until the
// first change the field is not touched, so opening a text and leaving it
// alone never rewrites it; undoing every change puts back exactly what was
// there.
//
// The text is changed in one way only (change, below): on a copy, tidied to
// the few tags the content allows, which is then drawn in the writing area
// and stored from there. What is seen and what is stored therefore cannot
// differ, and a change that fails leaves both as they were. Every tool, a
// paste, a placeholder, Enter, and anything typed or deleted over chosen
// words goes that way, and puts its words in the place ``cut`` leaves. Only a
// letter typed or deleted at a caret, and an input method's or autocorrect's
// words, are the browser's, so that its spelling and input keep working; the
// result is read back through the same ``change``.
//
// The browser's own editing commands are not used: their markup differs
// between browsers (nested bold, <span style>, a <div> for a paragraph), and
// their Undo does not know about a script's change. So the editor keeps its
// own history, of typing, every tool and a paste alike.
//
// A paragraph holding only one bold link is a button, in an email and on a
// page (web/buttons.py); the Button tool makes it, changes it and removes it.
// It is drawn as one: data-editor-button, never stored, holds its link's
// address, so the link outlives its words however they are retyped. Bold,
// headings and lists leave it alone: each would make it a plain link.
//
// An image is drawn by its file's public link, so the real picture shows, and
// stored by its placeholder, which stands beside the link (data-source;
// hosted_file_content.visual_html). serialize, the one way to the HTML source,
// writes the placeholder back and leaves out an image without one, so no edit
// can store a public address. image-dialog-v1.js asks which image and how it
// looks; the text is changed here.
//
// A form part (#1063), which the form draws itself, is an image too: its picture,
// alone in a paragraph of the text's own (setApart), stored by its placeholder as
// words. It is there at most once, takes no words beside it, and opens no dialog;
// one that isn't in the text is drawn under the sheet.
//
// link-dialog-v1.js asks where a link or a button goes, in the same way. A
// link always stands outside Bold and Italic (raise), never inside: bold round
// a link that is alone in its paragraph makes a button.
//
// The plain-text panel beside it is ui-v1.js's (data-plain-text), told of
// each change by the form's stewardship:html-changed event.
(() => {
  "use strict";

  const visual = document.querySelector("form [data-visual-content]");
  const form = visual?.closest("form");
  const frame = visual?.querySelector("[data-editor-frame]");
  const pane = visual?.querySelector("[data-content-editor]");
  const source = form?.querySelector('textarea[name="html"]');
  if (!frame || !pane || !source) return;
  const line = visual.querySelector("[data-editor-status]");
  const say = (text) => { if (line.textContent !== text) line.textContent = text; };
  const reason = (key) => visual.querySelector(`[data-editor-why="${key}"]`);

  // ------------------------------------------------------- the text's tags
  const BLOCKS = new Set(["P", "H2", "H3", "UL", "OL", "LI", "BLOCKQUOTE", "DIV"]);
  const KEPT = new Set([...BLOCKS, "BR", "STRONG", "EM", "A", "IMG"]);
  const ATTRIBUTES = {A: ["href", "title", "rel"],
    IMG: ["src", "alt", "width", "height", "data-source", "data-gone"]};
  const BUTTON = "data-editor-button";
  const isText = (node) => node.nodeType === Node.TEXT_NODE;
  const isBlock = (node) => BLOCKS.has(node.nodeName);
  const isList = (node) => node?.nodeName === "UL" || node?.nodeName === "OL";
  const spaces = (node) => isText(node) && !node.data.replace(/ /g, " ").trim();
  // Nothing a reader would see: spaces and line breaks only.
  const blank = (nodes) => [...nodes].every((node) => node.nodeName === "BR" || spaces(node)
    || (node.nodeType === Node.ELEMENT_NODE && !isBlock(node) && node.nodeName !== "IMG"
      && blank(node.childNodes)));
  const make = (tag, ...nodes) => {
    const node = document.createElement(tag);
    node.append(...nodes);
    return node;
  };
  const unwrap = (node) => node.replaceWith(...node.childNodes);
  // The text being read or changed: the writing area or, during a change,
  // the copy the change is made on.
  let tree = pane;
  const on = (root, work) => {
    const before = tree;
    tree = root;
    try { return work(); } finally { tree = before; }
  };
  // Replace an element by another tag. ``moved`` remembers it, so a caret
  // kept in the old element finds the new one (keep, below).
  const swap = (node, tag, moved) => {
    const fresh = make(tag, ...node.childNodes);
    node.replaceWith(fresh);
    moved?.set(node, fresh);
    return fresh;
  };

  // ------------------------------------------------- the caret and selection
  // A place in the text that survives the text being moved about: a text
  // node and an offset, or the child the caret stands before.
  const capture = (node, offset) => (isText(node) ? {node, offset}
    : {node, offset, child: node.childNodes[offset] || null});
  const resolve = (point, moved) => {
    const now = (node) => {
      let found = node;
      while (moved?.has(found)) found = moved.get(found);
      return found;
    };
    const node = now(point.node);
    if (isText(node)) {
      return tree.contains(node) ? [node, Math.min(point.offset, node.length)] : null;
    }
    const child = point.child && now(point.child);
    if (child && child !== node && tree.contains(child) && child !== tree) {
      return [child.parentNode, [...child.parentNode.childNodes].indexOf(child)];
    }
    return tree.contains(node) ? [node, Math.min(point.offset, node.childNodes.length)] : null;
  };
  const inTree = (node) => node && tree.contains(node);
  const rangeOf = (from, to) => {
    const range = document.createRange();
    range.setStart(...from);
    range.setEnd(...(to || from));
    return range;
  };
  const select = (range) => {
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
  };
  // The last selection in the text, as places by position (pathOf, below), so
  // a tool chosen from the keyboard (or the Placeholder list, which takes
  // focus) acts where the reader was.
  let last = null;
  const liveRange = () => {
    const selection = window.getSelection();
    if (!selection?.rangeCount) return null;
    const range = selection.getRangeAt(0);
    return pane.contains(range.startContainer) && pane.contains(range.endContainer)
      ? range.cloneRange() : null;
  };
  const current = () => liveRange() || (last && rangeOf(...last.map(pointAt)));
  // Before the reader has placed a caret, a tool acts at the text's end.
  const atEnd = () => {
    const range = wordsRange(allLines().pop());
    range.collapse(blank(range.cloneContents().childNodes));
    return range;
  };
  // Give the text focus with the selection it had: a browser may put the
  // caret at its start instead.
  const enter = () => {
    const range = current() || atEnd();
    pane.focus({preventScroll: true});
    select(range);
    return range;
  };
  // Move the text about under ``work``, the selection keeping its place.
  const keep = (range, work) => {
    const points = range && [capture(range.startContainer, range.startOffset),
      capture(range.endContainer, range.endOffset)];
    const moved = new Map();
    work(moved);
    const [from, to] = points ? points.map((point) => resolve(point, moved)) : [];
    return from && to ? rangeOf(from, to) : null;
  };

  // ------------------------------------------------------------------ lines
  // A line is what Word calls a paragraph: a <p>, a heading or a list item,
  // with its own words (a list nested in an item is lines of its own).
  const lineOf = (node) => (isText(node) ? node.parentElement : node).closest?.("p, h2, h3, li")
    || null;
  // What stands before and after a node in its line, its own list aside.
  const beside = (node, after) => {
    const range = document.createRange();
    range.selectNodeContents(lineOf(node));
    if (after) range.setStartAfter(node);
    else range.setEndBefore(node);
    return [...range.cloneContents().childNodes].filter((found) => !isBlock(found));
  };
  const ownLine = (node) => { const found = lineOf(node); return inTree(found) ? found : null; };
  // A line's own words, without any list in it.
  const wordsOf = (node) => [...node.childNodes].filter((child) => !isBlock(child));
  const allLines = () => [...tree.querySelectorAll("p, h2, h3, li")]
    .filter((node) => ![...node.children].some(isBlock)
      || !blank(wordsOf(node)));
  const texts = (root) => {
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    const found = [];
    while (walker.nextNode()) found.push(walker.currentNode);
    return found;
  };
  // The range of a line's own words.
  const wordsRange = (node) => {
    const range = document.createRange();
    range.selectNodeContents(node);
    const nested = [...node.children].find(isBlock);
    if (nested) range.setEndBefore(nested);
    const own = texts(node).filter((text) => lineOf(text) === node);
    if (own.length && range.startContainer.firstChild === own[0]) range.setStart(own[0], 0);
    if (own.length && !nested && node.lastChild === own[own.length - 1]) {
      range.setEnd(node.lastChild, node.lastChild.length);
    }
    return range;
  };
  // The lines a selection is in. One it only touches (a triple click selects
  // up to the start of the next paragraph) is not among them.
  const linesIn = (range) => {
    const lines = allLines().filter((node) => {
      const own = wordsRange(node);
      if (range.collapsed) return ownLine(range.startContainer) === node;
      return range.compareBoundaryPoints(Range.START_TO_END, own) > 0
        && range.compareBoundaryPoints(Range.END_TO_START, own) < 0;
    });
    const start = ownLine(range.startContainer);
    return lines.length || !start ? lines : [start];
  };

  // ------------------------------------------------------------- the button
  // Which paragraphs are buttons, as web/buttons.py has it. A page's may lead
  // to its own site by path, an email's may not.
  const hasButtons = visual.hasAttribute("data-editor-has-buttons");
  const WEB = /^\s*(https?:\/\/[^\s/?#]|(mailto|tel):\s*[^\s?#]|\{\{)/i;
  const opens = (address) => WEB.test(address)
    || (!pane.classList.contains("editor-sheet-email") && /^\/(?![/\\])/.test(address));
  const solid = (node) => [...node.childNodes].filter((child) => !(isText(child) && !child.data));
  const buttonLink = (node) => {
    if (!hasButtons || node?.nodeName !== "P") return null;
    const [strong, ...more] = solid(node);
    if (more.length || strong?.nodeName !== "STRONG") return null;
    const [link, ...others] = solid(strong);
    if (others.length || link?.nodeName !== "A" || link.hasAttribute("title")
      || !opens(link.getAttribute("href") || "")) return null;
    // Emptied to be retyped it is still the button, though none is stored.
    return (node.hasAttribute(BUTTON) && blank(link.childNodes))
      || (!link.children.length && link.textContent.trim()) ? link : null;
  };
  const markButtons = () => tree.querySelectorAll("p").forEach((node) => {
    const link = buttonLink(node);
    if (link) node.setAttribute(BUTTON, link.getAttribute("href"));
    else node.removeAttribute(BUTTON);
  });
  // A button the browser typed in or deleted from gets its link back, round
  // all its words: Chromium types after a link, not in it, and Chromium and
  // WebKit drop a link with its last letter.
  const healButtons = () => tree.querySelectorAll(`p[${BUTTON}]`).forEach((node) => {
    const links = node.querySelectorAll("a");
    if (buttonLink(node) || links.length > 1 || node.querySelector("img, em")) return;
    const words = texts(node);
    const link = links[0] || make("a");
    link.setAttribute("href", node.getAttribute(BUTTON));
    link.setAttribute("rel", "noopener noreferrer");
    link.replaceChildren(...words);
    node.replaceChildren(make("strong", link));
  });

  // -------------------------------------------------------------- images
  // A line that holds one image and no words, as the Image tool makes them.
  // An Introduction, which has no Image tool, has none to change.
  const pictureLine = (node) => {
    if (!tool("image") && !partTools.length) return null;
    const [picture, ...more] = node ? wordsOf(node).filter((child) => !blank([child])) : [];
    if (!picture || more.length || picture.textContent) return null;
    const found = picture.nodeName === "IMG" ? [picture] : [...picture.querySelectorAll("img")];
    return found.length === 1 ? found[0] : null;
  };
  // The image a selection holds alone, or the one a caret stands beside on a
  // line of its own; pictureIn has those the Image tool changes, partIn a form
  // part.
  const imageIn = (range) => {
    if (range.collapsed) return pictureLine(ownLine(range.startContainer));
    const [picture, ...more] = leavesIn(range);
    return !more.length && picture?.nodeName === "IMG" ? picture : null;
  };
  const pictureIn = (range) => {
    const found = imageIn(range);
    return partOf(found) ? null : found;
  };
  const partIn = (range) => {
    const found = imageIn(range);
    return partOf(found) ? found : null;
  };
  // An image as it is drawn, like the server's (visual_html).
  const picture = ({slug, url, alt, width, height}) => {
    const node = make("img");
    Object.entries({"data-source": `{{ file.${slug} }}`, src: url, alt, width, height})
      .forEach(([name, value]) => node.setAttribute(name, value));
    return node;
  };
  // An image as it is stored. Without its placeholder it is not stored at
  // all, nor is any address but the placeholder.
  const storePicture = (node) => {
    const source = node.getAttribute("data-source") ?? node.getAttribute("src") ?? "";
    if (!isFile(source)) { node.remove(); return; }
    const kept = {src: source, alt: node.getAttribute("alt"), width: node.getAttribute("width")};
    [...node.attributes].forEach(({name}) => node.removeAttribute(name));
    Object.entries(kept).forEach(([name, value]) => {
      if (value !== null) node.setAttribute(name, value);
    });
  };

  // --------------------------------------------------------- form parts
  const PART = /\{\{ *part\.([a-z]+(?:_[1-9][0-9]*)?) *\}\}/g;
  const partTools = [...frame.querySelectorAll("[data-part]")];
  const partToken = (name) => `{{ part.${name} }}`;
  // The name of the part an image is, or undefined.
  const partOf = (node) => [...(node?.getAttribute?.("data-source") || "").matchAll(PART)][0]?.[1];
  const partsIn = (root) => [...root.querySelectorAll("img")].filter(partOf);
  const partImage = ({dataset, title}) => {
    const node = make("img");
    Object.entries({"data-source": partToken(dataset.part), src: dataset.src, alt: title,
      width: dataset.width, height: dataset.height})
      .forEach(([name, value]) => node.setAttribute(name, value));
    return node;
  };
  // This page's own part, written out alone in a paragraph, is drawn; any other
  // stays words, which Save refuses and says why.
  const drawParts = (moved) => {
    if (!partTools.length) return;
    const held = new Set(partsIn(tree).map(partOf));
    [...tree.children].forEach((line) => {
      const words = line.nodeName === "P" && !line.querySelector("img") ? line.textContent.trim() : "";
      const [match] = words.matchAll(PART);
      const button = match?.[0] === words && partTools.find(({dataset}) => dataset.part === match[1]);
      if (!button || held.has(match[1])) return;
      held.add(match[1]);
      texts(line).forEach((node) => moved?.set(node, line));
      line.replaceChildren(partImage(button));
    });
  };
  // A part keeps a paragraph of the text's own: words beside it go above and
  // below it, and one in a list or a quotation comes after that.
  const setApart = (moved) => partsIn(tree).forEach((image) => {
    const line = lineOf(image);
    if (line.parentElement !== tree || line.nodeName !== "P") {
      topOf(line).after(make("p", image));
      return;
    }
    if (solid(line).length === 1 && image.parentElement === line) return;
    const rest = splitLine(image, line);
    const own = make("p", image);
    line.after(own);
    if (blank(rest.childNodes)) rest.remove();
    if (blank(line.childNodes)) {
      moved?.set(line, own);
      line.remove();
    }
  });

  // ----------------------------------------------------------- placeholders
  const isFile = (words) => /^\{\{ *file\.[a-z0-9]+(?:-[a-z0-9]+)* *\}\}$/.test(words);
  const known = new Set((visual.dataset.editorKnown || "").split(" ").filter(Boolean));
  const PLACEHOLDER = /\{\{[^{}]*\}\}/g;
  const isKnown = (words) => {
    const name = /^\{\{\s*([a-z_]+)\s*\}\}$/.exec(words)?.[1];
    return name ? known.has(name) : isFile(words);
  };
  // Tint each placeholder where it stands (CSS Custom Highlight API: no
  // markup in the text); one that does not exist gets a wavy line. A browser
  // without it shows them plain.
  const highlights = window.CSS?.highlights && typeof window.Highlight === "function"
    ? {good: new window.Highlight(), bad: new window.Highlight()} : null;
  if (highlights) {
    window.CSS.highlights.set("editor-placeholder", highlights.good);
    window.CSS.highlights.set("editor-unknown", highlights.bad);
  }
  const placeholdersIn = (node) => [...node.data.matchAll(PLACEHOLDER)]
    .map((match) => ({node, from: match.index, to: match.index + match[0].length,
      known: isKnown(match[0])}));
  const placeholders = () => texts(pane).flatMap(placeholdersIn);
  const paint = () => {
    if (!highlights) return;
    highlights.good.clear();
    highlights.bad.clear();
    placeholders().forEach(({node, from, to, known: good}) => {
      const range = rangeOf([node, from], [node, to]);
      if (!good) highlights.bad.add(range);
      else if (!node.parentElement.closest(`[${BUTTON}]`)) highlights.good.add(range);
    });
  };
  // A place to write at, or words chosen, with no placeholder split: an end
  // inside one moves out of it, so that no tool, paste or new line ever comes
  // between its braces. Letters typed, deleted or pasted wholly inside one
  // only change its name (``letters``), which then shows whether it exists.
  const grow = (range, letters = false) => {
    const inside = (node, offset) => (isText(node) ? placeholdersIn(node) : [])
      .find(({from, to, known: good}) => from < offset && offset < to && (good || !letters));
    const start = inside(range.startContainer, range.startOffset);
    const end = inside(range.endContainer, range.endOffset);
    if (letters && start && end && start.node === end.node && start.from === end.from) return range;
    if (range.collapsed) return start ? rangeOf([start.node, start.to]) : range;
    return rangeOf(start ? [start.node, start.from] : [range.startContainer, range.startOffset],
      end ? [end.node, end.to] : [range.endContainer, range.endOffset]);
  };

  // --------------------------------------------------------------- tidying
  const holdsBlock = (node) => !isText(node) && [...node.querySelectorAll("*")].some(isBlock);
  // Bring markup the browser wrote back to the content's own tags: <div>
  // lines become paragraphs, <b> and <i> become <strong> and <em>, the
  // <span style> WebKit and Chromium add when lines join goes, and a list
  // inside a paragraph stands beside it.
  const clean = (moved) => {
    const root = tree;
    [...root.querySelectorAll("*")].reverse().forEach((found) => {
      let node = found;
      if (node.nodeName === "B") node = swap(node, "strong", moved);
      else if (node.nodeName === "I") node = swap(node, "em", moved);
      else if (!KEPT.has(node.nodeName)
        || (node.nodeName === "DIV" && [...node.children].some(isBlock))) {
        unwrap(node);
        return;
      } else if (node.nodeName === "DIV") node = swap(node, "p", moved);
      [...node.attributes].forEach(({name}) => {
        if (name !== BUTTON && !ATTRIBUTES[node.nodeName]?.includes(name)) node.removeAttribute(name);
      });
    });
    // Bold, Italic or a link round whole paragraphs goes inside each.
    [...root.querySelectorAll("strong, em, a")].reverse().forEach((mark) => {
      if (!holdsBlock(mark)) return;
      const give = (node) => [...node.childNodes].forEach((child) => {
        if (isBlock(child) || holdsBlock(child)) give(child);
        else if (!spaces(child)) {
          const own = mark.cloneNode(false);
          child.before(own);
          own.append(child);
        }
      });
      give(mark);
      unwrap(mark);
    });
    root.querySelectorAll("strong strong, em em, a a").forEach(unwrap);
    root.querySelectorAll("p, h2, h3").forEach((node) => {
      if (![...node.children].some(isBlock)) return;
      let run = null;
      [...node.childNodes].forEach((child) => {
        if (isBlock(child)) {
          run = null;
          node.before(child);
          return;
        }
        if (!run) {
          if (spaces(child)) return;
          run = make(node.nodeName);
          node.before(run);
          if (!moved?.has(node)) moved?.set(node, run);
        }
        run.append(child);
      });
      node.remove();
    });
  };
  // Every word stands in one line, and a line's own words come before any
  // list in it, so each tool finds them. Words loose in a quote or in the text
  // get a paragraph, as do an item's words after its inner list; words loose
  // in a list, an item; and an item outside a list, a list.
  const arrange = () => {
    [tree, ...tree.querySelectorAll("blockquote, ul, ol, li")].forEach((node) => {
      const list = isList(node);
      let own = node.nodeName === "LI";
      let run = null;
      [...node.childNodes].forEach((child) => {
        if (isText(child) && !child.data) return;
        const item = child.nodeName === "LI";
        if (list ? item : isBlock(child) && !item) {
          own = false;
          run = null;
          return;
        }
        if (own && !item) return;
        const before = child.previousElementSibling;
        if (list && isList(child) && before) {
          before.append(child);
          return;
        }
        const tag = list ? "LI" : item ? "UL" : "P";
        if (run?.nodeName !== tag) {
          run = make(tag);
          child.before(run);
        }
        run.append(child);
        if (list && isBlock(child)) run = null;
      });
    });
    if (!allLines().length) tree.append(make("p"));
  };
  // A line with nothing in it holds a <br>, or a browser gives it no height
  // and no caret; so does a button emptied to be retyped.
  const fill = (node) => {
    if (wordsOf(node).some((child) => child.textContent || child.nodeName === "BR" || child.nodeName === "IMG"
      || child.querySelector?.("br, img"))) return;
    // After an empty text a caret may be kept in, so the caret is before it.
    const link = buttonLink(node);
    if (link) link.append(make("br"));
    else node.insertBefore(make("br"), [...node.children].find(isBlock) || null);
  };
  // The writing area keeps every space as typed (white-space: pre-wrap), so a
  // browser never writes &nbsp; for one, or drops one typed at a tag's edge.
  // The stored text's own line breaks and indents, which mean nothing in
  // HTML, are therefore closed up as it is drawn. The source keeps them until
  // the first change.
  const closeUp = () => {
    texts(pane).forEach((node) => {
      if (spaces(node) && (!ownLine(node) || [...node.parentNode.children].some(isBlock))) {
        node.remove();
        return;
      }
      const words = node.data.replace(/[\t\n\r ]+/g, " ");
      if (words !== node.data) node.data = words;
    });
    // An image is not a line's edge: a space beside it is seen (#3348).
    const pictured = (own, node, after) => [...own.querySelectorAll("img")].some((img) =>
      lineOf(img) === own && img.compareDocumentPosition(node) & (after ? Node.DOCUMENT_POSITION_FOLLOWING
        : Node.DOCUMENT_POSITION_PRECEDING));
    allLines().forEach((own) => {
      const words = texts(own).filter((node) => lineOf(node) === own);
      words.forEach((node, index) => {
        if ((!index && !pictured(own, node, true)) || node.previousSibling?.nodeName === "BR") {
          node.data = node.data.replace(/^ /, "");
        }
        if ((index === words.length - 1 && !pictured(own, node, false))
          || node.nextSibling?.nodeName === "BR") {
          node.data = node.data.replace(/ $/, "");
        }
      });
    });
  };
  // Adjacent pieces of one mark become one, and one round no words goes,
  // except an emptied button's.
  const join = (moved) => {
    [...tree.querySelectorAll("strong, em, a")].reverse().forEach((node) => {
      if (node.textContent || node.querySelector("img") || node.closest(`[${BUTTON}]`)) return;
      moved.set(node, node.parentNode);
      unwrap(node);
    });
    tree.querySelectorAll("strong, em").forEach((node) => {
      for (let next = node.nextSibling; next && (next.nodeName === node.nodeName
        || (isText(next) && !next.data)); next = node.nextSibling) {
        if (isText(next)) { next.remove(); continue; }
        node.append(...next.childNodes);
        next.remove();
      }
    });
  };
  // All of it, on the text being changed; the range, where it is now.
  const tidy = (range) => {
    const kept = keep(range, (moved) => {
      clean(moved);
      arrange();
      drawParts(moved);
      setApart(moved);
      healButtons();
      join(moved);
      allLines().forEach(fill);
      markButtons();
    });
    return kept || atEnd();
  };
  // A paragraph as stored: the browser's closing <br> goes, two or more in a
  // row start a new paragraph, and one with nothing in it is left out
  // (paragraph spacing replaces a blank line).
  const paragraphs = (node) => {
    const result = [];
    let words = [];
    let breaks = [];
    const close = () => {
      if (!blank(words)) result.push(make("p", ...words));
      words = [];
    };
    [...node.childNodes].forEach((child) => {
      if (child.nodeName === "BR") { breaks.push(child); return; }
      if (spaces(child) && breaks.length) return;
      if (breaks.length >= 2) close();
      else if (breaks.length && words.length) words.push(...breaks);
      breaks = [];
      words.push(child);
    });
    close();
    return result;
  };
  // The text as the HTML source holds it, from a copy of the writing area. The
  // copy belongs to a document that loads nothing, so an image given back its
  // placeholder asks the server for no such address. ``gaps`` counts the empty
  // lines, which the source leaves out, by how many lines with words stand
  // before them (#4400).
  const inert = document.implementation.createHTMLDocument("");
  const serialize = () => {
    const copy = inert.importNode(pane, true);
    const gaps = {};
    on(copy, () => {
      tidy(null);
      let before = 0;
      allLines().forEach((node) => {
        if (blank(wordsOf(node))) gaps[before] = (gaps[before] || 0) + 1;
        else before += 1;
      });
    });
    partsIn(copy).forEach((node) => node.replaceWith(partToken(partOf(node))));
    copy.querySelectorAll("img").forEach(storePicture);
    copy.normalize();
    // Bold round a space alone is kept only while it is typed in.
    copy.querySelectorAll("strong, em, a").forEach((node) => {
      if (blank(node.childNodes)) unwrap(node);
    });
    copy.querySelectorAll(`[${BUTTON}]`).forEach((node) => node.removeAttribute(BUTTON));
    // Most need nothing done, and in a long text doing it anyway is slow.
    copy.querySelectorAll("p").forEach((node) => {
      if (blank(node.childNodes) || [...node.children].some((child) => child.nodeName === "BR")) {
        node.replaceWith(...paragraphs(node));
      }
    });
    // From the inside out, so that what only an empty one filled goes too.
    [...copy.querySelectorAll("h2, h3, li, ul, ol, blockquote")].reverse().forEach((node) => {
      while (node.lastChild?.nodeName === "BR") node.lastChild.remove();
      if (blank(wordsOf(node))) wordsOf(node).forEach((child) => child.remove());
      if (!node.childNodes.length) node.remove();
    });
    const text = copy.textContent.trim() || copy.querySelector("img") ? copy.innerHTML : "";
    return {text, gaps};
  };

  // --------------------------------------------------- the source and Undo
  // What the writing area was drawn from: typing back to it restores the
  // source letter for letter, however the browser would have written it. An
  // empty line of it that was deleted is a change, though no words are, and
  // though a new one stands elsewhere (#4400).
  const prepare = () => {
    closeUp();
    arrange();
    closeUp(); // the edges of the lines just made
    drawParts();
    allLines().forEach(fill);
    markButtons();
  };
  prepare();
  let drawn = {...serialize(), source: source.value};
  const refusalList = () => visual.querySelector("#visual-content-error");
  const unmark = () => {
    refusalList()?.remove();
    pane.removeAttribute("aria-invalid");
    pane.setAttribute("aria-describedby", pane.dataset.describedby);
  };
  // An edit in either place clears the refusal from both, and its items from
  // the error summary, which link to the writing area.
  const clearRefusal = () => {
    if (source.hasAttribute("data-field-error")) window.ParishFields.clear(source);
    if (pane.getAttribute("aria-invalid") !== "true") return;
    window.ParishFields.clear(pane);
    unmark();
  };
  // Whether each thing the text must include is in it, as the server checks
  // it: anywhere in the HTML, a link's address included.
  const needs = () => visual.querySelectorAll("[data-editor-need]").forEach((node) => {
    const name = new RegExp(`\\{\\{\\s*${node.dataset.editorNeed}\\s*\\}\\}`);
    node.toggleAttribute("data-missing", !name.test(source.value));
  });
  const changed = () => {
    needs();
    form.dispatchEvent(new Event("stewardship:html-changed"));
  };
  const write = () => {
    const {text, gaps} = serialize();
    const fewer = Object.keys(drawn.gaps).some((at) => (gaps[at] || 0) < drawn.gaps[at]);
    source.value = text === drawn.text && !fewer ? drawn.source : text;
    clearRefusal();
    changed();
  };
  // A place by its position in the text, which a copy of the text shares: the
  // index of each ancestor, pieces of one text counted as one. Beside a text
  // it is the text's own end, where a browser would type.
  const steps = (nodes) => [...nodes].filter((node) => !(isText(node) && !node.data))
    .reduce((found, node) => {
      if (isText(node) && found.length && isText(found[found.length - 1][0])) {
        found[found.length - 1].push(node);
      } else found.push([node]);
      return found;
    }, []);
  const pathOf = (from, place) => {
    let node = from;
    let offset = place;
    const filled = (nodes) => nodes.find((found) => !isText(found) || found.data);
    if (isText(node) && !node.data) {
      node = from.parentNode;
      offset = [...node.childNodes].indexOf(from);
    }
    if (!isText(node)) {
      const before = filled([...node.childNodes].slice(0, offset).reverse());
      const after = filled([...node.childNodes].slice(offset));
      if (before && isText(before)) [node, offset] = [before, before.length];
      else if (after && isText(after)) [node, offset] = [after, 0];
    }
    let at = node;
    let path;
    if (isText(node)) {
      const group = steps(node.parentNode.childNodes).find((nodes) => nodes.includes(node)) || [];
      path = [group.slice(0, group.indexOf(node)).reduce((sum, text) => sum + text.length, offset)];
    } else path = [steps([...node.childNodes].slice(0, offset)).length];
    for (; at !== tree; at = at.parentNode) {
      const index = steps(at.parentNode.childNodes).findIndex((nodes) => nodes.includes(at));
      path.unshift(Math.max(index, 0));
    }
    return path;
  };
  const pointAt = (path) => {
    let node = tree;
    path.slice(0, -1).forEach((index) => { node = node.childNodes[index] || node; });
    const size = isText(node) ? node.length : node.childNodes.length;
    return [node, Math.min(path[path.length - 1], size)];
  };
  const pathsOf = (range) => [pathOf(range.startContainer, range.startOffset),
    pathOf(range.endContainer, range.endOffset)];
  const pathsNow = () => {
    const range = current();
    return range && pathsOf(range);
  };
  const snapshot = () => {
    const copy = pane.cloneNode(true);
    copy.normalize();
    return {copy, source: source.value, paths: pathsNow()};
  };
  const LIMIT = 100; // changes kept
  const PAUSE_MS = 1000; // typing without a pause is one change
  let history = [snapshot()];
  let place = 0;
  let typing = {kind: "", at: 0};
  // Where the caret was before the change about to be made, for its Undo.
  const remember = () => { history[place].paths = pathsNow() || history[place].paths; };
  const record = (kind) => {
    const now = Date.now();
    const same = kind && kind === typing.kind && now - typing.at < PAUSE_MS && place > 0
      && place === history.length - 1;
    typing = {kind, at: now};
    history = [...history.slice(0, same ? place : place + 1), snapshot()].slice(-LIMIT);
    place = history.length - 1;
  };
  // Draw a changed copy of the text: only the paragraphs that differ, so what
  // a browser knows about the others (its spelling marks) stays.
  const draw = (copy, paths) => {
    const fresh = [...copy.childNodes];
    const old = [...pane.childNodes];
    let ahead = 0;
    let behind = 0;
    while (fresh[ahead] && old[ahead]?.isEqualNode(fresh[ahead])) ahead += 1;
    while (behind < Math.min(fresh.length, old.length) - ahead
      && old[old.length - 1 - behind].isEqualNode(fresh[fresh.length - 1 - behind])) behind += 1;
    const next = old[old.length - behind] || null;
    old.slice(ahead, old.length - behind).forEach((node) => node.remove());
    fresh.slice(ahead, fresh.length - behind).forEach((node) => pane.insertBefore(node, next));
    if (document.activeElement !== pane) pane.focus({preventScroll: true});
    const range = rangeOf(...paths.map(pointAt));
    const now = liveRange();
    if (!now || now.compareBoundaryPoints(Range.START_TO_START, range)
      || now.compareBoundaryPoints(Range.END_TO_END, range)) select(range);
    last = paths;
    paint();
  };
  // Make one change. ``work`` gets the chosen words, or the caret, in a copy
  // of the text, changes the copy, and returns where the selection is then,
  // or null to leave the text alone. The copy is tidied, drawn, stored and
  // remembered, in that order. ``typed`` reads back what the browser has
  // already written; ``open`` leaves the change to be finished, and
  // remembered, by the next one; ``from`` acts on other words than those
  // chosen; ``wrote`` says that it put words at the caret, so what is typed
  // next goes on in the link they are in (pending, below).
  const change = (kind, work, {typed = false, open = false, from = null, wrote = false} = {}) => {
    const chosen = from || current() || atEnd();
    if (!typed) remember();
    if (!chosen.collapsed && !from) typing = {kind: "", at: 0};
    const paths = pathsOf(chosen);
    pane.normalize();
    const copy = pane.cloneNode(true);
    const then = on(copy, () => {
      const range = work(rangeOf(...paths.map(pointAt)));
      if (!range) return null;
      const held = pathsOf(range);
      copy.normalize();
      const now = tidy(rangeOf(...held.map(pointAt)));
      return pathsOf(now.collapsed ? settle(now) : now);
    });
    if (!then) return;
    copy.normalize();
    const same = copy.isEqualNode(history[place].copy);
    const held = partsIn(history[place].copy).map(partOf);
    draw(copy.cloneNode(true), then);
    if (wrote) {
      const link = linkOf(liveRange().startContainer);
      pending = link && {link};
    }
    if (pending) {
      const {startContainer, startOffset} = liveRange();
      pending.at = [startContainer, startOffset];
    }
    if (!same) {
      write();
      if (!open) record(kind);
    } else if (source.value !== history[place].source) {
      // Words an input method wrote and took back.
      source.value = history[place].source;
      changed();
    }
    show();
    const now = partsIn(pane).map(partOf);
    const gone = held.find((name) => !now.includes(name));
    if (gone) say(partTools.find(({dataset}) => dataset.part === gone).dataset.removed);
  };
  const step = (by) => {
    const state = history[place + by];
    if (!state) return;
    place += by;
    typing = {kind: "", at: 0};
    pending = null;
    draw(state.copy.cloneNode(true), state.paths || pathsOf(atEnd()));
    source.value = state.source;
    reveal();
    clearRefusal();
    changed();
    show();
  };
  // Keep the caret in view, below the tools, which stay in view over the
  // text (UI-A-005), after a change made without typing and as the arrow keys
  // move it. Firefox and WebKit scroll it only to the window's own edge.
  const reveal = () => {
    const {focusNode, focusOffset} = window.getSelection() || {};
    if (!focusNode || !pane.contains(focusNode)) return;
    // A caret beside a line break has no box of its own: the break's is where
    // it stands, not the whole paragraph's.
    const boxes = (node) => [...(node?.getClientRects?.() || [])];
    const box = rangeOf([focusNode, focusOffset]).getClientRects()[0]
      || (!isText(focusNode) && (boxes(focusNode.childNodes[focusOffset])[0]
        || boxes(focusNode.childNodes[focusOffset - 1]).pop()))
      || (ownLine(focusNode) || pane).getBoundingClientRect();
    const top = toolbar.getBoundingClientRect().bottom + 4;
    const bottom = window.innerHeight - 4;
    const by = box.top < top ? box.top - top : Math.max(box.bottom - bottom, 0);
    if (by) window.scrollBy({top: by, behavior: "instant"});
  };

  // ---------------------------------------------------------- bold, italic
  // What is typed next takes these, until the caret moves: Bold or Italic
  // chosen with no words selected, and the link whose words were just written
  // or deleted at the caret, since a browser types after a link, not in it.
  let pending = null;
  const markAt = (node, tag) => inTree((isText(node) ? node.parentElement : node).closest(tag));
  const marksIn = (chosen) => ["strong", "em"].filter((tag) => chosen && tag in chosen);
  // The link a node stands in, and it as an empty copy; none in a button,
  // which keeps its own (healButtons).
  const linkRound = (node) => {
    const link = (isText(node) ? node.parentElement : node).closest("a");
    return inTree(link) ? link : null;
  };
  const linkOf = (node) => {
    const link = node && (isText(node) ? node.parentElement : node).closest("a");
    return inTree(link) && !ownLine(node)?.hasAttribute(BUTTON) ? link.cloneNode(false) : null;
  };
  // Put a word written beside a link, or where one was, in it.
  const relink = (word, link) => {
    if (markAt(word, "a")) return;
    const own = link.cloneNode(false);
    word.before(own);
    own.append(word);
    const rest = (near) => near?.nodeName === "A" && near.cloneNode(false).isEqualNode(link);
    const {previousSibling: before, nextSibling: after} = own;
    if (rest(before)) {
      own.prepend(...before.childNodes);
      before.remove();
    }
    if (rest(after)) {
      own.append(...after.childNodes);
      after.remove();
    }
  };
  // Split an element around one of its descendants, up to and including
  // ``top``, so ``top`` then holds nothing else.
  const isolate = (node, top) => {
    for (let child = node; child !== top;) {
      const parent = child.parentElement;
      const before = parent.cloneNode(false);
      const after = parent.cloneNode(false);
      while (parent.firstChild !== child) before.append(parent.firstChild);
      while (child.nextSibling) after.append(child.nextSibling);
      if (before.childNodes.length) parent.before(before);
      if (after.childNodes.length) parent.after(after);
      child = parent;
    }
  };
  const setMark = (words, tag, on) => words.forEach((node) => {
    if (on) {
      if (!markAt(node, tag)) {
        const mark = make(tag);
        node.before(mark);
        mark.append(node);
      }
      return;
    }
    for (let mark = node.parentElement.closest(tag); inTree(mark);
      mark = node.parentElement.closest(tag)) {
      // A link inside the mark stays one link: the mark moves into it.
      const link = node.parentElement.closest("a");
      if (link && mark.contains(link)) {
        [...mark.childNodes].forEach((child) => {
          const own = make(tag);
          if (child.nodeName === "A") {
            own.append(...child.childNodes);
            child.append(own);
          } else {
            child.before(own);
            own.append(child);
          }
        });
        unwrap(mark);
        continue;
      }
      isolate(node, mark);
      unwrap(mark);
    }
  });
  // The chosen words as whole text nodes, split off at the selection's ends,
  // whole placeholders only; a button's are left out.
  const wordsIn = (range) => {
    const grown = grow(range);
    return texts(tree).map((node) => {
      const own = ownLine(node);
      if (!node.length || !own || buttonLink(own) || !grown.intersectsNode(node)) return null;
      const start = node === grown.startContainer ? grown.startOffset : 0;
      const end = node === grown.endContainer ? grown.endOffset : node.length;
      return start < end ? {node, start, end} : null;
    }).filter(Boolean).map(({node, start, end}) => {
      if (end < node.length) node.splitText(end);
      return start ? node.splitText(start) : node;
    });
  };
  const toggleMark = (tag) => {
    const range = enter();
    if (range.collapsed) {
      const now = pending?.[tag] ?? markAt(range.startContainer, tag);
      pending = {...pending, [tag]: !now, at: [range.startContainer, range.startOffset]};
      show();
      return;
    }
    change("", (chosen) => {
      const words = wordsIn(chosen);
      if (!words.length) return null;
      setMark(words, tag, !words.every((node) => spaces(node) || markAt(node, tag)));
      const end = words[words.length - 1];
      return rangeOf([words[0], 0], [end, end.length]);
    });
  };

  // ---------------------------------------------------------------- links
  // The Family's own link, which only the Placeholder list puts in: as a
  // link's address, or written out among the words.
  const isOwn = (address) => /\{\{\s*family_(url|code)\s*\}\}/.test(address || "");
  const holdsOwn = (links, range) => links.some((link) => link && isOwn(link.getAttribute("href")))
    || Boolean(range && /\{\{\s*family_url\s*\}\}/.test(range.toString()));
  // Chosen words without the spaces and line breaks at their ends, which a
  // double click may take; null when there is nothing else.
  const trimmed = (range) => {
    const part = (node) => [node === range.startContainer ? range.startOffset : 0,
      node === range.endContainer ? range.endOffset : node.length];
    const words = (node) => node.data.slice(...part(node));
    const full = leavesIn(range).filter((node) => (
      isText(node) ? words(node).trim() : node.nodeName === "IMG"));
    if (!full.length) return null;
    const [first, end] = [full[0], full[full.length - 1]];
    const [parent, at] = isText(end) ? [] : placeOf(end);
    return rangeOf(
      isText(first) ? [first, part(first)[0] + words(first).search(/\S/)] : placeOf(first),
      isText(end) ? [end, part(end)[0] + words(end).trimEnd().length] : [parent, at + 1]);
  };
  // What the Link tool does with a selection: {why} where it can do nothing,
  // as in a button, which is the Button tool's; else the ``link`` to change, if
  // the choice is all in one, the ``image`` the link is on, if it is on one, and
  // the ``range`` of the words to link, which takes in the whole of any other
  // link it touches. No range: ask for words.
  const linkPlan = (chosen) => {
    if (!chosen.collapsed && partIn(chosen)) return {why: "part"};
    const image = tool("image") ? pictureIn(chosen) : null;
    const at = image ? aroundNode(image) : grow(settle(chosen.cloneRange()));
    const range = at.collapsed ? null : trimmed(at);
    // An image chosen with a space or an empty line beside it is that image.
    const alone = !image && range && tool("image") && pictureIn(range);
    if (alone) return linkPlan(aroundNode(alone));
    const leaves = range ? leavesIn(range) : [at.startContainer];
    const lines = new Set(leaves.map(lineOf));
    if (lines.size > 1) return {why: "lines"};
    const [line] = lines;
    if (line?.hasAttribute(BUTTON)) {
      return {why: isOwn(line.getAttribute(BUTTON)) ? "family" : "button"};
    }
    const links = [...new Set(leaves.map(linkRound))];
    if (holdsOwn(links, range)) return {why: "family"};
    const [link] = links;
    if (link && links.length === 1) return {link, image, range};
    links.filter(Boolean).forEach((other) => {
      if (range.comparePoint(...placeOf(other)) < 0) range.setStartBefore(other);
      const [parent, index] = placeOf(other);
      if (range.comparePoint(parent, index + 1) > 0) range.setEndAfter(other);
    });
    // Several images and no words: nothing would name the link.
    if (range && !image && !range.toString().trim()) return {why: "images"};
    return {image, range};
  };
  const linkTo = (href, ...nodes) => {
    const link = make("a", ...nodes);
    link.setAttribute("href", href);
    link.setAttribute("rel", "noopener noreferrer");
    return link;
  };
  // Bring a link out of the bold or italic round it, which goes inside it.
  const raise = (link) => {
    for (let mark = link.parentElement; /^(STRONG|EM)$/.test(mark.nodeName);
      mark = link.parentElement) {
      isolate(link, mark);
      const own = mark.cloneNode(false);
      own.append(...link.childNodes);
      link.append(own);
      mark.replaceWith(link);
    }
  };
  const describe = (image, alt) => { if (image) image.setAttribute("alt", alt); };
  const around = ({image, link}) => {
    if (image) return aroundNode(image);
    const range = document.createRange();
    range.selectNodeContents(link);
    return range;
  };
  // The chosen words, or the image, become a link, and stay chosen.
  const linkWords = ({href, alt}) => change("", (chosen) => {
    const {range, image, why} = linkPlan(chosen);
    if (why || !range) return null;
    const link = linkTo(href, range.extractContents());
    range.insertNode(link);
    link.querySelectorAll("a").forEach(unwrap);
    raise(link);
    describe(image, alt);
    return around({image, link});
  });
  // New words with a link, at the caret, which then stands after them; after
  // the button, or an image on a line of its own, in a paragraph that follows.
  const insertLink = ({href, words}) => {
    change("", (range) => {
      range.collapse(false);
      const at = grow(settle(range));
      const link = linkTo(href, words);
      const own = ownLine(at.startContainer);
      if (own.hasAttribute(BUTTON) || pictureLine(own)) topOf(own).after(make("p", link));
      else {
        const mark = document.createTextNode("");
        at.insertNode(mark);
        put(mark, "");
        const old = linkRound(mark);
        if (old) old.after(link);
        else mark.replaceWith(link);
        raise(link);
      }
      const [parent, index] = placeOf(link);
      return rangeOf([parent, index + 1]);
    });
    reveal();
  };
  // Another address for the link, or none, its words as they were. A bold link
  // alone in its paragraph that was no button (it has a title, or an address
  // that opens nothing) must not become one with its new address.
  const changeLink = ({href, alt, remove}) => change("", (chosen) => {
    const {link, image} = linkPlan(chosen);
    if (!link) return null;
    if (remove) {
      return keep(image ? aroundNode(image) : chosen, (moved) => {
        moved.set(link, link.parentNode);
        unwrap(link);
      });
    }
    if (link.getAttribute("href") !== href) {
      link.setAttribute("href", href);
      link.removeAttribute("title"); // it spoke of the old address
    }
    describe(image, alt);
    if (!buttonLink(ownLine(link))) return image ? aroundNode(image) : chosen;
    return keep(chosen, () => raise(link)) || around({link});
  });

  // ------------------------------------------------------ headings and lists
  // A list item's later neighbours, in a list of their own after it.
  const splitAfter = (item) => {
    const list = item.parentElement;
    const rest = [];
    for (let next = item.nextSibling; next; next = next.nextSibling) rest.push(next);
    if (!rest.some((node) => node.nodeName === "LI")) return;
    list.after(make(list.nodeName, ...rest));
  };
  const dropEmpty = (list) => { if (!list.querySelector(":scope > li")) list.remove(); };
  // Take an item out of its list, and out of any list around that one: it
  // becomes a paragraph, with the items before and after it still lists.
  const liftItem = (item, moved) => {
    for (;;) {
      const list = item.parentElement;
      splitAfter(item);
      list.after(item);
      dropEmpty(list);
      const outer = item.parentElement;
      if (outer.nodeName !== "LI") break;
      const rest = [];
      for (let next = item.nextSibling; next; next = next.nextSibling) rest.push(next);
      outer.after(item);
      item.append(...rest);
    }
    const own = make("p");
    const nodes = [...item.childNodes];
    item.before(own);
    nodes.filter((node) => !isBlock(node)).forEach((node) => own.append(node));
    const blocks = nodes.filter(isBlock);
    item.after(...blocks);
    item.remove();
    // An item that held a paragraph of its own already has its line.
    const whole = blank(own.childNodes) && blocks[0]?.nodeName === "P" ? blocks[0] : own;
    if (whole !== own) own.remove();
    moved.set(item, whole);
    return whole;
  };
  const toggleLines = (work) => change("", (range) => {
    const lines = linesIn(range).filter((node) => !buttonLink(node) && !pictureLine(node));
    return lines.length ? keep(range, (moved) => work(lines, moved)) || atEnd() : null;
  });
  const toggleHeading = (tag) => toggleLines((lines, moved) => {
    const want = lines.every((node) => node.nodeName === tag) ? "P" : tag;
    lines.forEach((node) => {
      const item = node.closest("li");
      const own = inTree(item) ? liftItem(item, moved) : node;
      if (tree.contains(own) && own.nodeName !== want) swap(own, want, moved);
    });
  });
  const toggleList = (tag) => toggleLines((lines, moved) => {
    const items = [...new Set(lines.map((node) => {
      const item = node.closest("li");
      return inTree(item) ? item : node;
    }))];
    if (items.every((node) => node.nodeName === "LI" && node.parentElement.nodeName === tag)) {
      items.forEach((item) => liftItem(item, moved));
      return;
    }
    const made = [];
    items.forEach((node) => {
      const list = make(tag);
      if (node.nodeName === "LI") {
        const old = node.parentElement;
        if (old.nodeName === tag) return;
        splitAfter(node);
        old.after(list);
        list.append(node);
        dropEmpty(old);
      } else {
        const item = make("li", ...node.childNodes);
        moved.set(node, item);
        list.append(item);
        node.replaceWith(list);
      }
      made.push(list);
    });
    // New items beside a list of the same kind join it.
    made.forEach((list) => {
      [list.previousElementSibling, list.nextElementSibling].forEach((near, after) => {
        if (near?.nodeName !== tag || !tree.contains(list)) return;
        const between = after ? list.nextSibling : near.nextSibling;
        if (between !== (after ? near : list) && !spaces(between)) return;
        if (after) list.append(...near.childNodes);
        else list.prepend(...near.childNodes);
        near.remove();
      });
    });
  });

  // -------------------------------------------------------------- inserting
  // The words, breaks and images in a range.
  const leavesIn = (range) => {
    const walker = document.createTreeWalker(tree, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT);
    const found = [];
    while (walker.nextNode()) {
      const node = walker.currentNode;
      const leaf = isText(node) ? node.length : node.nodeName === "BR" || node.nodeName === "IMG";
      if (leaf && range.intersectsNode(node)
        && !(node === range.startContainer && range.startOffset === node.length)
        && !(node === range.endContainer && !range.endOffset)) found.push(node);
    }
    return found;
  };
  const placeOf = (node) => [node.parentNode, [...node.parentNode.childNodes].indexOf(node)];
  const breaksIn = (node) => [...node.querySelectorAll("br")].filter((found) => lineOf(found) === node);
  // A caret before a line's first word, inside whatever tags hold it.
  const startOf = (node) => {
    const [first] = leavesIn(wordsRange(node));
    return rangeOf(!first ? [node, 0] : isText(first) ? [first, 0] : placeOf(first));
  };
  // A selection as the lines have it, however the browser gave it: a caret
  // stands in a line, and chosen words run from the first to the last of them,
  // inside whatever tags hold them, so the words put in their place take those
  // tags (the button's link above all). A line the selection only touches, as
  // a triple click does the next one, is not in it.
  const settle = (range) => {
    // Not among a line's own words: in a list or the text itself, or after
    // the list inside an item.
    const stands = (node, offset) => (isText(node)
      || ![...node.childNodes].slice(0, offset).some(isBlock) ? ownLine(node) : null);
    const from = stands(range.startContainer, range.startOffset);
    const to = stands(range.endContainer, range.endOffset);
    if (range.collapsed) {
      if (from) {
        // Never after a line's closing <br>, where no caret shows and
        // Chromium writes an input method's first letter twice.
        const closing = leavesIn(wordsRange(from)).pop();
        return closing?.nodeName === "BR" && range.comparePoint(...placeOf(closing)) < 0
          ? rangeOf(placeOf(closing)) : range;
      }
      const next = allLines().find((node) => range.comparePoint(node, 0) >= 0);
      return next ? startOf(next) : atEnd();
    }
    const chosen = leavesIn(range);
    if (!chosen.length) {
      if (from && to) return range;
      range.collapse(Boolean(from));
      return settle(range);
    }
    const [first, end] = [chosen[0], chosen[chosen.length - 1]];
    if (!from || lineOf(first) === from) {
      range.setStart(...(isText(first) ? [first, first === range.startContainer ? range.startOffset : 0]
        : placeOf(first)));
    }
    if (isText(end)) {
      range.setEnd(end, end === range.endContainer ? range.endOffset : end.length);
    } else range.setEndAfter(end);
    return range;
  };
  // Remove what a removal emptied: lists, quotes and items with nothing left.
  const prune = (node, spared) => {
    for (let at = node; at !== tree && blank(at.childNodes) && !at.contains(spared);) {
      const parent = at.parentNode;
      at.remove();
      at = parent;
    }
  };
  // Take the chosen words away: the one place where words are replaced.
  // Returns an empty text to write in, where they began, inside the tags that
  // held them. What is left of the last line joins the first, except that the
  // green button is never joined to another line: each keeps its own words.
  // Only a selection that holds the whole button and reaches another line
  // takes the button with it.
  const cut = (range) => {
    let first = ownLine(range.startContainer);
    const lines = [...new Set([...leavesIn(range).map(lineOf), ownLine(range.endContainer)])]
      .filter((node) => node !== first);
    const mark = document.createTextNode("");
    range.insertNode(mark);
    const whole = lines.length && first.hasAttribute(BUTTON) && blank(beside(mark, false));
    range.setStartAfter(mark);
    range.deleteContents();
    if (whole) {
      const plain = make("p", mark);
      first.replaceWith(plain);
      first = plain;
    }
    const link = first.hasAttribute(BUTTON) && first.querySelector("a");
    if (link && !link.contains(mark)) {
      if (mark.compareDocumentPosition(link) & Node.DOCUMENT_POSITION_FOLLOWING) link.prepend(mark);
      else link.append(mark);
    }
    lines.forEach((node) => {
      if (!tree.contains(node)) return;
      const words = wordsOf(node);
      if (!blank(words)) {
        if (link || node.hasAttribute(BUTTON)) return;
        const inner = [...first.childNodes].find(isBlock) || null;
        words.forEach((child) => first.insertBefore(child, inner));
      }
      // A list in an item that goes stays, its items in the item's place.
      const parent = node.parentNode;
      node.replaceWith(...[...node.childNodes].filter(isBlock)
        .flatMap((child) => (isList(child) ? [...child.childNodes] : [make("li", child)])));
      prune(parent, mark);
    });
    // Bold or a link whose words are all gone goes with them.
    [...tree.querySelectorAll("strong, em, a")].reverse().forEach((node) => {
      if (!node.contains(mark) && !node.textContent && !node.querySelector("br, img")
        && !node.closest(`[${BUTTON}]`)) node.remove();
    });
    return mark;
  };
  // A blank line's closing <br> makes way for its first words.
  const put = (mark, words) => {
    const own = ownLine(mark);
    if (breaksIn(own).length === 1 && blank(wordsOf(own))) breaksIn(own)[0].remove();
    mark.data = words;
    return [mark, words.length];
  };
  // Words in place of the chosen ones (or of ``from``), or at the caret. What
  // is pending for the words typed next goes to them.
  const insertWords = (words, kind, {letters = false, from = null} = {}) => change(kind, (range) => {
    const marks = marksIn(pending);
    const mark = cut(grow(settle(range), letters && !marks.length));
    const caret = put(mark, words);
    if (!ownLine(mark).hasAttribute(BUTTON)) {
      if (pending?.link) relink(mark, pending.link);
      marks.forEach((tag) => setMark([mark], tag, pending[tag]));
    }
    return rangeOf(caret);
  }, {from, wrote: true});
  // Where a removal emptied a mark the caret leaves it, and what is typed
  // next takes the mark again, as it does in every editor.
  const leaveMarks = (mark) => {
    const kept = {};
    for (let node = mark.parentNode; !isBlock(node) && !node.textContent
      && !node.querySelector("img") && !node.closest(`[${BUTTON}]`); node = mark.parentNode) {
      if (node.nodeName !== "A") kept[node.nodeName.toLowerCase()] = true;
      node.replaceWith(mark);
    }
    if (Object.keys(kept).length) pending = kept;
  };
  // Remove button, and Delete in one already emptied, take the button itself
  // away and leave its line.
  const dropButton = () => change("", (range) => {
    const plain = make("p", make("br"));
    linesIn(range)[0].replaceWith(plain);
    return rangeOf([plain, 0]);
  });
  // Delete the chosen words, or what a key would delete (``from``). A link
  // with words left takes what is typed next, like the words deleted. One with
  // none goes, unless an input method is about to write in its place
  // (``open``).
  const erase = (kind, options) => change(kind, (range) => {
    const exact = options?.from && ownLine(range.startContainer) && ownLine(range.endContainer);
    const chosen = grow(exact ? range : settle(range), true);
    const end = ownLine(chosen.endContainer);
    // A blank line goes, rather than take in the next one's words: that one
    // may be a heading, or the button.
    const dropBlank = (line) => {
      if (line === end || line.contains(end) || !tree.contains(end) || !blank(line.childNodes)
        || line.hasAttribute(BUTTON)) return false;
      const parent = line.parentNode;
      line.remove();
      prune(parent, end);
      return true;
    };
    if (exact && dropBlank(ownLine(chosen.startContainer))) return startOf(end);
    const link = linkOf(leavesIn(chosen)[0]);
    const mark = cut(chosen);
    const first = ownLine(mark);
    leaveMarks(mark);
    if (dropBlank(first)) return startOf(end);
    if (link && (options?.open || markAt(mark, "a"))) pending = {...pending, link};
    fill(first);
    // A row emptied at the line's end shows with a closing <br>, as after
    // Shift+Enter.
    const leaves = leavesIn(wordsRange(first));
    const after = leaves.filter((node) => mark.compareDocumentPosition(node)
      & Node.DOCUMENT_POSITION_FOLLOWING);
    if (!after.length && leaves.pop()?.nodeName === "BR") mark.after(make("br"));
    return rangeOf([mark, 0]);
  }, options);
  // A new line or row begun at a link's end is not the link's, though Bold
  // goes on there.
  const endLink = () => {
    const marks = marksIn(pending);
    pending = marks.length ? Object.fromEntries(marks.map((tag) => [tag, pending[tag]])) : null;
  };
  const leaveLink = (mark) => {
    const link = mark.parentElement.closest("a");
    if (!inTree(link)) return;
    const rest = rangeOf(placeOf(mark), [link, link.childNodes.length]);
    if (blank(rest.cloneContents().childNodes)) link.after(mark);
  };
  // A line break (<br>) in the line, for Shift+Enter. At the line's end it
  // takes a second one, which shows the new row and is never stored. The
  // green button is one line, so there it does nothing.
  const insertBreak = () => {
    endLink();
    change("", (range) => {
      const chosen = grow(settle(range));
      if (ownLine(chosen.startContainer).hasAttribute(BUTTON)) return null;
      const mark = cut(chosen);
      leaveMarks(mark);
      leaveLink(mark);
      put(mark, "");
      const next = make("br");
      mark.after(next);
      if (blank(beside(next, true))) next.after(make("br"));
      return rangeOf([next.parentNode, [...next.parentNode.childNodes].indexOf(next) + 1]);
    });
    reveal();
  };
  // What follows a place in its line (or item), in a new one after it.
  const splitLine = (mark, own = ownLine(mark)) => {
    const range = document.createRange();
    range.selectNodeContents(own);
    range.setStartAfter(mark);
    const rest = make(own.nodeName, ...range.extractContents().childNodes);
    own.after(rest);
    return rest;
  };
  // Enter: a new line of the same kind, or an ordinary paragraph after a
  // heading. In the button it leaves the words alone, chosen or not, and
  // starts a paragraph after it (before it, with the caret at its start).
  const insertLine = () => {
    endLink();
    change("", (range) => {
      const chosen = grow(settle(range));
      const own = ownLine(chosen.startContainer);
      if (own.hasAttribute(BUTTON) && own === ownLine(chosen.endContainer)) chosen.collapse(false);
      const mark = cut(chosen);
      const line = ownLine(mark);
      const after = !blank(beside(mark, true));
      const fresh = make("p", make("br"));
      if (line.hasAttribute(BUTTON)) {
        if (after && blank(beside(mark, false))) {
          line.before(fresh);
          return rangeOf([mark, 0]);
        }
        line.after(fresh);
        return rangeOf([fresh, 0]);
      }
      const marks = ["strong", "em"].filter((tag) => markAt(mark, tag));
      if (!after && /^H[23]$/.test(line.nodeName)) {
        line.after(fresh);
        return rangeOf([fresh, 0]);
      }
      // A paragraph in a list item takes the item with it.
      const item = line.parentNode.nodeName === "LI" ? line.parentNode : line;
      const rest = splitLine(mark, item);
      if (!after && marks.length) pending = Object.fromEntries(marks.map((tag) => [tag, true]));
      return startOf(item === line ? rest : rest.firstElementChild);
    });
    reveal();
  };
  // Enter in an item that holds only an empty paragraph leaves the list.
  const leaveList = () => {
    toggleLines(([line], moved) => liftItem(line.parentElement, moved));
    reveal();
  };
  // Pasted text keeps its lines: a blank line starts a new paragraph (or a
  // new item in a list) and a single line break, which Word copies as a
  // vertical tab, is a <br>; in the button it is all one line. Only text and
  // the content's own tags are made, never parsed markup.
  const paste = (pasted) => {
    stepOff();
    // A part of this page that the text doesn't hold comes along, once, in a
    // paragraph of its own; not into a list or a button, which take none.
    const held = new Set(partsIn(pane).map(partOf));
    const into = current() && ownLine(current().startContainer);
    const takes = !into || (into.parentElement === tree && into.nodeName === "P" && !buttonLink(into));
    let left = false;
    const text = pasted.replace(PART, (words, name) => {
      if (takes && !held.has(name) && partTools.some(({dataset}) => dataset.part === name)) {
        held.add(name);
        return `\n\n${partToken(name)}\n\n`;
      }
      left = true;
      return "";
    });
    if (left && !text.trim()) { say(reason("pasted").textContent); return; }
    const parts = text.replace(/\r\n?|\v/g, "\n").replace(/^\n+|\n+$/g, "").split(/\n[ \t]*\n\s*/);
    if (!parts[0]) return;
    const oneLine = parts.length === 1 && !parts[0].includes("\n");
    pending = null;
    change("", (range) => {
      const mark = cut(grow(settle(range), oneLine && !range.collapsed));
      const own = ownLine(mark);
      if (own.hasAttribute(BUTTON)) {
        return rangeOf(put(mark, parts.join(" ").replace(/\n/g, " ")));
      }
      let caret = mark;
      const rows = (part) => part.split("\n").forEach((words, row) => {
        if (row) {
          const next = document.createTextNode("");
          caret.after(make("br"), next);
          caret = next;
        }
        caret.data = words;
      });
      put(mark, "");
      if (parts.length === 1) {
        rows(parts[0]);
        return rangeOf([caret, caret.length]);
      }
      const rest = splitLine(mark);
      rows(parts[0]);
      let end = rest.previousSibling;
      parts.slice(1).forEach((part) => {
        const next = make(end.nodeName === "LI" ? "li" : "p", document.createTextNode(""));
        end.after(next);
        end = next;
        caret = next.firstChild;
        rows(part);
      });
      end.append(...rest.childNodes);
      rest.remove();
      return rangeOf([caret, caret.length]);
    }, {wrote: true});
    if (left) say(reason("pasted").textContent);
    reveal();
  };
  // The whole paragraph, heading, list or quote that a line is in.
  const topOf = (line) => {
    let top = line;
    while (top.parentElement !== tree) top = top.parentElement;
    return top;
  };
  // The caret in the line after one just put in, which is made if need be.
  const goOn = (line) => {
    const next = line.nextElementSibling;
    if (next?.nodeName === "P" && !buttonLink(next) && !pictureLine(next)) return startOf(next);
    const fresh = make("p", make("br"));
    line.after(fresh);
    return rangeOf([fresh, 0]);
  };
  // What the Button tool does with a selection: {why} where it can do nothing;
  // the ``button`` to change, its line, if the choice is in one; else the
  // ``range`` of the words that become the button's, with the ``link`` among
  // them, whose address it starts with. No range, as at an image: ask for words.
  const buttonPlan = (chosen) => {
    const [line, ...more] = linesIn(chosen);
    if (line?.hasAttribute(BUTTON) && !more.length) {
      return isOwn(line.getAttribute(BUTTON)) ? {why: "own"} : {button: line};
    }
    if (chosen.collapsed || imageIn(chosen)) return {};
    const range = trimmed(grow(settle(chosen.cloneRange())));
    if (!range) return {};
    const leaves = leavesIn(range);
    if (new Set(leaves.map(lineOf)).size > 1
      || leaves.some((node) => node.nodeName === "IMG")) return {why: "words"};
    const links = [...new Set(leaves.map(linkRound).filter(Boolean))];
    return holdsOwn(links, range) ? {why: "family"}
      : {range, link: links.length === 1 ? links[0] : null};
  };
  // A button on a line of its own, after all of the paragraph, heading, list or
  // quote the caret is in, and in place of one left empty. Words chosen for it
  // move onto it, so they leave the text; with other words typed in the dialog
  // the text keeps its own. The caret goes to the next line or, with
  // ``chosen``, the new words are chosen, so that the next thing typed replaces
  // them.
  const insertButton = ({href, words}, {chosen = false} = {}) => {
    change("", (range) => {
      // Without a choice there is nothing to refuse: at the text's end, where
      // it goes before a caret is placed, the Family's own button may stand.
      const plan = chosen || range.collapsed ? {} : buttonPlan(range);
      if (plan.why) return null;
      const moved = plan.range && read(plan.range) === words.replace(/\s+/g, " ").trim();
      const mark = moved ? cut(plan.range) : null;
      const at = plan.range || range;
      at.collapse(false);
      const own = ownLine(mark || settle(at).startContainer);
      if (mark) {
        // One space is left where the words stood, not two.
        const parts = texts(own).filter((node) => node.data || node === mark);
        const at = parts.indexOf(mark);
        const after = parts[at + 1];
        if (after && (!at || parts[at - 1].data.endsWith(" "))) after.data = after.data.replace(/^ /, "");
      }
      const line = make("p", make("strong", linkTo(href, words)));
      topOf(own).after(line);
      prune(own);
      const [word] = texts(line);
      return chosen ? rangeOf([word, 0], [word, word.length]) : goOn(line);
    });
    reveal();
  };
  // The button the caret is in: other words or another address.
  const changeButton = ({href, words}) => change("", (range) => {
    const {button} = buttonPlan(range);
    if (!button) return null;
    button.setAttribute(BUTTON, href);
    button.replaceChildren(make("strong", linkTo(href, words)));
    const [word] = texts(button);
    return rangeOf([word, word.length]);
  });

  // An image on a line of its own at the caret, which then starts the next
  // line. Within a paragraph that line parts it. A heading, a list and a
  // button stay whole, and the image comes after them: a picture in one
  // would turn the button into a link, and an email's heading into a picture.
  const insertPicture = (image) => placeImage(() => picture(image));
  const placeImage = (drawn) => {
    change("", (range) => {
      range.collapse(false);
      const at = grow(settle(range));
      const line = make("p", drawn());
      const own = ownLine(at.startContainer);
      if (own.nodeName !== "P" || own.hasAttribute(BUTTON) || own.closest("li")) {
        topOf(own).after(line);
      } else if (blank(own.childNodes)) own.replaceWith(line);
      else {
        const mark = document.createTextNode("");
        at.insertNode(mark);
        if (blank(beside(mark, false))) {
          own.before(line);
          return rangeOf([mark, 0]);
        }
        if (!blank(beside(mark, true))) {
          const rest = splitLine(mark);
          own.after(line);
          return startOf(rest);
        }
        own.after(line);
      }
      return goOn(line);
    });
    reveal();
  };
  // The Form part tool: the part goes to the caret, from wherever it is.
  const placePart = (button) => {
    const old = partsIn(pane).find((node) => partOf(node) === button.dataset.part);
    const at = current();
    if (old && at && ownLine(at.endContainer)?.contains(old)) return;
    placeImage(() => {
      const there = partsIn(tree).find((node) => partOf(node) === button.dataset.part);
      if (there) lineOf(there).remove();
      return partImage(button);
    });
    say(old ? button.dataset.moved : button.dataset.inserted);
  };
  // A key that writes, a paste or a placeholder leaves a chosen part where it is
  // and goes after it.
  const stepOff = () => {
    const range = current();
    if (!range || range.collapsed || !partIn(range)) return false;
    range.collapse(false);
    select(range);
    last = pathsOf(range);
    return true;
  };
  // Delete or Backspace on a part, or from the line beside it: the part goes with
  // its line, and the lines round it stay as they are.
  const dropPart = (name) => change("", (range) => {
    lineOf(partsIn(tree).find((node) => partOf(node) === name)).remove();
    return range;
  });
  // The chosen image, changed where it stands, and still chosen.
  const changePicture = (image) => change("", (range) => {
    const old = pictureIn(range);
    if (!old) return null;
    const fresh = picture(image);
    old.replaceWith(fresh);
    return aroundNode(fresh);
  });
  const aroundNode = (node) => {
    const range = document.createRange();
    range.selectNode(node);
    return range;
  };
  // A double click on an image, or on a tool, opens its dialog with the first
  // click, and one on Add link closes it. The rest of it lands on whatever is
  // there now, Remove or an image for one, and must do nothing: until a first
  // click of its own, the dialog, or the page after it, takes no later one, nor
  // a tap sooner than anyone could mean it.
  let turned = null;
  const turn = (open) => { turned = {open, at: performance.now()}; };
  document.addEventListener("click", (event) => {
    if (!turned || !(event.target instanceof Element)
      || Boolean(event.target.closest("dialog")) !== turned.open) return;
    if (event.detail > 1
      || (event.pointerType === "touch" && performance.now() - turned.at < 500)) {
      event.preventDefault();
      event.stopImmediatePropagation();
    } else if (event.detail) turned = null;
  }, true);
  // Open a tool's dialog for a place in the text, and go on with its answer.
  // The dialog takes the focus, and as it closes a browser may put the caret
  // at the text's start, so the choice is put back here. Cancelled, the focus
  // goes back to the tool if that had it. ``finish`` makes the change and
  // returns what to say of it.
  const ask = (name, dialogs, about, range, finish) => {
    const button = tool(name);
    const onTool = document.activeElement === button;
    const paths = pathsOf(range);
    turn(true);
    dialogs.open(about, (answer, note) => {
      turn(false);
      pane.focus({preventScroll: true});
      last = paths;
      select(rangeOf(...paths.map(pointAt)));
      if (!answer) {
        if (onTool) button.focus();
        say(note ? button.dataset[note] : told && reason(told).textContent);
        return;
      }
      pending = null;
      say(button.dataset[finish(answer)]);
    });
  };
  // The Image tool: the dialog for the chosen image, or for a new one. Before
  // the reader has placed a caret no image is chosen, even where the text ends
  // with one.
  const editPicture = () => {
    const placed = current();
    const range = placed || atEnd();
    const old = placed && pictureIn(range);
    const shown = old && {
      slug: /file\.([a-z0-9-]+)/.exec(old.getAttribute("data-source") || "")?.[1] || "",
      url: old.getAttribute("src"), alt: old.getAttribute("alt"),
      width: Number(old.getAttribute("width")) || 0, linked: markAt(old, "a")
    };
    ask("image", window.ParishImageDialog, shown, old ? aroundNode(old) : range, (image) => {
      if (image.remove) erase("");
      else if (old) changePicture(image);
      else insertPicture(image);
      return image.remove ? "removed" : old ? "changed" : "inserted";
    });
  };
  // Words as they read: a line break is a space between two of them.
  const read = (from) => {
    const held = from instanceof Range ? from.cloneContents() : from.cloneNode(true);
    held.querySelectorAll("br").forEach((end) => end.replaceWith(" "));
    return held.textContent.replace(/\s+/g, " ").trim();
  };
  // The Link tool: the dialog for the link the choice is in, or for a new one
  // on the chosen words or image, or with words of its own.
  const editLink = () => {
    const placed = current();
    const {link, image, range} = placed ? linkPlan(placed) : {};
    ask("link", window.ParishLinkDialog, {
      href: link?.getAttribute("href") || "",
      words: image || !(link || range) ? null : read(link || range),
      alt: image ? image.getAttribute("alt") || "" : null
    }, image ? aroundNode(image) : placed || atEnd(), (answer) => {
      if (link) changeLink(answer);
      else if (range) linkWords(answer);
      else insertLink(answer);
      return answer.remove ? "removed" : link ? "changed" : "inserted";
    });
  };
  // The Button tool: the dialog for the button the caret is in, or for a new
  // one, which starts with the chosen words.
  const editButton = () => {
    const placed = current();
    const {button, range, link} = placed ? buttonPlan(placed) : {};
    const from = button || range;
    ask("button", window.ParishLinkDialog, {
      href: button?.getAttribute(BUTTON) || link?.getAttribute("href") || "",
      button: {words: from ? read(from) : "", old: Boolean(button)}
    }, placed || atEnd(), (answer) => {
      if (answer.remove) dropButton();
      else if (button) changeButton(answer);
      else insertButton(answer);
      return answer.remove ? "removed" : button ? "changed" : "inserted";
    });
  };

  // ------------------------------------------------------------- the tools
  const toolbar = frame.querySelector("[role=toolbar]");
  const tools = [...toolbar.querySelectorAll("[data-editor-tool]")];
  const tool = (name) => tools.find((button) => button.dataset.editorTool === name);
  const busy = () => visual.getAttribute("aria-busy") === "true";
  const locked = () => pane.getAttribute("contenteditable") === "false";
  // An unavailable tool keeps its place and its focus, with its reason as
  // its description; pressing it says the reason on the status line
  // (UI-R-013).
  const hold = (button, why) => {
    if (why) {
      button.setAttribute("aria-disabled", "true");
      button.setAttribute("aria-describedby", reason(why).id);
      button.dataset.held = why;
    } else {
      button.removeAttribute("aria-disabled");
      button.removeAttribute("aria-describedby");
      delete button.dataset.held;
    }
  };
  let told = "";
  const show = () => {
    const range = current();
    const lines = range ? linesIn(range) : [];
    const free = lines.filter((node) => !buttonLink(node) && !pictureLine(node));
    const onButton = lines.length > 0 && !free.length && lines.some(buttonLink);
    // On an image alone, like the button, the tools for words do nothing.
    const onImage = (lines.length > 0 && !free.length)
      || (range && !range.collapsed && imageIn(range));
    const on = range && tool("button") ? buttonPlan(range) : {};
    const why = onButton ? (on.why === "own" ? "own" : "button")
      : range && partIn(range) ? "part" : onImage ? "image" : "";
    const wait = locked() ? "updating" : "";
    const marked = (tag) => {
      if (!range) return false;
      if (range.collapsed) return Boolean(pending?.[tag] ?? markAt(range.startContainer, tag));
      const words = texts(pane).filter((node) => node.length && !spaces(node)
        && range.intersectsNode(node) && (onButton || !buttonLink(ownLine(node)))
        && !(node === range.startContainer && range.startOffset === node.length)
        && !(node === range.endContainer && !range.endOffset));
      return words.length > 0 && words.every((node) => markAt(node, tag));
    };
    const inList = (tag) => free.length > 0 && free.every((node) => {
      const item = node.closest("li");
      return inTree(item) && item.parentElement.nodeName === tag;
    });
    const states = {
      bold: marked("strong"), italic: marked("em"),
      h2: free.length > 0 && free.every((node) => node.nodeName === "H2"),
      h3: free.length > 0 && free.every((node) => node.nodeName === "H3"),
      ul: inList("UL"), ol: inList("OL")
    };
    Object.entries(states).forEach(([name, on]) => {
      tool(name).setAttribute("aria-pressed", String(on));
      hold(tool(name), wait || why);
    });
    hold(tool("placeholder"), wait);
    if (tool("image")) hold(tool("image"), wait);
    const there = partsIn(pane).map(partOf);
    partTools.forEach((button) => hold(button, wait));
    visual.querySelectorAll("[data-editor-part-end]").forEach((node) => {
      node.hidden = there.includes(node.dataset.editorPartEnd);
    });
    const plan = range && !wait ? linkPlan(range) : {};
    hold(tool("link"), wait || plan.why || "");
    if (tool("button")) hold(tool("button"), wait || on.why || "");
    hold(tool("undo"), wait || (place ? "" : "undo"));
    hold(tool("redo"), wait || (place < history.length - 1 ? "" : "redo"));
    // In a button, or at an image, the line says why, as the caret comes, and
    // in a link what Link does; it clears as the caret leaves. So does the
    // reason Link or Button was refused for (use, below), which stays until then.
    const hint = told && [plan.why, on.why].includes(told) ? told
      : why === "image" && plan.link ? "linked" : why || (plan.link ? "link" : "");
    if (hint && !wait) {
      if (told !== hint) say(reason(hint).textContent);
      told = hint;
    } else if (told) {
      say("");
      told = "";
    }
  };
  const press = {
    bold: () => toggleMark("strong"), italic: () => toggleMark("em"),
    h2: () => toggleHeading("H2"), h3: () => toggleHeading("H3"),
    ul: () => toggleList("UL"), ol: () => toggleList("OL"),
    undo: () => step(-1), redo: () => step(1), image: editPicture, link: editLink,
    button: editButton,
    placeholder: () => (menu.hidden ? openMenu() : closeMenu(true))
  };
  const use = (name) => {
    // A browser may not have reported the newest selection yet.
    last = pathsNow() || last;
    show();
    const why = tool(name).dataset.held;
    if (why) {
      told = ["undo", "redo", "updating"].includes(why) ? "" : why;
      say(reason(why).textContent);
      return;
    }
    if (name !== "placeholder") closeMenu(false);
    if (!told) say("");
    if (press[name]) press[name]();
    else placePart(tool(name));
  };
  // One Tab stop, with the arrow keys between the tools (the ARIA toolbar
  // pattern); the last tool used keeps it.
  const stop = (button) => tools.forEach((node) => { node.tabIndex = node === button ? 0 : -1; });
  stop(tools[0]);
  toolbar.addEventListener("focusin", (event) => {
    const button = event.target.closest("[data-editor-tool]");
    if (button) stop(button);
  });
  toolbar.addEventListener("keydown", (event) => {
    const at = tools.indexOf(event.target.closest("[data-editor-tool]"));
    if (at < 0 || event.ctrlKey || event.metaKey || event.altKey) return;
    const to = {ArrowRight: (at + 1) % tools.length, ArrowLeft: (at || tools.length) - 1,
      Home: 0, End: tools.length - 1}[event.key];
    if (to === undefined) return;
    event.preventDefault();
    tools[to].focus();
  });
  tools.forEach((button) => {
    // Pressing a tool keeps the selected words selected.
    button.addEventListener("pointerdown", (event) => event.preventDefault());
    button.addEventListener("mousedown", (event) => event.preventDefault());
    button.addEventListener("click", () => use(button.dataset.editorTool));
  });

  // ---------------------------------------------------- the Placeholder list
  const menu = toolbar.querySelector("[data-editor-menu]");
  const entries = [...menu.querySelectorAll("[role=menuitem]")];
  const opener = tool("placeholder");
  // The entry the reader is at is the list's one Tab stop, as a tool is the
  // toolbar's.
  const goTo = (entry) => {
    entries.forEach((node) => { node.tabIndex = node === entry ? 0 : -1; });
    entry?.focus();
  };
  function openMenu() {
    menu.hidden = false;
    opener.setAttribute("aria-expanded", "true");
    menu.scrollTop = 0;
    goTo(entries[0]);
  }
  function closeMenu(back) {
    if (menu.hidden) return;
    menu.hidden = true;
    opener.setAttribute("aria-expanded", "false");
    if (back) opener.focus();
  }
  menu.addEventListener("keydown", (event) => {
    const at = entries.indexOf(event.target);
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      closeMenu(true);
      return;
    }
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      event.target.click();
      return;
    }
    // Tab leaves the list, going on from its button.
    if (event.key === "Tab") { closeMenu(true); return; }
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    const to = {ArrowDown: (at + 1) % entries.length, ArrowUp: (at || entries.length) - 1,
      Home: 0, End: entries.length - 1}[event.key];
    const letter = event.key.length === 1 && event.key !== " " ? event.key.toLowerCase() : "";
    const typed = letter && [...entries.slice(at + 1), ...entries.slice(0, at + 1)]
      .find((node) => node.textContent.trim().toLowerCase().startsWith(letter));
    const next = to === undefined ? typed : entries[to];
    if (!next) return;
    event.preventDefault();
    goTo(next);
  });
  menu.addEventListener("pointerdown", (event) => event.preventDefault());
  menu.addEventListener("click", (event) => {
    const entry = event.target.closest("[role=menuitem]");
    if (!entry) return;
    closeMenu(false);
    pending = null;
    if (entry.dataset.placeholder) {
      stepOff();
      insertWords(`{{ ${entry.dataset.placeholder} }}`, "");
      reveal();
    } else {
      insertButton({href: entry.dataset.buttonHref, words: entry.dataset.buttonText}, {chosen: true});
    }
    say(entry.dataset.done);
  });
  document.addEventListener("pointerdown", (event) => {
    if (!menu.hidden && !menu.contains(event.target) && !opener.contains(event.target)) {
      closeMenu(false);
    }
  });
  menu.addEventListener("focusout", (event) => {
    if (event.relatedTarget && !menu.contains(event.relatedTarget)
      && !opener.contains(event.relatedTarget)) closeMenu(false);
  });

  // ------------------------------------------------------------- shortcuts
  const apple = /Mac|iPhone|iPad/.test(navigator.platform);
  tools.forEach((button) => {
    const keys = button.dataset.keys;
    if (!keys) return;
    const spoken = keys.split(" ").map((key) => `${apple ? "Meta" : "Control"}+${key}`);
    button.setAttribute("aria-keyshortcuts", spoken.join(" "));
    button.title += ` (${spoken[0].replace("Meta+", "⌘").replace("Control", "Ctrl")
      .replace("⌘Shift+", "⇧⌘")})`;
  });
  frame.addEventListener("keydown", (event) => {
    if (event.isComposing || event.altKey
      || !(apple ? event.metaKey && !event.ctrlKey : event.ctrlKey && !event.metaKey)) return;
    const key = event.key.toLowerCase();
    let name = null;
    if (!event.shiftKey) name = {b: "bold", i: "italic", k: "link", z: "undo", y: "redo"}[key];
    else if (key === "z") name = "redo";
    else if (event.code === "Digit7") name = "ol";
    else if (event.code === "Digit8") name = "ul";
    // The content has no underline: the sanitizer would drop it.
    if (key === "u" && !event.shiftKey) event.preventDefault();
    if (!name) return;
    event.preventDefault();
    use(name);
  });

  // --------------------------------------------------------------- typing
  // Enter starts a <p> rather than a <div> where the browser supports it.
  try { document.execCommand("defaultParagraphSeparator", false, "p"); } catch { /* optional */ }
  const FORMATS = {formatBold: "bold", formatItalic: "italic", historyUndo: "undo",
    historyRedo: "redo", insertUnorderedList: "ul", insertOrderedList: "ol", insertLink: "link"};
  let composing = false;
  // Whether the caret moves by a key, which a browser may take behind the
  // tools (reveal, above).
  let moving = false;
  pane.addEventListener("keydown", (event) => { moving = /^(Arrow|Page|Home|End)/.test(event.key); });
  pane.addEventListener("pointerdown", () => { moving = false; });
  // Bold chosen for what is typed next is forgotten as the caret moves.
  const forget = (range) => {
    if (pending && (pending.at[0] !== range.startContainer
      || pending.at[1] !== range.startOffset || !range.collapsed)) pending = null;
  };
  // The words a key, or the browser's autocorrect, is about to take.
  const targetOf = (event, range) => {
    const [found] = event.getTargetRanges?.() || [];
    return found && pane.contains(found.startContainer) && pane.contains(found.endContainer)
      ? rangeOf([found.startContainer, found.startOffset], [found.endContainer, found.endOffset])
      : range;
  };
  pane.addEventListener("beforeinput", (event) => {
    const type = event.inputType || "";
    const range = liveRange();
    if (FORMATS[type] || /^format|^insert(Link|HorizontalRule|FromDrop)/.test(type)) {
      // The browser's own menu: ours instead, or nothing.
      event.preventDefault();
      if (FORMATS[type]) use(FORMATS[type]);
      return;
    }
    if (composing || !range) return;
    // WebKit may keep the caret here when a button takes the focus, and then
    // gives the text a key pressed there (#4499). Only keys: a paste, a cut,
    // the browser's menus and an input method go on as they did. What holds
    // the text is no control: a click beside it focuses <main>, and WebKit
    // types on at the caret.
    const focus = document.activeElement;
    if (focus && !focus.contains(pane) && !pane.contains(focus)
      && /^(insert(Text|Paragraph|LineBreak)$|delete(Content|Word|SoftLine|HardLine))/.test(type)) {
      event.preventDefault();
      return;
    }
    const off = /^insert/.test(type) && event.cancelable && stepOff();
    if (off) range.collapse(false);
    forget(range);
    remember();
    // Only what can't be stopped (an input method's, on some phones), and a
    // letter or a correction at a caret in ordinary words, stay the browser's.
    if (!event.cancelable) return;
    const own = range.collapsed && ownLine(range.startContainer);
    const plain = own && !buttonLink(own);
    let work = null;
    if (type === "insertText" && event.data) {
      if (event.data.includes("\n")) work = () => paste(event.data);
      else if (!plain || pending || off) work = () => insertWords(event.data, "type", {letters: true});
    } else if (type === "insertReplacementText") {
      // Autocorrect writes beside a link, or loses it, in place of its words.
      const target = targetOf(event, range);
      const words = event.data ?? event.dataTransfer?.getData("text/plain");
      if (words && linkOf(leavesIn(target)[0])) {
        work = () => insertWords(words, "", {from: target});
      }
    } else if (type === "insertLineBreak") work = insertBreak;
    else if (type === "insertParagraph") {
      // Enter in an empty list item leaves the list, as each browser does it;
      // none does when the item holds a paragraph.
      const empty = plain && blank(own.childNodes);
      const item = own && own.parentNode;
      // At a chosen image Enter opens it, rather than take it away.
      if (!range.collapsed && pictureIn(range) && tool("image")) work = () => use("image");
      else if (empty && item.nodeName === "LI"
        && blank([...item.childNodes].filter((node) => node !== own))) work = leaveList;
      else if (!empty || own.nodeName !== "LI") work = insertLine;
    } else if (/^delete/.test(type)) {
      if (!range.collapsed) {
        const chosen = partOf(partIn(range));
        work = chosen ? () => dropPart(chosen) : () => erase("delete");
      }
      else {
        // At a caret the browser says what the key would take. It is ours to
        // take where two lines join, which Firefox does losing bold words,
        // where that would break the button or a placeholder's braces, and in
        // a link, so that the next letters are the link's too.
        const target = targetOf(event, range);
        const grown = grow(target, true);
        const ends = [ownLine(target.startContainer), ownLine(target.endContainer)];
        const part = [...leavesIn(target), ...(ends[0] === ends[1] ? [] : ends.map(pictureLine))]
          .map(partOf).find(Boolean);
        if (part) work = () => dropPart(part);
        else if (!plain && own && blank(own.childNodes)) work = dropButton;
        else if (!plain || ends.some(buttonLink) || (ends[0] && ends[1] && ends[0] !== ends[1])
          || grown.toString() !== target.toString() || linkOf(leavesIn(target)[0])) {
          work = () => erase("delete", {from: target});
        }
      }
    }
    if (!work) return;
    event.preventDefault();
    work();
  });
  const typed = (type) => {
    const kind = /^delete/.test(type) ? "delete"
      : /^insert(Text|Composition)/.test(type) ? "type" : "";
    change(kind, (range) => range, {typed: true});
    reveal();
  };
  pane.addEventListener("input", (event) => {
    // While an input method composes, the text is only stored: changing the
    // page under it would break the composition.
    if (composing || event.isComposing) { write(); return; }
    typed(event.inputType || "");
  });
  // Words chosen when an input method starts go first, as for any typing, so
  // that it writes at a caret; the two are one change. A phone's keyboard also
  // takes back a word already written, to correct it: the line's links are
  // remembered, so that a word taken from one goes back in it.
  let links = [];
  // The texts that hold the words written up to the caret. A browser that
  // writes only the letters that differ leaves the others where they were.
  const written = (words, node, end) => {
    const own = isText(node) && ownLine(node) ? texts(ownLine(node)) : [];
    const parts = [];
    let left = words.length;
    for (let at = own.indexOf(node); at >= 0 && left; at -= 1) {
      const stop = own[at] === node ? end : own[at].length;
      const start = Math.max(stop - left, 0);
      if (stop > start) {
        if (stop < own[at].length) own[at].splitText(stop);
        parts.unshift(start ? own[at].splitText(start) : own[at]);
        left -= stop - start;
      }
    }
    return parts.map((part) => part.data).join("") === words ? parts : [];
  };
  const robbed = () => links.find(({node, size}) => !pane.contains(node)
    || node.textContent.length < size)?.link;
  pane.addEventListener("compositionstart", () => {
    composing = true;
    links = [];
    stepOff();
    const range = liveRange();
    if (range) forget(range);
    if (range && !range.collapsed) erase("type", {open: true});
    else {
      links = [...(range && ownLine(range.startContainer)?.querySelectorAll("a") || [])]
        .map((node) => ({node, size: node.textContent.length, link: linkOf(node)}));
      remember();
      const place = range && settle(range);
      if (place !== range) select(place);
    }
  });
  pane.addEventListener("compositionend", (event) => {
    composing = false;
    const words = event.data || "";
    const link = pending?.link || robbed();
    change("type", (range) => {
      const chosen = pending;
      const marks = marksIn(chosen);
      // Given up, its words are still to come; else more may follow them.
      pending = link && {link};
      const parts = range.collapsed ? written(words, range.startContainer, range.startOffset) : [];
      if (!parts.length) return range;
      // A word begun in a link is the link's to its end.
      const whole = link || linkOf(parts[0]);
      if (whole && !ownLine(parts[0]).hasAttribute(BUTTON)) parts.forEach((part) => relink(part, whole));
      marks.forEach((tag) => setMark(parts, tag, chosen[tag]));
      const word = parts[parts.length - 1];
      return rangeOf([word, word.length]);
    }, {typed: true});
  });
  // Shift+Enter is a line break (<br>) inside the paragraph everywhere.
  // Chrome, Firefox and Linux WebKit ask for one (insertLineBreak, above),
  // but macOS WebKit (and presumably Safari) maps Shift+Return to the same
  // "insert newline" command as Return and starts a new paragraph, so the key
  // itself does it (#544). An input method's commit keydown (isComposing, or
  // keyCode 229 in Safari) belongs to the IME.
  pane.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || !event.shiftKey || event.isComposing || event.keyCode === 229
      || event.altKey || event.ctrlKey || event.metaKey || locked()) return;
    event.preventDefault();
    stepOff();
    insertBreak();
  });
  pane.addEventListener("paste", (event) => {
    event.preventDefault();
    if (!locked() && event.clipboardData) paste(event.clipboardData.getData("text/plain"));
  });
  pane.addEventListener("drop", (event) => { event.preventDefault(); });
  pane.addEventListener("click", (event) => {
    if (event.target.closest("a")) event.preventDefault();
    // Choosing an image opens it, to change or remove. It stays chosen when
    // the dialog closes, so Link can then be used on it. A form part has none.
    if (event.target.nodeName !== "IMG" || locked()) return;
    const part = partOf(event.target);
    if (!part && !tool("image")) return;
    select(aroundNode(event.target));
    if (part) return;
    use("image");
  });
  document.addEventListener("selectionchange", () => {
    const range = liveRange();
    if (!range) return;
    last = pathsOf(range);
    if (moving) reveal();
    if (!composing) forget(range);
    show();
  });

  // -------------------------------------------------------- the HTML source
  // While the HTML source is edited the writing area is redrawn from the
  // server's sanitizer (admin:content_plain_text), never from the raw
  // source. It stays visible, dimmed and read-only until the newest request
  // answers: an edit of a stale copy would overwrite the source. The one
  // response also carries the generated plain text, relayed to the
  // plain-text panel as "stewardship:source-preview", and the removed markup
  // in plain words, shown as text.
  const csrf = form.querySelector('input[name="csrfmiddlewaretoken"]');
  // Its status line, under the source's own box so nothing typed in moves.
  const sourceLine = form.querySelector("[data-source-status]");
  const report = (state, more = "") => {
    sourceLine.textContent = `${sourceLine.dataset[state]}${more && " "}${more}`;
  };
  const lock = () => {
    pane.contentEditable = busy() ? "false" : "true";
    closeMenu(false);
    show();
  };
  // Redraw the text above the source's box without moving the box: the page
  // scrolls by what the text grew or shrank (UI-R-011). The browser's own
  // scroll anchoring, which Safari lacks, stands aside meanwhile.
  const redraw = (html) => {
    const root = document.documentElement;
    const before = source.getBoundingClientRect().top;
    root.style.overflowAnchor = "none";
    pane.innerHTML = html;
    prepare();
    paint();
    window.scrollBy({top: source.getBoundingClientRect().top - before, behavior: "instant"});
    window.requestAnimationFrame(() => window.requestAnimationFrame(() => {
      root.style.overflowAnchor = "";
    }));
  };
  let timer = null;
  let controller = null;
  const refresh = async () => {
    controller?.abort();
    controller = new AbortController();
    const request = controller;
    const posted = source.value;
    // A response applies only while it still describes the current source.
    const fresh = () => controller === request && source.value === posted;
    const relay = (text) => form.dispatchEvent(
      new CustomEvent("stewardship:source-preview", {detail: {text}}));
    try {
      const response = await fetch(visual.dataset.previewUrl, {
        method: "POST", credentials: "same-origin", cache: "no-store",
        headers: {"X-CSRFToken": csrf.value, "Accept": "application/json"},
        body: new URLSearchParams({html: posted}), signal: request.signal
      });
      if (!response.ok) throw new Error("preview unavailable");
      const data = await response.json();
      if (typeof data.visual !== "string" || typeof data.text !== "string"
          || !Array.isArray(data.removed)) throw new Error("preview unavailable");
      if (!fresh()) return;
      // Server-sanitized markup only: the same allowlist the stored content
      // passed, so this is as safe as the page's initial render.
      redraw(data.visual);
      last = null;
      pending = null;
      drawn = {...serialize(), source: posted};
      record("");
      report(data.removed.length ? "removed" : "matches",
        data.removed.filter((item) => typeof item === "string").join("; "));
      visual.setAttribute("aria-busy", "false");
      lock();
      relay(data.text);
    } catch (error) {
      if (error.name === "AbortError" || !fresh()) return;
      // Keep the area read-only: it no longer matches the source.
      report("unavailable");
      relay(null);
    }
  };
  source.addEventListener("input", () => {
    clearRefusal();
    needs();
    visual.setAttribute("aria-busy", "true");
    report("updating");
    lock();
    // Invalidate any request in flight now, not when the next one starts.
    controller?.abort();
    controller = null;
    window.clearTimeout(timer);
    timer = window.setTimeout(refresh, 800);
  });
  window.addEventListener("pageshow", lock);

  // A Preview refused for the values (the review dialog, #750) marks the
  // HTML source, which is folded away, so its message is shown here too, as
  // the page draws it on a load (#563), until the next edit.
  form.addEventListener("review-refused", (event) => {
    const answer = event.detail;
    // A refusal of the folded plain text opens it.
    const text = form.elements.namedItem("text");
    if (text && answer?.getElementById?.(text.id)?.getAttribute("aria-invalid") === "true") {
      text.closest("details").open = true;
    }
    const fresh = answer?.getElementById?.("visual-content-error");
    unmark();
    if (!fresh) return;
    visual.querySelector("[data-editor-below]").prepend(document.importNode(fresh, true));
    pane.setAttribute("aria-invalid", "true");
    pane.setAttribute("aria-describedby", `visual-content-error ${pane.dataset.describedby}`);
  });

  // The error summary's link to a refused text goes to the mistake itself:
  // the placeholder its words name, or the link whose address holds it, is
  // chosen, ready to be typed over or replaced from the Placeholder list. So
  // is the image it names, or whose description holds the placeholder; Image
  // then opens it.
  // Something missing has no place, so the caret goes to the text's end.
  document.addEventListener("click", (event) => {
    const link = event.target instanceof Element
      && event.target.closest(`[data-error-summary] a[href="#${pane.id}"]`);
    if (!link) return;
    event.preventDefault();
    const named = (words) => link.textContent.includes(words.replace(/\s+/g, " "));
    const wrong = placeholders().find((found) => !found.known
      && named(found.node.data.slice(found.from, found.to)));
    const address = [...pane.querySelectorAll("a[href]")].find((node) => (
      [...node.getAttribute("href").matchAll(PLACEHOLDER)].some(([words]) => named(words))));
    // An image by its name, or by a placeholder in its description; else one
    // that says nothing. After a Preview refused in place, one that is gone is
    // still drawn as it was.
    const image = [...pane.querySelectorAll("img[data-source]")].find((node) => {
      const slug = /file\.([a-z0-9-]+)/.exec(node.dataset.source)?.[1];
      return link.textContent.includes(`image ${slug} `)
        || link.textContent.includes(`file.${slug} `)
        || [...node.alt.matchAll(PLACEHOLDER)].some(([words]) => named(words));
    })
      || (link.textContent.includes("(alt=") && pane.querySelector("img:not([alt])"));
    const range = document.createRange();
    if (wrong) {
      range.setStart(wrong.node, wrong.from);
      range.setEnd(wrong.node, wrong.to);
    } else if (image) range.selectNode(image);
    else if (address) range.selectNodeContents(address);
    const at = wrong || address || image ? range : atEnd();
    pane.focus({preventScroll: true});
    select(at);
    ownLine(at.startContainer)?.scrollIntoView({block: "center"});
  });

  // The email subject's live check says which placeholder is wrong, where its
  // format rule (web/field_rules.py) can only say that one is.
  const subject = form.elements.namedItem("subject");
  if (subject instanceof HTMLInputElement && subject.dataset.missingHint) {
    const general = subject.dataset.missingHint;
    const name = () => {
      const wrong = [...subject.value.matchAll(PLACEHOLDER)].find(([words]) => !isKnown(words));
      subject.dataset.missingHint = wrong
        ? `${wrong[0]} isn't a placeholder. Check its spelling, or remove it.` : general;
    };
    subject.addEventListener("input", name);
    name();
  }

  visual.hidden = false;
  needs();
  paint();
  lock();
})();
