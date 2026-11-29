"""WSGI entry point; ``parishkit-sync serve`` loads it inside gunicorn."""

import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "parishkit.sync.settings.production")

application = get_wsgi_application()
