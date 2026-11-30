"""The only authentication backend: restores sessions, never checks a password.

Sign-in happens through the identity provider (``signin``), which logs the
administrator in directly. This backend's ``authenticate`` therefore
always returns ``None``, so no password (or anything else) can sign in.
``get_user`` restores a session only while its user still backs a bound
allowlist entry.
"""

from django.contrib.auth import get_user_model


class AllowlistBackend:
    """Restore sessions of users with a bound allowlist entry."""

    def authenticate(self, request, **credentials):
        """Never authenticates: there are no local passwords."""
        return None

    def get_user(self, user_id):
        """Return the session's user if its allowlist entry is still bound."""
        user = (
            get_user_model()
            .objects.filter(pk=user_id, is_active=True)
            .select_related("allowlist_entry")
            .first()
        )
        entry = getattr(user, "allowlist_entry", None) if user else None
        return user if entry is not None and entry.bound else None

    # Permissions are not used: every administrator may do everything.
    def has_perm(self, user_obj, perm, obj=None):
        """No Django permissions are granted through this backend."""
        return False
