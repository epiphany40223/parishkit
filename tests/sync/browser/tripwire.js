/*
 * The runtime trip-wire (tests only; conftest.py adds it to every browser
 * context before any page script runs). Only sync.js writes a status line
 * or makes a control unavailable (Sync UI spec, "Status lines"); the
 * static check (tests/sync/test_status_line_writes.py) reads the scripts
 * for it, and this catches what a page actually does, however the line
 * was reached (an alias, a lookup the static check doesn't follow).
 *
 * It wraps the DOM's writers (text and markup, children, attributes,
 * classes, dataset, ariaDisabled). A write is checked when it is:
 *
 * - to a status line, or inside one: an element with the status-line
 *   class or role="status", a line drawn in two parts (data-line-parts:
 *   its outcome and reason parts are inside it), or one a control names
 *   as its line
 *   (data-reason-line, data-inplace-status, an aria-describedby id ending
 *   in "-reason"), as sync.js finds them; a write of its text, children,
 *   class or outcome (data-outcome, data-outcome-kind);
 * - of aria-disabled or data-shown-reason, on any element.
 *
 * Its caller is the innermost stack frame with an address on the page's
 * server, which every engine gives a served script: sync.js may write;
 * any other script that does is said on the console as "ParishKitSync:
 * tripwire: …", which fails the test (conftest.py). Frames with no such
 * address are skipped wherever they are (this file's own, the engine's
 * built-ins, a test's page.evaluate), since how an engine names them
 * differs: WebKit names every init script web-inspector://bootstrap.js
 * and ignores this file's sourceURL (review r13). So a write is the
 * test's only when no page script is anywhere on the stack, and a write
 * whose stack can't be read is said too.
 */
(() => {
  if (window.__pkTripwire) {
    return;
  }
  window.__pkTripwire = true;
  const SYNC_JS = /\/sync\/sync(?:\.[0-9a-f]+)?\.js(?:\?[^:\s]*)?:\d+(?::\d+)?/;
  const ADDRESS = /https?:\/\/[^\s()]+:\d+/;
  const WATCHED = /^(?:aria-disabled|data-shown-reason)$/i;
  const LINE_ATTRIBUTE = /^(?:class|data-outcome|data-outcome-kind)$/i;
  const report = console.error.bind(console);

  /**
   * The page script that made the current write (its innermost frame
   * with an address), or "" when that is sync.js or no page script is on
   * the stack. V8 keeps only 10 frames unless told otherwise, so a page
   * script further out is never cut off.
   */
  function offender() {
    const limit = Error.stackTraceLimit;
    Error.stackTraceLimit = 200;
    const stack = new Error().stack;
    Error.stackTraceLimit = limit;
    if (typeof stack !== "string" || !stack.trim()) {
      return "a script (no stack to name it)";
    }
    const frame = stack.split("\n").find((line) => ADDRESS.test(line)) || "";
    return !frame || SYNC_JS.test(frame) ? "" : frame.trim();
  }

  /** Whether ``el`` is a status line by sync.js's lights (see above). */
  function isLine(el) {
    if (!el || el.nodeType !== 1) {
      return false;
    }
    if (el.classList.contains("status-line") || el.getAttribute("role") === "status" ||
        el.hasAttribute("data-line-parts")) {
      return true;
    }
    const id = el.id;
    if (!id) {
      return false;
    }
    const quoted = CSS.escape(id);
    if (document.querySelector('[data-reason-line="' + quoted + '"], [data-inplace-status="' + quoted + '"]')) {
      return true;
    }
    return /-reason$/.test(id) && !!document.querySelector('[aria-describedby~="' + quoted + '"]');
  }

  /** The line ``node`` is or is inside, or null. */
  function lineOf(node) {
    let el = node && (node.nodeType === 1 ? node : node.parentElement);
    while (el) {
      if (isLine(el)) {
        return el;
      }
      el = el.parentElement;
    }
    return null;
  }

  /** Says a forbidden write of ``what`` on ``el`` by a script not sync.js. */
  function check(el, what) {
    const who = offender();
    if (who) {
      const name = el && el.nodeType === 1 ? el.tagName.toLowerCase() + (el.id ? "#" + el.id : "") : String(el);
      report("ParishKitSync: tripwire: " + who + " wrote " + what + " on " + name);
    }
  }

  /** Wraps the setter of ``name`` on ``proto`` to check writes to lines. */
  function wrapSetter(proto, name, test) {
    const desc = Object.getOwnPropertyDescriptor(proto, name);
    if (!desc || !desc.set) {
      return;
    }
    Object.defineProperty(proto, name, Object.assign({}, desc, {
      set(value) {
        const line = test(this);
        if (line) {
          check(line, name);
        }
        desc.set.call(this, value);
      }
    }));
  }

  /** Wraps the method ``name`` on ``proto``, checked when ``test`` finds a target. */
  function wrapMethod(proto, name, test) {
    const original = proto[name];
    if (typeof original !== "function") {
      return;
    }
    proto[name] = function () {
      const target = test(this, arguments);
      if (target) {
        check(target, name + "(" + (typeof arguments[0] === "string" ? JSON.stringify(arguments[0]) : "") + ")");
      }
      return original.apply(this, arguments);
    };
  }

  const inLine = (node) => lineOf(node);
  // Text and markup, on the line or anything inside it.
  wrapSetter(Node.prototype, "textContent", inLine);
  wrapSetter(Node.prototype, "nodeValue", inLine);
  wrapSetter(CharacterData.prototype, "data", inLine);
  wrapSetter(Element.prototype, "innerHTML", inLine);
  wrapSetter(Element.prototype, "outerHTML", inLine);
  wrapSetter(HTMLElement.prototype, "innerText", inLine);
  wrapSetter(HTMLElement.prototype, "outerText", inLine);
  wrapSetter(Element.prototype, "className", (el) => isLine(el) && el);
  ["insertAdjacentText", "insertAdjacentHTML", "append", "prepend", "replaceChildren"].forEach((name) => {
    wrapMethod(Element.prototype, name, inLine);
  });
  ["appendChild", "insertBefore", "removeChild", "replaceChild"].forEach((name) => {
    wrapMethod(Node.prototype, name, inLine);
  });
  // Attributes: aria-disabled and data-shown-reason anywhere; class and
  // the outcome on a line.
  const attributeTarget = (el, args) => {
    const name = String(args[0] || "");
    if (WATCHED.test(name)) {
      return el;
    }
    return LINE_ATTRIBUTE.test(name) && isLine(el) ? el : null;
  };
  ["setAttribute", "removeAttribute", "toggleAttribute"].forEach((name) => {
    wrapMethod(Element.prototype, name, attributeTarget);
  });
  wrapSetter(Element.prototype, "ariaDisabled", (el) => el);
  // classList: its methods are the token list's, which is tied to its
  // element when the element hands it out.
  const owners = new WeakMap();
  const classList = Object.getOwnPropertyDescriptor(Element.prototype, "classList");
  Object.defineProperty(Element.prototype, "classList", Object.assign({}, classList, {
    get() {
      const list = classList.get.call(this);
      owners.set(list, this);
      return list;
    }
  }));
  ["add", "remove", "toggle", "replace"].forEach((name) => {
    wrapMethod(DOMTokenList.prototype, name, (list) => {
      const el = owners.get(list);
      return el && isLine(el) ? el : null;
    });
  });
  // dataset: a proxy per element, so a write by name is checked as the
  // attribute it stands for (outcome, outcomeKind, shownReason).
  const proxies = new WeakMap();
  const dataset = Object.getOwnPropertyDescriptor(HTMLElement.prototype, "dataset");
  const watchedKey = (el, key) => {
    const name = String(key);
    if (name === "shownReason") {
      return el;
    }
    return /^outcome/.test(name) && isLine(el) ? el : null;
  };
  Object.defineProperty(HTMLElement.prototype, "dataset", Object.assign({}, dataset, {
    get() {
      const el = this;
      let proxy = proxies.get(el);
      if (!proxy) {
        const map = dataset.get.call(el);
        proxy = new Proxy(map, {
          set(target, key, value) {
            const watched = watchedKey(el, key);
            if (watched) {
              check(watched, "dataset." + String(key));
            }
            target[key] = value;
            return true;
          },
          deleteProperty(target, key) {
            const watched = watchedKey(el, key);
            if (watched) {
              check(watched, "delete dataset." + String(key));
            }
            return delete target[key];
          },
          get(target, key) {
            const value = target[key];
            return typeof value === "function" ? value.bind(target) : value;
          }
        });
        proxies.set(el, proxy);
      }
      return proxy;
    }
  }));
})();
//# sourceURL=pk-tripwire.js
