"""Route one closed outbox Task type to independently admitted purpose owners."""

from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.family_delivery_process import weekly_session

from .dispatch import Handler
from .family_mail_delivery_tasks import delivery_handler as campaign_handler
from .leader_email_owner import LEADER
from .operational_mail_tasks import delivery_handler as alert_handler
from .operational_owner import OPERATIONAL
from .outbox_models import OutboxMessage
from .ownership import lock_task_claim
from .queues import WorkQueue
from .security_owner import SECURITY
from .storage import _status


def delivery_handler(
    store,
    *,
    private=None,
    public_origin=None,
    credential_path=None,
    scheduler=False,
    batched=True,
    shared_stop=None,
    bulk=None,
):
    """Stored purpose selects a verifier; it never replaces that verifier's proof.

    ``batched`` selects the Family mail transport (deployment setting
    ``family_mail_transport``; see family_mail_delivery_tasks.delivery_handler).
    ``bulk`` attaches the bulk Family send (#430, the only path since
    #2520), which only ever takes scheduled Family mail, and, with the same
    batch size, Ministry leader email batches (#2417), which only ever take
    leader emails over their own weekly helper session. Each drain returns
    at once for any other hint, so the handler's entry point runs both.
    """
    campaign = campaign_handler(
        store,
        private=private,
        public_origin=public_origin,
        credential_path=credential_path,
        scheduler=scheduler,
        batched=batched,
        shared_stop=shared_stop,
        bulk=bulk,
    )
    # Each Administrator-routed owner keeps its own cohort, content and SQL
    # admission; the purpose only names which compiled owner must prove it.
    # Ministry leader emails (#1592) share the engine under their own owner,
    # and are sent in batches over one weekly helper session (#2417).
    batching = batched and not scheduler and bulk is not None
    alerts = {
        owner.purpose: alert_handler(
            store,
            credential_path=credential_path,
            scheduler=scheduler,
            owner=owner,
            **(
                {"session": weekly_session(), "bulk": bulk}
                if batching and owner is LEADER
                else {}
            ),
        )
        for owner in (OPERATIONAL, SECURITY, LEADER)
    }

    def owner(status):
        """Do not accept a purpose or recipient from a broker message or caller."""
        purpose = (
            OutboxMessage.objects.only("purpose")
            .get(pk=status.domain_request_id, task_id=status.root_id)
            .purpose
        )
        return alerts.get(purpose, campaign)

    def admit(action, status):
        """Recheck purpose ownership on every hint, claim, effect and transition."""
        return owner(status).admit(action, status)

    def recover(status):
        """The compiled owner retains its own uncertainty and deadline semantics."""
        return owner(status).recover(status)

    def execute(execution):
        """Choose under the live claim, then release SQL locks before provider IO."""
        with work_transaction():
            selected = owner(_status(lock_task_claim(execution.claim)))
        return selected.execute(execution)

    return Handler(
        WorkQueue.MAIL,
        admit,
        execute,
        recover=recover,
        scope=work_transaction,
        bulk=_both(campaign.bulk, alerts[LEADER.purpose].bulk),
    )


def _both(*drains):
    """One bulk entry point running each drain in turn, or None without any.

    Each drain starts only for a hint of its own purpose (scheduled Family
    mail, or a Ministry leader email) and returns 0 at once for any other.
    """
    present = [drain for drain in drains if drain is not None]
    if not present:
        return None

    def run(run_id, **options):
        """Offer the hint to every drain; at most one finds it its own."""
        return sum(drain(run_id, **options) for drain in present)

    return run
