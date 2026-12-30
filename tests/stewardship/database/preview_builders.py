"""Age signed previews past their lifetime."""

from contextlib import contextmanager
from time import time
from types import SimpleNamespace

from django.core import signing


@contextmanager
def previews_aged(monkeypatch, seconds=301):
    """Make every signature look ``seconds`` old to Django's signing clock.

    Only ``signing``'s own clock moves, so sessions, sign-in freshness and the
    database clock stay current and only the preview lifetime can refuse.
    """
    with monkeypatch.context() as patch:
        patch.setattr(signing, "time", SimpleNamespace(time=lambda: time() + seconds))
        yield
