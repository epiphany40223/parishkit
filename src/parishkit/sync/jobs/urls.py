"""Routes for the Runs page (#2214), included by the core routes under
``runs/`` so their names share the ``sync`` namespace."""

from django.urls import path

from . import history, settings_views, views

urlpatterns = [
    path("", views.runs_page, name="runs"),
    path("past/", history.past_runs, name="past-runs"),
    path("<int:number>/", history.one_run, name="run"),
    path("<int:number>/cancel/", views.cancel, name="run-cancel"),
    path("<slug:module>/<slug:job>/run/", views.run_now, name="job-run"),
    path("<slug:module>/<slug:job>/turn-on/", views.turn_on, name="job-turn-on"),
    path(
        "<slug:module>/<slug:job>/settings/",
        settings_views.job_settings,
        name="job-settings",
    ),
]
