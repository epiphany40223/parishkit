/*
 * First-run setup wizard prototype (#2436).
 *
 * In the portal each step is its own server-rendered page; this prototype
 * switches step panels in place so the whole flow can be tried on one
 * page. It shows the wizard rules: the primary reads "Continue to <next
 * step>" until the step's form changes, then "Save and continue"; Back
 * and the step bar never save, and ask before discarding changes (a discard
 * puts back the step's last saved values); a step opens once every step
 * before it is done; Leave setup is explicit; and while a save is in flight
 * every way off the step is unavailable and its fields are locked, with
 * "Saving…" as the reason. While Check connection waits, the key, the
 * name, Back, the step bar and Leave setup are unavailable, with its own
 * status line as the reason; an answer for values since put back is
 * dropped.
 */
(function () {
  "use strict";

  var STEPS = ["Sign-in provider", "First administrator", "Save the master key",
    "Time zone and ParishSoft", "Review and finish"];
  var ICON = "static/icons.svg#i-";
  // How the ParishSoft API key's help says where the key can be seen again:
  // only through the audited Reveal on its credential's page (UI-R-017). The
  // sign-in secret is never revealed, and its help says so.
  var STORED = "Sync stores it encrypted. It is shown again only through Reveal on the Credentials page.";

  var root = document.querySelector("[data-wizard]");
  if (!root) {
    return;
  }
  var form = root.querySelector("[data-wizard-form]");
  var next = root.querySelector("[data-next]");
  var status = root.querySelector("[data-status]");
  var summary = root.querySelector("[data-error-summary]");
  var dialog = document.querySelector("[data-discard-dialog]");
  var checkButton = root.querySelector("[data-check]");
  var checkStatus = root.querySelector("[data-check-status]");

  // 1-based: done[n] is true once step n was saved or continued.
  var done = [null, true, false, false, false, false];
  var current = 2;
  // 1-based: saved[n] is step n's last saved field values, serialized.
  var saved = [];
  var savedProvider = "google"; // the provider step 1 last saved
  var savedApp = "";            // its client ID and tenant (set at load)
  var savedKey = false;     // whether step 4 has saved a ParishSoft API key
  var saving = false;       // true while a save request is in flight
  var checking = false;     // true while Check connection waits for ParishSoft
  var connected = "";      // the key + name pair whose check passed
  var checkRun = 0;         // bumped when a check's answer stops applying
  var pendingAction = null; // what "Discard" does in the open dialog
  // The family dialog (parishkit.js): Stay or Escape puts focus back on
  // the control that opened it.
  var discard = window.ParishKit.dialog(dialog);

  function $(sel, scope) {
    return (scope || root).querySelector(sel);
  }
  function $all(sel, scope) {
    return Array.prototype.slice.call((scope || root).querySelectorAll(sel));
  }
  function panel(n) {
    return $('[data-panel="' + n + '"]');
  }

  /**
   * A control's value as the server rendered it (its default), not as the
   * browser may have restored it on a reload or back/forward.
   */
  function initialValue(el) {
    if (el.type === "checkbox" || el.type === "radio") {
      return el.defaultChecked;
    }
    if (el.tagName === "SELECT") {
      var options = Array.prototype.slice.call(el.options);
      var chosen = options.filter(function (o) {
        return o.defaultSelected;
      })[0] || options[0];
      return chosen ? chosen.value : "";
    }
    return el.defaultValue;
  }

  /**
   * Serialises a step's fields so a change can be detected by comparison;
   * with initial, their server-rendered values instead of the live ones.
   */
  function serialize(n, initial) {
    return JSON.stringify($all("input[name], select[name]", panel(n)).map(function (el) {
      if (initial) {
        return initialValue(el);
      }
      if (el.type === "checkbox" || el.type === "radio") {
        return el.checked;
      }
      return el.value;
    }));
  }
  function isDirty() {
    return serialize(current) !== saved[current];
  }

  /** Puts step n's last saved values back into its fields, as a discard does. */
  function restore(n) {
    var values = JSON.parse(saved[n]);
    $all("input[name], select[name]", panel(n)).forEach(function (el, i) {
      if (el.type === "checkbox" || el.type === "radio") {
        el.checked = values[i];
      } else {
        el.value = values[i];
      }
    });
    if (n === 1) {
      syncProvider();
    }
    if (n === 4) {
      // A check result described the discarded values, so it no longer applies,
      // nor will the answer of a check still in flight, whose "Checking…"
      // stays as the fields' lock reason until it comes.
      if (!checking) {
        checkStatus.textContent = "";
      }
      connected = "";
      checkRun += 1;
    }
  }

  /**
   * Records step n's submitted values as saved, as the server would, and
   * refreshes the step's group on Review and finish. The step's fields were
   * locked while the request was in flight, so they still hold the values.
   */
  function commit(n, values) {
    saved[n] = values;
    restore(n);
    if (n === 1) {
      savedProvider = provider();
      savedApp = appIds();
    } else if (n === 4) {
      savedKey = true;
      // The zone is saved now, so it was no longer filled in from the browser.
      $("[data-tz]").removeAttribute("data-unset");
      $("[data-tz-detected]").textContent = "";
    }
    updateReview(n);
    // UI-R-017: the server keeps secrets encrypted and never sends one back,
    // so neither the field nor the saved snapshot holds it any more.
    $all("[data-reveal]", panel(n)).forEach(function (button) {
      document.getElementById(button.getAttribute("data-reveal")).value = "";
    });
    syncProvider();
    syncKey();
    saved[n] = serialize(n);
  }

  /** Says on the API key field whether a key is saved, as step 1 does for its secret. */
  function syncKey() {
    $("#w-ps-key-help").textContent = savedKey ?
      "An API key is saved. " + STORED + " Enter a new one only to replace it." :
      "The Family Suite API key your parish uses for integrations. Ask your ParishSoft account owner if you don't have one. " + STORED;
    $("#w-ps-key").placeholder = savedKey ? "Saved" : "";
  }

  /** Shows or masks one secret field and sets its toggle's word and icon. */
  function reveal(button, on) {
    document.getElementById(button.getAttribute("data-reveal")).type = on ? "text" : "password";
    button.querySelector("[data-reveal-word]").textContent = on ? "Hide" : "Show";
    button.querySelector("use").setAttribute("href", ICON + (on ? "eye-off" : "eye"));
  }
  /** Masks every secret field again, as on submit and on leaving a step (UI-R-017). */
  function maskSecrets() {
    $all("[data-reveal]").forEach(function (button) {
      reveal(button, false);
    });
  }

  /** Refreshes step n's group on Review and finish from its saved fields (illustrative). */
  function updateReview(n) {
    var review = panel(5);
    if (n === 1) {
      var entra = provider() === "entra";
      var tenant = $("[data-review-tenant]", review);
      $("[data-review-provider]", review).textContent = entra ? "Microsoft Entra" : "Google";
      $("[data-review-client-id]", review).textContent = $("#w-client-id").value.trim();
      tenant.textContent = entra ? "Tenant " + $("#w-tenant").value.trim() : "";
      tenant.hidden = !entra;
    } else if (n === 2) {
      $("[data-review-admin]", review).textContent = $("#w-admin").value.trim();
    } else if (n === 4) {
      var zone = $("#w-tz");
      $("[data-review-tz]", review).textContent = zone.options[zone.selectedIndex].textContent;
      // The fake ParishSoft reports parish 1234 for the only name that passes.
      $("[data-review-org]", review).textContent = $("#w-org").value.trim() + " (1234)";
    }
  }

  /** The first step that is not done yet (6 when all are). */
  function firstNotDone() {
    for (var n = 1; n <= 5; n += 1) {
      if (!done[n]) {
        return n;
      }
    }
    return 6;
  }
  /**
   * The step the primary opens from step n: the first step after it that
   * is not done yet, else Review and finish. The primary's label, the
   * progress line's "Next:" and the navigation all use it, so they agree.
   */
  function after(n) {
    for (var k = n + 1; k <= 5; k += 1) {
      if (!done[k]) {
        return k;
      }
    }
    return 5;
  }
  /** A step can open once every step before it is done. */
  function openable(n) {
    return n <= firstNotDone();
  }

  /**
   * The id of the status line saying why Back, the step bar and Leave
   * setup are unavailable just now: the wizard's while a save is in
   * flight, Check connection's while a check runs on its step; "" when
   * neither does. (A save may run during a check, as it checks too.)
   */
  function busyReason() {
    return saving ? "wizard-status" : checking && current === 4 ? "w-check-status" : "";
  }

  /**
   * Makes a way off the step available or not: unavailable when it cannot
   * open yet, and while a save or check is in flight, when that status line
   * is its reason (UI-R-013).
   */
  function gate(el, available) {
    var reason = busyReason();
    if (available && !reason) {
      el.removeAttribute("aria-disabled");
    } else {
      el.setAttribute("aria-disabled", "true");
    }
    if (reason) {
      el.setAttribute("aria-describedby", reason);
    } else {
      el.removeAttribute("aria-describedby");
    }
  }

  /**
   * The words for a step's state, used by the bar, the list and its tooltip.
   * A step that cannot open names the earliest unfinished step before it.
   */
  function stateWords(n) {
    if (n === current) {
      return done[n] ? "current step, done" : "current step";
    }
    if (done[n]) {
      return "done";
    }
    return openable(n) ? "not started" : "opens after step " + firstNotDone();
  }

  /** Builds one copy of the step list (the page has a wide and a narrow copy). */
  function buildList(list) {
    list.textContent = "";
    STEPS.forEach(function (name, i) {
      var n = i + 1;
      var li = document.createElement("li");
      var a = document.createElement("a");
      var icon = n === current ? "step-current" : done[n] ? "ok" : openable(n) ? "off" : "lock";
      var words = stateWords(n);
      if (done[n]) {
        li.className = "is-done";
      }
      a.href = "#step-" + n;
      a.setAttribute("data-goto", String(n));
      if (n === current) {
        a.setAttribute("aria-current", "step");
      }
      gate(a, openable(n));
      a.innerHTML = '<svg class="icon" aria-hidden="true"><use href="' + ICON + icon + '"/></svg>' +
        '<span><span class="wizard-step-name"></span><span class="wizard-step-state"></span></span>';
      a.querySelector(".wizard-step-name").textContent = name;
      a.querySelector(".wizard-step-state").textContent = words.charAt(0).toUpperCase() + words.slice(1);
      li.appendChild(a);
      list.appendChild(li);
    });
  }

  /** Redraws the stepper: bar, lists, title, progress line, Back, Leave and Change links. */
  function renderStepper() {
    var count = done.filter(Boolean).length;
    $all("[data-stepbar] .stepbar-seg").forEach(function (seg, i) {
      var n = i + 1;
      var tip = seg.parentNode.querySelector(".stepbar-tip");
      seg.classList.toggle("is-done", Boolean(done[n]));
      if (n === current) {
        seg.setAttribute("aria-current", "step");
      } else {
        seg.removeAttribute("aria-current");
      }
      gate(seg, openable(n));
      tip.textContent = openable(n) ? STEPS[i] : STEPS[i] + ": " + stateWords(n);
      seg.querySelector("[data-seg-name]").textContent = "Step " + n + " of 5: " + STEPS[i] + ", " + stateWords(n);
    });
    $all("[data-steplist]").forEach(buildList);
    $("[data-title]").textContent = STEPS[current - 1];
    $("[data-progress]").textContent = "Step " + current + " of 5 · " + count + " of 5 steps completed" +
      (current < 5 ? " · Next: " + STEPS[after(current) - 1] : "");
    $("[data-summary-count]").textContent = count + " of 5 completed";
    $("[data-back]").hidden = current === 1;
    $("[data-back]").href = "#step-" + (current - 1);
    $all("[data-back], [data-leave], .wizard-review-change").forEach(function (el) {
      gate(el, true);
    });
  }

  /** Sets the primary's label and availability for the current step. */
  function renderPrimary() {
    if (saving) {
      // The label holds the spinner until the request answers.
      return;
    }
    var cont = $('[data-label="continue"]', next);
    var save = $('[data-label="save"]', next);
    var dirty = isDirty();
    if (current === 5) {
      cont.textContent = "Finish setup";
      save.textContent = "Finish setup";
    } else {
      cont.textContent = "Continue to " + STEPS[after(current) - 1];
      save.textContent = "Save and continue";
    }
    cont.toggleAttribute("data-inactive", dirty && current !== 5);
    save.toggleAttribute("data-inactive", !dirty || current === 5);
    // Step 3 is a check: it continues only once the key is confirmed saved.
    var locked = current === 3 && !$("[data-key-saved]").checked;
    if (locked) {
      next.setAttribute("aria-disabled", "true");
      setStatus("", 'Tick "I saved the key in our password manager" to continue.');
    } else if (next.getAttribute("aria-disabled") === "true" && !next.hasAttribute("aria-busy")) {
      next.removeAttribute("aria-disabled");
      setStatus("", "");
    }
  }

  /**
   * Locks the fields whose values are out for an answer: the current step's
   * while it saves, the API key and organization name while Check
   * connection runs. A locked field is read-only and aria-disabled, with
   * the status line saying why as its description (UI-R-013), so the
   * answer applies to exactly the values on screen.
   */
  function syncLocks() {
    $all("input[name], select[name]").forEach(function (el) {
      var step = Number(el.closest("[data-panel]").getAttribute("data-panel"));
      var reason = saving && step === current ? "wizard-status" :
        checking && el.hasAttribute("data-check-input") ? "w-check-status" : "";
      var ids = (el.getAttribute("aria-describedby") || "").split(" ").filter(function (id) {
        return id && id !== "wizard-status" && id !== "w-check-status";
      });
      if (reason) {
        ids.push(reason);
        el.setAttribute("aria-disabled", "true");
      } else {
        el.removeAttribute("aria-disabled");
      }
      if (ids.length) {
        el.setAttribute("aria-describedby", ids.join(" "));
      } else {
        el.removeAttribute("aria-describedby");
      }
      // readonly applies to text fields only; choiceGuard covers the rest.
      if (el.tagName === "INPUT" && !isChoice(el)) {
        el.readOnly = Boolean(reason);
      }
    });
    // Check connection waits while it runs and while a save is in flight,
    // when "Saving…" is its reason (UI-R-013).
    if (saving || checking) {
      checkButton.setAttribute("aria-disabled", "true");
    } else {
      checkButton.removeAttribute("aria-disabled");
    }
    if (saving) {
      checkButton.setAttribute("aria-describedby", "wizard-status");
    } else {
      checkButton.removeAttribute("aria-describedby");
    }
  }
  /** Whether a field is a checkbox or radio, which readonly does not stop. */
  function isChoice(el) {
    return el.type === "checkbox" || el.type === "radio";
  }

  /** Writes the reserved status line: kind is "", "ok" or "error". */
  function setStatus(kind, text) {
    status.className = "status-line wizard-status" + (kind ? " is-" + kind : "");
    status.textContent = "";
    if (kind) {
      status.insertAdjacentHTML("afterbegin", '<svg class="icon" aria-hidden="true"><use href="' +
        ICON + (kind === "ok" ? "ok" : "error") + '"/></svg>');
    }
    status.appendChild(document.createTextNode(text));
  }

  /** Clears the error summary and every field error. */
  function clearErrors() {
    summary.hidden = true;
    summary.classList.remove("is-cleared");
    $all("[aria-invalid]").forEach(function (el) {
      el.removeAttribute("aria-invalid");
    });
    $all(".wizard-content .field-error").forEach(function (el) {
      el.textContent = "";
    });
  }

  /** Shows errors at their fields and in the summary, then focuses the summary. */
  function showErrors(errors) {
    var list = $("[data-error-list]", summary);
    list.textContent = "";
    errors.forEach(function (err) {
      var field = document.getElementById(err.id);
      var line = document.getElementById(err.id + "-error");
      field.setAttribute("aria-invalid", "true");
      line.innerHTML = '<svg class="icon" aria-hidden="true"><use href="' + ICON + 'error"/></svg>';
      line.appendChild(document.createTextNode(err.message));
      var li = document.createElement("li");
      li.setAttribute("data-error-for", err.id);
      li.appendChild(window.ParishKit.errorLink(field, err.label + ": " + err.message));
      list.appendChild(li);
    });
    retitleSummary();
    window.ParishKit.showErrorSummary(summary);
  }

  /** Keeps the summary's title in step with its entries still showing. */
  function retitleSummary() {
    var count = $all("[data-error-for]:not(.is-cleared)", summary).length;
    $("[data-error-title]", summary).textContent = count === 1 ?
      "Fix this problem to continue" : "Fix " + count + " problems to continue";
  }

  /**
   * UI-R-015: editing a marked field clears its own mark: its aria-invalid,
   * its error line and its summary entry. Entries and an emptied summary
   * turn invisible rather than going away, so the fields below don't move
   * under the pointer (UI-R-011).
   */
  function clearMark(field) {
    if (!field.id || field.getAttribute("aria-invalid") !== "true") {
      return;
    }
    field.removeAttribute("aria-invalid");
    var line = document.getElementById(field.id + "-error");
    if (line) {
      line.textContent = "";
    }
    $all('[data-error-for="' + field.id + '"]', summary).forEach(function (li) {
      li.classList.add("is-cleared");
    });
    if ($all("[data-error-for]:not(.is-cleared)", summary).length) {
      retitleSummary();
    } else {
      summary.classList.add("is-cleared");
    }
  }

  /** Validates the current step in plain language; returns a list of errors. */
  function validate() {
    var errors = [];
    var guid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
    function check(id, label, ok, message) {
      if (!ok) {
        errors.push({ id: id, label: label, message: message });
      }
    }
    if (current === 1) {
      var entra = provider() === "entra";
      var cid = $("#w-client-id").value.trim();
      check("w-client-id", entra ? "Application (client) ID" : "Client ID",
        entra ? guid.test(cid) : /\.apps\.googleusercontent\.com$/.test(cid),
        entra ? "Paste the ID from the app's Overview page." : "Paste the client ID; it ends in .apps.googleusercontent.com.");
      check("w-secret", "Client secret", sameApp() || $("#w-secret").value.trim(),
        "Enter the client secret for the new provider.");
      if (entra) {
        check("w-tenant", "Directory (tenant) ID", guid.test($("#w-tenant").value.trim()),
          "This isn't a tenant ID. Copy the ID made of letters, numbers and dashes from the Overview page.");
      }
    } else if (current === 2) {
      check("w-admin", "Email address", /^[^@\s]+@[^@\s]+\.[^@\s]+$/.test($("#w-admin").value.trim()),
        "Enter a full email address, like pat.rivera@stexample.org.");
    } else if (current === 4) {
      check("w-ps-key", "ParishSoft API key", savedKey || $("#w-ps-key").value.trim(), "Enter the ParishSoft API key.");
      check("w-org", "Expected organization name", $("#w-org").value.trim(),
        "Enter the organization name exactly as ParishSoft shows it.");
      if (!errors.length) {
        // Saving runs the same check as Check connection.
        check("w-org", "Expected organization name", connectionResult($("#w-org").value) === "ok",
          "This key belongs to St. Sample Parish (5678). Use your own parish's key, or correct the name.");
      }
    }
    return errors;
  }

  /** The provider picked on step 1 (the saved one when none is picked). */
  function provider() {
    var picked = $("[data-provider-choice]:checked");
    return picked ? picked.value : savedProvider;
  }

  /** The chosen app's client ID and tenant, trimmed as they are sent. */
  function appIds() {
    return $("#w-client-id").value.trim() + "|" +
      (provider() === "entra" ? $("#w-tenant").value.trim().toLowerCase() : "");
  }

  /**
   * Says whether the saved secret still belongs to the app chosen: a secret
   * belongs to one provider, client ID and tenant (the server refuses a
   * blank one otherwise).
   */
  function sameApp() {
    return provider() === savedProvider && appIds() === savedApp;
  }

  /** Shows only the chosen provider's labels and fields, and its redirect URI and secret help. */
  function syncProvider() {
    var chosen = provider();
    $all("[data-provider]", panel(1)).forEach(function (el) {
      el.hidden = el.getAttribute("data-provider") !== chosen;
    });
    // The route Sync registers: /sign-in/<provider>/callback/.
    $("[data-redirect]").value = "https://sync.stexample.org/sign-in/" + chosen + "/callback/";
    var same = sameApp();
    // Only Microsoft Entra lists a secret's Value beside its Secret ID.
    $("#w-secret-help").textContent = same ?
      "A client secret is saved; it is never shown again. Enter a new one only to replace it." :
      (chosen === "entra" ? "Paste the secret's Value, not its Secret ID. " : "Paste the client secret. ") +
      "It is never shown again.";
    $("#w-secret").placeholder = same ? "Saved" : "";
  }

  /** The prototype's fake ParishSoft: any key works for St. Example Parish. */
  function connectionResult(org) {
    return org.trim() === "St. Example Parish" ? "ok" : "mismatch";
  }

  /** Opens step n with its saved values; focus goes to the step's title. */
  function show(n) {
    current = n;
    // A check still in flight described the step being left.
    checkRun += 1;
    maskSecrets();
    $all("[data-panel]").forEach(function (p) {
      p.hidden = Number(p.getAttribute("data-panel")) !== n;
    });
    clearErrors();
    renderStepper();
    renderPrimary();
    if (n !== 3) {
      setStatus("", "");
    }
    $("[data-title]").focus();
    window.scrollTo(0, 0);
  }

  /** Follows Back, the bar or the list; asks first when the step has changes. */
  function navigate(n, trigger, isBack) {
    if (!isDirty()) {
      show(n);
      return;
    }
    openDialog(trigger,
      isBack ? "Discard your changes and go back?" : "Discard your changes and open " + STEPS[n - 1] + "?",
      "Your changes to " + STEPS[current - 1] + " are not saved.",
      isBack ? "Discard and go back" : "Discard and open step " + n,
      function () {
        restore(current);
        show(n);
      });
  }

  /** Opens the discard dialog; onDiscard runs only if the person discards. */
  function openDialog(trigger, title, body, action, onDiscard) {
    $("[data-discard-title]", dialog).textContent = title;
    $("[data-discard-body]", dialog).textContent = body;
    $("[data-discard-go]", dialog).textContent = action;
    pendingAction = onDiscard;
    discard.open(trigger);
  }

  // ---- Wiring ----------------------------------------------------------

  root.addEventListener("click", function (event) {
    var target = event.target.closest("[data-goto], [data-back], [data-leave]");
    if (!target) {
      return;
    }
    if (busyReason()) {
      // Unavailable until the save or check answers; its status line says why.
      event.preventDefault();
      return;
    }
    if (target.hasAttribute("data-leave")) {
      if (isDirty()) {
        event.preventDefault();
        openDialog(target, "Discard your changes and leave setup?",
          "Steps you already saved are kept. Return to setup in this browser to carry on.",
          "Discard and leave", function () {
            restore(current);
            renderPrimary();
            location.hash = "state-left";
          });
      }
      return;
    }
    event.preventDefault();
    if (target.hasAttribute("data-back")) {
      navigate(current - 1, target, true);
      return;
    }
    var n = Number(target.getAttribute("data-goto"));
    if (target.getAttribute("aria-disabled") === "true") {
      // A locked segment only shows its tooltip, which says why.
      target.classList.add("is-tip");
      target.focus();
      return;
    }
    if (n !== current) {
      navigate(n, target, n < current);
    }
  });
  root.addEventListener("focusout", function (event) {
    if (event.target.classList && event.target.classList.contains("is-tip")) {
      event.target.classList.remove("is-tip");
    }
    var item = event.target.closest && event.target.closest(".stepbar li");
    if (item) {
      item.classList.remove("tip-dismissed");
    }
  });
  // Escape hides a step-bar tooltip without moving the pointer or focus,
  // until the pointer leaves the segment or focus moves on (WCAG 1.4.13).
  root.querySelectorAll(".stepbar li").forEach(function (item) {
    item.addEventListener("mouseleave", function () {
      item.classList.remove("tip-dismissed");
    });
  });
  document.addEventListener("keydown", function (event) {
    if (event.key !== "Escape") {
      return;
    }
    root.querySelectorAll(".stepbar li").forEach(function (item) {
      var seg = item.querySelector(".stepbar-seg");
      if (item.matches(":hover") || seg === document.activeElement) {
        item.classList.add("tip-dismissed");
        seg.classList.remove("is-tip");
      }
    });
  });

  /** On any edit: the edited field loses its error mark, then the primary updates. */
  function edited(event) {
    clearMark(event.target);
    renderPrimary();
  }
  form.addEventListener("input", edited);
  form.addEventListener("change", edited);

  /**
   * readonly does not stop checkboxes, radios or selects, so a locked one
   * ignores the clicks and keys that would change it; Tab still moves on.
   */
  function choiceGuard(event) {
    var el = event.target;
    if (el.getAttribute("aria-disabled") !== "true" || !(isChoice(el) || el.tagName === "SELECT")) {
      return;
    }
    if (event.type === "keydown" ? event.key !== "Tab" : event.type === "click" ? isChoice(el) : true) {
      event.preventDefault();
    }
  }
  ["click", "mousedown", "keydown"].forEach(function (type) {
    form.addEventListener(type, choiceGuard, true);
  });

  form.addEventListener("submit", function (event) {
    event.preventDefault();
    if (next.getAttribute("aria-disabled") === "true") {
      return;
    }
    maskSecrets();
    clearErrors();
    var errors = validate();
    if (errors.length) {
      showErrors(errors);
      return;
    }
    // Capture the submitted step and values: the answer applies to them,
    // whatever is on screen when it arrives.
    var step = current;
    var values = serialize(step);
    var finishing = step === 5;
    var isSave = isDirty() || finishing;
    var label = next.querySelector("span:not([data-inactive])");
    /** Marks the submitted step done and opens the step its label named. */
    function advance() {
      done[step] = true;
      if (finishing) {
        root.hidden = true;
        var page = document.querySelector("[data-done]");
        // Sign-in now goes through the provider step 1 saved.
        $all("[data-provider-name]", page).forEach(function (el) {
          el.textContent = savedProvider === "entra" ? "Microsoft" : "Google";
        });
        page.hidden = false;
        page.querySelector("h1").focus();
        return;
      }
      if (isSave) {
        commit(step, values);
      }
      show(after(step));
      // A step's own unavailable reason outranks the saved message.
      if (isSave && next.getAttribute("aria-disabled") !== "true") {
        setStatus("ok", "Saved " + STEPS[step - 1] + ".");
      }
    }
    if (!isSave) {
      advance();
      return;
    }
    // Saving: the one spinner on the button and words on the status line,
    // which is also the reason every way off the step is unavailable.
    next.setAttribute("aria-busy", "true");
    next.setAttribute("aria-disabled", "true");
    label.insertAdjacentHTML("afterbegin", '<span class="spinner" aria-hidden="true"></span>');
    setStatus("", finishing ? "Finishing setup…" : "Saving… Fields are locked until Sync answers.");
    saving = true;
    renderStepper();
    syncLocks();
    setTimeout(function () {
      next.removeAttribute("aria-busy");
      next.removeAttribute("aria-disabled");
      var spin = label.querySelector(".spinner");
      if (spin) {
        spin.remove();
      }
      saving = false;
      syncLocks();
      advance();
    }, 800);
  });

  // The discard dialog: Stay (or Escape) keeps the typed values.
  $("[data-discard-stay]", dialog).addEventListener("click", function () {
    pendingAction = null;
    dialog.close();
  });
  $("[data-discard-go]", dialog).addEventListener("click", function () {
    var action = pendingAction;
    pendingAction = null;
    // Discarding moves on: the action places focus itself.
    discard.close(false);
    if (action) {
      action();
    }
  });

  // Provider choice: show only the chosen provider's labels and fields.
  $all("[data-provider-choice]").forEach(function (radio) {
    radio.addEventListener("change", function () {
      syncProvider();
      if (provider() === "entra") {
        $("#w-client-id").value = "";
      }
    });
  });

  // Show/Hide on secret fields; leaving the page masks them again.
  $all("[data-reveal]").forEach(function (button) {
    var input = document.getElementById(button.getAttribute("data-reveal"));
    button.addEventListener("click", function () {
      reveal(button, input.type === "password");
    });
  });
  window.addEventListener("pagehide", maskSecrets);
  // Reloading, closing or leaving by browser navigation with unsaved changes
  // can only use the browser's own prompt. The wizard's own Discard has
  // already put the saved values back, so it never asks a second time.
  window.addEventListener("beforeunload", function (event) {
    if (!root.hidden && isDirty()) {
      event.preventDefault();
      event.returnValue = "";
    }
  });

  // Copy buttons write "Copied." on their own status line.
  $all("[data-copy], [data-copy-text]").forEach(function (button) {
    button.addEventListener("click", function () {
      var source = document.getElementById(button.getAttribute("data-copy") || button.getAttribute("data-copy-text"));
      var text = source.value !== undefined && source.tagName === "INPUT" ? source.value : source.textContent;
      var line = button.closest(".field, .wizard-keybox").querySelector("[data-copy-status]");
      function say(words) {
        line.textContent = words;
      }
      try {
        navigator.clipboard.writeText(text).then(function () {
          say("Copied.");
        }, function () {
          say("Couldn't copy. Select the text and copy it yourself.");
        });
      } catch (e) {
        say("Couldn't copy. Select the text and copy it yourself.");
      }
    });
  });

  // Check connection: the one spinner on the button, the result beside it.
  checkButton.addEventListener("click", function () {
    if (checking || saving) {
      return;
    }
    clearErrors();
    if (!savedKey && !$("#w-ps-key").value.trim()) {
      showErrors([{ id: "w-ps-key", label: "ParishSoft API key", message: "Enter the ParishSoft API key." }]);
      return;
    }
    var icon = checkButton.querySelector("svg");
    // The answer describes these values; the fields stay locked until it comes.
    var key = $("#w-ps-key").value;
    var org = $("#w-org").value;
    // The answer is written only if nothing put other values back meanwhile.
    var run = checkRun;
    checking = true;
    syncLocks();
    renderStepper();
    checkButton.setAttribute("aria-busy", "true");
    // SVG elements have no hidden property; the attribute is what CSS hides.
    icon.setAttribute("hidden", "");
    checkButton.insertAdjacentHTML("afterbegin", '<span class="spinner" aria-hidden="true"></span>');
    checkStatus.textContent = "Checking ParishSoft… The key, the name and the way to other steps are locked until it answers.";
    setTimeout(function () {
      checkButton.removeAttribute("aria-busy");
      checkButton.querySelector(".spinner").remove();
      icon.removeAttribute("hidden");
      checking = false;
      syncLocks();
      renderStepper();
      if (run !== checkRun) {
        // The values it checked were put back or left: no result to show.
        checkStatus.textContent = "";
        return;
      }
      var ok = connectionResult(org) === "ok";
      checkStatus.innerHTML = ok ?
        '<span class="badge badge-success"><svg class="icon" aria-hidden="true"><use href="' + ICON + 'ok"/></svg>Connected</span>Connected to St. Example Parish (1234).' :
        '<span class="badge badge-warning"><svg class="icon" aria-hidden="true"><use href="' + ICON + 'warning"/></svg>Wrong parish</span>Connected to St. Sample Parish (5678), not the name you entered.';
      connected = ok ? key + "|" + org : "";
    }, 1200);
  });
  // A changed key or name makes an earlier result out of date.
  $all("[data-check-input]").forEach(function (input) {
    input.addEventListener("input", function () {
      if (connected || checkStatus.textContent) {
        checkStatus.textContent = "Check again: the key or name changed since the last check.";
        connected = "";
      }
    });
  });

  /**
   * Time zone: only when the server has no saved zone (data-unset on the
   * select) is it filled in from this browser's zone, and only then does
   * the help say so. A saved zone is never replaced.
   */
  (function () {
    var select = $("[data-tz]");
    var zone = "";
    // A zone the browser restored from an unsaved edit is left as it is.
    if (!select.hasAttribute("data-unset") || select.value !== initialValue(select)) {
      return;
    }
    try {
      zone = Intl.DateTimeFormat().resolvedOptions().timeZone || "";
    } catch (e) {
      zone = "";
    }
    if (!zone) {
      return;
    }
    var match = $all("option", select).filter(function (o) {
      return o.value === zone;
    })[0];
    if (!match) {
      match = document.createElement("option");
      match.value = zone;
      match.textContent = zone.replace(/_/g, " ");
      select.querySelector('optgroup[label="Other"]').prepend(match);
    }
    // The filled-in zone is the step's starting value, not an edit.
    match.defaultSelected = true;
    match.selected = true;
    $("[data-tz-detected]").textContent = "Filled in from this browser's time zone.";
    $("[data-review-tz]").textContent = match.textContent;
  })();

  // What the server rendered is what it has saved. The defaults are used,
  // not the live values: a reload or back/forward may restore unsaved
  // edits into the fields, and those must still count as changes.
  for (var n = 1; n <= 5; n += 1) {
    saved[n] = serialize(n, true);
  }
  // The app the server rendered is the saved one (defaults, as above).
  savedApp = $("#w-client-id").defaultValue.trim() + "|" +
    (savedProvider === "entra" ? $("#w-tenant").defaultValue.trim().toLowerCase() : "");
  syncProvider();
  // A new client ID or tenant means a new app, which needs a new secret.
  ["#w-client-id", "#w-tenant"].forEach(function (id) {
    $(id).addEventListener("input", syncProvider);
  });
  show(current);
  // UI-R-013/UI-R-014: re-check the primary when the page comes back from
  // the back/forward cache, as its fields may differ from when it left.
  window.addEventListener("pageshow", function (event) {
    if (event.persisted) {
      syncProvider();
      renderPrimary();
    }
  });
  // Open the page without stealing focus into the form on first load.
  document.activeElement.blur();
})();
