"""Routes for the Sync core pages."""

from django.urls import include, path

from parishkit.sync.accounts import views as accounts
from parishkit.sync.logbook import pages as logbook_pages
from parishkit.sync.logbook import views as logbook
from parishkit.sync.setup import views as setup

from . import credential_actions, credentials_page, escrow, settings_page, views

app_name = "sync"

urlpatterns = [
    path("health", views.health, name="health"),
    path("sign-in/", accounts.sign_in, name="sign-in"),
    path("sign-in/start/", accounts.start, name="sign-in-start"),
    path("sign-out/", accounts.sign_out, name="sign-out"),
    path("account/appearance/", accounts.set_appearance, name="appearance"),
    # Answers for the in-place helper (sync.js), never pages.
    path("session/csrf-token", views.csrf_token, name="csrf-token"),
    path("session/state", views.state, name="state"),
    # The escrow notice's Confirm (core.escrow), shown on every page.
    path("escrow/confirm/", escrow.confirm, name="escrow-confirm"),
    path("setup/", setup.enter, name="setup"),
    path("setup/left/", setup.left, name="setup-left"),
    # The setup pages' passive state read (sync.js), never a page.
    path("setup/state", setup.state, name="setup-state"),
    path("setup/<slug:name>/", setup.step, name="setup-step"),
    path("", views.placeholder("dashboard", "Dashboard"), name="dashboard"),
    *(
        path(f"{name}/", views.placeholder(name, title), name=name)
        for name, title in views.PAGES
        if name
        not in {"dashboard", "credentials", "settings", "modules", "logs", "audit"}
    ),
    # The Logs and Audit pages (logbook.pages), their exports and the log
    # tail (logbook.views).
    path("logs/", logbook_pages.logs_page, name="logs"),
    path("audit/", logbook_pages.audit_page, name="audit"),
    *(
        path(
            f"{kind}/export.{fmt}",
            logbook.export,
            {"kind": kind, "fmt": fmt},
            name=f"{kind}-export-{fmt}",
        )
        for kind in ("logs", "audit")
        for fmt in ("csv", "jsonl")
    ),
    path("logs/tail.json", logbook.tail, name="logs-tail"),
    path("credentials/", credentials_page.credentials_page, name="credentials"),
    path("credentials/bind/", credentials_page.bind, name="credentials-bind"),
    path("credentials/add/", credential_actions.add_choose, name="credential-kinds"),
    path(
        "credentials/add/<str:kind>/",
        credential_actions.add,
        name="credential-add",
    ),
    # A credential's internal name (``credentials.new_name``) has a dot, so
    # it never collides with "add" or "bind".
    path("credentials/<str:name>/", credential_actions.credential, name="credential"),
    path(
        "credentials/<str:name>/replace/",
        credential_actions.replace,
        name="credential-replace",
    ),
    path(
        "credentials/<str:name>/delete/",
        credential_actions.delete,
        name="credential-delete",
    ),
    path(
        "credentials/<str:name>/reveal/",
        credential_actions.reveal,
        name="credential-reveal",
    ),
    # The Modules page and the generated module pages (#2216).
    path("modules/", include("parishkit.sync.modules.urls")),
    path("settings/", settings_page.settings_page, name="settings"),
    path("settings/provider/", settings_page.provider, name="settings-provider"),
    path("settings/timezone/", settings_page.timezone, name="settings-timezone"),
    path("settings/logs/", settings_page.logs, name="settings-logs"),
    path(
        "settings/administrators/add/",
        settings_page.add_administrator,
        name="settings-add",
    ),
    path(
        "settings/administrators/<int:entry_id>/remove/",
        settings_page.remove_administrator,
        name="settings-remove",
    ),
    path(
        "settings/administrators/<int:entry_id>/reset/",
        settings_page.reset_administrator,
        name="settings-reset",
    ),
]
