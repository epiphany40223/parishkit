"""``campaign shares``, and the configuration pages' shared read step.

``campaign shares`` is Share options (``admin:share_settings``): the
campaign's options and the page's own editability check
(``campaign_views._state`` and ``_target``), through the page's own
request-free pieces, so the page and the command line cannot drift. Unlike
the page, which is only an editor and refuses to open for a locked
campaign, it reads a locked or live campaign too, with ``editable`` false.
``_read`` is the admission, snapshot and recheck the remaining per-page
commands share.

It admits passively with the page's ``CONFIGURE`` capability (so
Administrators only, and a read-only session reads), reads in one read
transaction, rechecks the session before reporting, and records nothing, as
the page's GET records nothing. It prints ``version``, the applied
configuration's digest, the base a later change is previewed against. The
values are the campaign's own, never a Family's. Parish settings,
Ministries and Parish logos are read with ``pk-admin get`` (#2780).
"""

from dataclasses import dataclass
from uuid import UUID

from .admin_reads import NotAvailable, ReadModel, _admit, _held, _recheck


@dataclass(frozen=True)
class CampaignShares(ReadModel):
    """One campaign's Share options and whether the page would edit them.

    ``editable`` is the page's own check (an unlocked current Testing draft
    that background work does not hold, with the financial module);
    ``short_names_editable`` whether the short labels can change now: when
    ``editable``, or on a live campaign, where nothing else can (#1569);
    ``financial`` whether the campaign has the financial module; ``options``
    each option's ``id``, ``name`` (the page's label), ``short_name`` (its
    short label, empty when unset, #1569) and ``free_text``, in order.
    """

    version: str
    campaign_id: UUID
    editable: bool
    short_names_editable: bool
    financial: bool
    options: list


def shares_model(configuration, campaign, editable, *, short_only=False):
    """``campaign shares``'s document from the page's ``_target``.

    The options are the page's own list (``share_views.EDITOR.current``).
    ``short_only`` is the page's ``short_labels_only``: a live campaign
    whose short labels alone can change (#1569).
    """
    from .accounts.share_views import EDITOR

    financial = EDITOR.module in campaign.active_configuration.values["modules"]
    return CampaignShares(
        version=configuration.active_configuration.digest,
        campaign_id=campaign.pk,
        editable=editable and financial,
        short_names_editable=(editable or short_only) and financial,
        financial=financial,
        options=[
            {
                "id": option["id"],
                "name": option["label"],
                "short_name": option.get("short_label", ""),
                "free_text": option["free_text"],
            }
            for option in EDITOR.current(campaign)
        ],
    )


def _read(caller, service, read):
    """Admit, run ``read()`` in one read snapshot, then recheck.

    A ``NotAvailable`` from the read is reported only after the session
    recheck, so an ended session is exit 5 rather than a refusal.
    """
    from .accounts.policy import Capability
    from .campaigns.work_locks import read_transaction

    def step():
        """One attempt, repeated by ``_held`` while a change activates."""
        actor = _admit(caller, service.store, Capability.CONFIGURE)
        try:
            with read_transaction():
                model = read()
        except NotAvailable:
            _recheck(caller, service.store, actor, Capability.CONFIGURE)
            raise
        _recheck(caller, service.store, actor, Capability.CONFIGURE)
        return model

    return _held(step)


def read_shares(caller, service, campaign_id):
    """``campaign shares``: one campaign's Share options, the current by default.

    An unknown campaign, or no current campaign, is ``not_available``.
    """
    from .accounts.campaign_views import _state, _target
    from .accounts.option_editing import short_labels_only

    def read():
        """The page's campaign state and target check, without its refusal."""
        configuration, campaigns, _, held, _ = _state(service)
        target = campaign_id or configuration.current_campaign_id
        if target is None:
            raise NotAvailable("There is no current campaign.")
        try:
            campaign, editable = _target(configuration, campaigns, held, target)
        except KeyError:
            # A KeyError is a bug, never "no such campaign": internal.
            raise
        except LookupError:
            raise NotAvailable("No such campaign.") from None
        return shares_model(
            configuration,
            campaign,
            editable,
            short_only=short_labels_only(configuration, campaign, held, editable),
        )

    return _read(caller, service, read)
