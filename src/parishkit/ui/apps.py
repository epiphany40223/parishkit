"""Django app configuration for the ParishKit family layer."""

from django.apps import AppConfig


class UiConfig(AppConfig):
    """The family layer's static files, under ``static/parishkit/``.

    Only an app so that a product's staticfiles finders pick the files up:
    it has no models, templates or views.
    """

    name = "parishkit.ui"
    label = "parishkit_ui"
    verbose_name = "ParishKit UI"
