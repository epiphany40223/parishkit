"""Who may read a retained Ministry export capture.

No new one is requested: #2780 retired ``export ministry``, the last way
in. A capture an installation already holds keeps its export page, which
checks its reader here.
"""

from parishkit.stewardship.accounts.policy import Capability, allows


def scope_authorized(principal, scope):
    """Retained operational columns cannot pass through a later role downgrade."""
    return allows(principal, Capability.MINISTRY_REPORT) or (
        scope.get("operational") is False
        and bool(scope.get("ministries"))
        and all(
            allows(principal, Capability.MINISTRY_REPORT, ministry_id=value)
            for value in scope["ministries"]
        )
    )
