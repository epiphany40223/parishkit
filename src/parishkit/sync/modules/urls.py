"""Routes for the generated module pages (#2216), included by the core
routes under ``modules/`` so their names share the ``sync`` namespace."""

from django.urls import path

from . import views

urlpatterns = [
    path("", views.modules_list, name="modules"),
    path("<slug:name>/", views.module_page, name="module"),
    path("<slug:name>/enabled/", views.module_enabled, name="module-enabled"),
    path("<slug:name>/revert/", views.module_revert, name="module-revert"),
    path("<slug:name>/reset/", views.module_reset, name="module-reset"),
    path("<slug:name>/<slug:collection>/new/", views.record_new, name="record-new"),
    path(
        "<slug:name>/<slug:collection>/<str:record_id>/",
        views.record_page,
        name="record",
    ),
    path(
        "<slug:name>/<slug:collection>/<str:record_id>/revert/",
        views.record_revert,
        name="record-revert",
    ),
]
