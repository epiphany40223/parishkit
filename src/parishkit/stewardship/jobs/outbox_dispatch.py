"""Route one closed outbox Task type to independently admitted purpose owners."""

from parishkit.stewardship.campaigns.work_locks import work_transaction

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
    #2520), which only ever takes scheduled Family mail, so it is the
    Family owner's entry point.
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
    # Ministry leader emails (#1592) share the engine under their own owner.
    alerts = {
        owner.purpose: alert_handler(
            store, credential_path=credential_path, scheduler=scheduler, owner=owner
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
        bulk=campaign.bulk,
    )
