"""The compiled shape of an Administrator-routed mail owner.

Operational incident alerts and login-policy security alerts share one
delivery contract: a SQL-created immutable source row, a frozen per-source
recipient cohort captured by a fenced preparation Task, one outbox message
per address, and a private MAIL helper that recompiles fixed content. What
differs is closed here, per owner, so neither can borrow the other's source,
recipients, content or SQL admission.

Ministry leader emails (#1592) use the same engine under a third owner. They
are routed like campaign mail rather than as operational mail: to the
Testing recipient in Testing (``testing_routed``), so their routing class
follows the mode instead of being ``operational``.
"""

from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True)
class AlertOwner:
    """Closed per-purpose facts and callables; never a caller-supplied choice."""

    purpose: str
    label: str
    task_type: str
    namespace: UUID
    source_field: str
    cohort_model: type
    recipient_model: type
    cohort_table: str
    recipient_table: str
    configured: Callable[[], bool]
    pending_sources: Callable[[int], tuple]
    source_exists: Callable[[UUID], bool]
    capture: Callable[..., object]
    alert: Callable[..., object]
    mail_render: Callable[..., tuple]
    current_mail: Callable[..., tuple]
    recipient_current: Callable[..., bool]
    submit: Callable[..., object]
    # Whether the owner's messages are routed by mode (to the Testing
    # recipient in Testing) instead of as operational mail.
    testing_routed: bool = False
    # Whether each recipient row keeps its compiled subject and bodies, which
    # every later attempt sends again instead of recompiling them.
    keeps_content: bool = False
    # held(message): whether an unsent message waits without being claimed
    # (a Production Ministry leader email while mail is paused). Admission
    # refuses its hint and claim, writing nothing, as it does for paused
    # campaign mail, so a long pause does not claim it again every retry.
    held: Callable[..., bool] | None = None
    # superseded(source_id): whether a source not yet prepared can no longer
    # be sent as recorded (a Ministry leader request whose mode or Testing
    # recipient changed since Apply). Preparation then cancels its Task
    # instead of failing it.
    superseded: Callable[..., bool] | None = None
    # gives_way(message): whether an unsent message waits because a later one
    # that says all of it is about to go to the same person. Asked only for a
    # claim, in the mail process, which alone may read the addresses.
    gives_way: Callable[..., bool] | None = None
    # overtaken(message): whether such a later one was delivered. Only then is
    # the unsent message cancelled (operational incident alerts, #4434).
    overtaken: Callable[..., bool] | None = None

    def __post_init__(self):
        """Reject an owner assembled from anything but closed, typed parts."""
        if (
            self.purpose not in ("operational", "security_event", "leader_email")
            or self.testing_routed is not (self.purpose == "leader_email")
            or not isinstance(self.namespace, UUID)
            or not all(
                callable(getattr(self, name))
                for name in (
                    "configured",
                    "pending_sources",
                    "source_exists",
                    "capture",
                    "alert",
                    "mail_render",
                    "current_mail",
                    "recipient_current",
                    "submit",
                )
            )
        ):
            raise TypeError("An alert owner requires closed, typed parts.")

    def source_id(self, cohort):
        """The opaque source identity this cohort was captured for."""
        return getattr(cohort, self.source_field)

    def routing(self, mode):
        """The routing class of this owner's message in ``mode``."""
        if not self.testing_routed:
            return "operational"
        return {"testing": "testing_override", "production": "production"}[mode]

    @property
    def routings(self):
        """Every routing class this owner's messages may have."""
        if not self.testing_routed:
            return ("operational",)
        return ("testing_override", "production")
