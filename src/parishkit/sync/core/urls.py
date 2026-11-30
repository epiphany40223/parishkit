"""Routes for the Sync core pages."""

from django.urls import path

from parishkit.sync.accounts import views as accounts
from parishkit.sync.setup import views as setup

from . import credentials_page, escrow, settings_page, views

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
        if name not in {"dashboard", "credentials", "settings"}
    ),
    path("credentials/", credentials_page.credentials_page, name="credentials"),
    path("credentials/bind/", credentials_page.bind, name="credentials-bind"),
    path("settings/", settings_page.settings_page, name="settings"),
    path("settings/provider/", settings_page.provider, name="settings-provider"),
    path("settings/timezone/", settings_page.timezone, name="settings-timezone"),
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
