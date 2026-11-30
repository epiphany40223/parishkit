"""The gunicorn application that ``parishkit-sync serve`` runs in-process."""

from gunicorn.app.base import BaseApplication

from parishkit.sync import runtime


class SyncApplication(BaseApplication):
    """gunicorn application configured only from ``gunicorn_conf``."""

    def load_config(self):
        """Copy each ``gunicorn_conf`` value that names a gunicorn setting.

        This is gunicorn's documented custom-application pattern; it keeps
        gunicorn's own command-line parsing out of ``parishkit-sync``.
        """
        from parishkit.sync import gunicorn_conf

        for key, value in vars(gunicorn_conf).items():
            if key in self.cfg.settings:
                self.cfg.set(key, value)
        self.cfg.set("bind", [runtime.current().bind])

    def load(self):
        """Import the WSGI application (in the worker, since nothing preloads)."""
        from parishkit.sync.wsgi import application

        return application
