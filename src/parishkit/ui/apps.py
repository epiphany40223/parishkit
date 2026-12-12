"""Django app configuration for the ParishKit family layer."""

from django.apps import AppConfig


class UiConfig(AppConfig):
    """The family layer's static files, under ``static/parishkit/``, and its
    shared template partials, under ``templates/parishkit/`` (the
    irreversible caution, UI-R-024).

    Only an app so that a product's staticfiles finders and app template
    loader pick the files up: it has no models or views.
    """

    name = "parishkit.ui"
    label = "parishkit_ui"
    verbose_name = "ParishKit UI"
