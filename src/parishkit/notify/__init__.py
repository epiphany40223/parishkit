"""Notification providers: send a short operational message somewhere.

``Notifier`` (in ``base``) is the interface; each back-end lives in its own
module (``slack``) and is imported only when chosen, so its optional
dependency is needed only by installations that use it. The CLI tools'
logging handler (``parishkit.logging.SlackLogHandler``) and ParishKit Sync's
alerts both send through it.
"""
