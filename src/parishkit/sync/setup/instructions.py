"""The text the host commands print alongside a new setup token."""

from django.conf import settings


def setup_url() -> str:
    """The setup wizard's address, from the portal's first DNS name if known."""
    hosts = [host for host in settings.ALLOWED_HOSTS if host and host != "*"]
    if not hosts:
        return "https://<your Sync address>/setup/"
    return f"https://{hosts[0].lstrip('.')}/setup/"


def setup_instructions(token: str) -> str:
    """Tell the operator where to go and what to enter.

    The token is printed for the operator to copy and is not in the URL,
    so it never reaches a proxy's access log.
    """
    return (
        f"Open {setup_url()} and enter this one-time setup token:\n\n"
        f"    {token}\n\n"
        "It works once: the first browser to enter it continues the setup. "
        "Running this command again replaces it."
    )
