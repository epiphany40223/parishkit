"""Root URL configuration for ParishKit Sync."""

from django.urls import include, path

urlpatterns = [path("", include("parishkit.sync.core.urls"))]

# Whole-page states in Sync's frame, never Django's defaults (UI-R-003).
handler404 = "parishkit.sync.core.views.page_not_found"
handler500 = "parishkit.sync.core.views.server_error"
