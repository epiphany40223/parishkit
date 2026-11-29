"""Root URL configuration for ParishKit Sync."""

from django.urls import include, path

urlpatterns = [path("", include("parishkit.sync.core.urls"))]
