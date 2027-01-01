/*
 * Settings prototype behaviour (#2517): the sign-in provider's own fields.
 *
 * Choosing Google or Microsoft Entra shows only that provider's labels,
 * help and fields (UI-R-014), and the redirect URI it needs. The tenant
 * field is disabled while hidden, so it is not sent. A saved secret
 * belongs to one app: once the provider, client ID or tenant differs from
 * the saved one, the secret's help and placeholder ask for a new one, as
 * the wizard does (the core spec's sign-in provider). The shipped page's
 * other Settings behaviour (Save unavailable until something changes,
 * Show and Copy, the confirm dialogs) is the core spec's; the prototype
 * shows only the layout of each section.
 */
(function () {
  "use strict";

  /** Shows the chosen provider's fields and redirect URI. */
  function initProvider() {
    var choices = document.querySelectorAll("[data-provider-choice]");
    var redirect = document.getElementById("s-redirect");
    var secret = document.getElementById("s-secret");
    var secretHelp = document.querySelector("[data-secret-help]");
    var clientId = document.getElementById("s-client-id");
    var tenant = document.getElementById("s-tenant");
    if (!choices.length || !redirect) {
      return;
    }
    // The saved app is what the server rendered (defaultValue): a field
    // the browser restored after an edit must still count as a change.
    var saved = {
      provider: secret.getAttribute("data-saved-provider"),
      clientId: clientId.defaultValue.trim(),
      tenant: tenant.defaultValue.trim().toLowerCase(),
    };
    /**
     * Says whether the saved secret still belongs to the app chosen,
     * compared as the server compares: trimmed, the tenant GUID in any case.
     */
    function sameApp(chosen) {
      return chosen === saved.provider && clientId.value.trim() === saved.clientId &&
        (chosen !== "entra" || tenant.value.trim().toLowerCase() === saved.tenant);
    }
    /** Asks for a new secret once the saved one no longer fits. */
    function syncSecret(chosen) {
      var same = sameApp(chosen);
      // Only Microsoft Entra lists a secret's Value beside its Secret ID.
      // The sign-in secret is never revealed (credential-store spec).
      secretHelp.textContent = same ?
        "A client secret is saved; it is never shown. Enter a new one only to replace it." :
        (chosen === "entra" ? "Paste the new app's secret: its Value, not its Secret ID." : "Paste the new app's client secret.") +
        " It is never shown once saved.";
      secret.placeholder = same ? "Saved" : "";
    }
    /** Applies the checked choice to every provider-specific element. */
    function sync() {
      var chosen = document.querySelector("[data-provider-choice]:checked").value;
      document.querySelectorAll("[data-provider]").forEach(function (el) {
        el.hidden = el.getAttribute("data-provider") !== chosen;
        el.querySelectorAll("input").forEach(function (input) {
          input.disabled = el.hidden;
        });
      });
      redirect.value = redirect.getAttribute("data-redirect-" + chosen);
      syncSecret(chosen);
    }
    choices.forEach(function (choice) {
      choice.addEventListener("change", sync);
    });
    [clientId, tenant].forEach(function (field) {
      field.addEventListener("input", sync);
    });
    sync();
    // A page restored from the back/forward cache may have its radio
    // restored without a change event (UI-R-013).
    window.addEventListener("pageshow", function (event) {
      if (event.persisted) {
        sync();
      }
    });
  }

  initProvider();
})();
