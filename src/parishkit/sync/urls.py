"""Root URL configuration for ParishKit Sync."""

from django.urls import include, path

from parishkit.sync.accounts import views as accounts

urlpatterns = [
    path("", include("parishkit.sync.core.urls")),
    # allauth builds the redirect URI by reversing this exact, unnamespaced
    # name with the provider ID ("google" or "entra").
    path(
        "sign-in/<str:provider_id>/callback/",
        accounts.callback,
        name="openid_connect_callback",
    ),
]

# Whole-page states in Sync's frame, never Django's defaults (UI-R-003).
handler404 = "parishkit.sync.core.views.page_not_found"
handler500 = "parishkit.sync.core.views.server_error"
