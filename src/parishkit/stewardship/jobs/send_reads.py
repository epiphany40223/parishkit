"""Mail queue and Family email send reads, moved out of their Admin pages' views.

The Mail queue (``mail_queue_views``, with its Family send panel) and
Family email history (``send_history_views``) read the queue and the
current campaign's sends through these functions, and so does the Admin
automation command line (ADM-11), so the page and the command count the
same way. Each read
runs in one ``read_transaction`` snapshot and takes no lock, in particular
not the global work-order lock the sending workers take, so watching a send
never slows it down. Nothing here takes a request or checks authority.
"""

from dataclasses import replace

from parishkit.stewardship.accounts.actor_names import actor_names, actor_of
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.campaigns.runtime import _now as campaign_now
from parishkit.stewardship.campaigns.work_locks import read_transaction
from parishkit.stewardship.web.tables import WINDOW_SIZES, paginate

from .mail_queue import read_queue
from .ownership import database_now
from .send_history import count_row, list_sends, mark_live, mark_rest
from .send_progress import (
    PREPARING,
    mail_preparation,
    progress,
    read_send,
    upcoming,
)
from .send_rest_offer import read_offer

# Sends per history page. A campaign has a handful (the invitation and each
# reminder, in Testing and in Production), so one page usually holds them
# all. Every shown send is counted, so there is no "All": at most 100 per
# page.
PAGE_SIZE = 25
SIZES = tuple(str(size) for size in WINDOW_SIZES)


def _configuration():
    """The system configuration with its current campaign, or None if unavailable.

    Unavailable means no configuration yet, or a restore still under review.
    """
    configuration = SystemConfiguration.objects.select_related(
        "current_campaign"
    ).first()
    if configuration is None or configuration.restore_review_required:
        return None
    return configuration


def read_progress():
    """Read the current send in one read-only snapshot, without any lock.

    Returns ``campaign``, ``testing``, ``paused``, ``send`` (a
    ``send_progress.SendProgress`` or None), ``upcoming`` (a Production
    send about to start), ``preparation`` (go-live's unfinished mail
    preparation, ``send_progress.mail_preparation``'s state, or None; #3724)
    and ``stopped_by`` (the Administrator who stopped the send shown, an
    ``actor_names.Actor``, or None; #531), or None when the system is
    unavailable. System health reads its Family send line
    through it too.
    """
    with read_transaction():
        configuration = _configuration()
        if configuration is None:
            return None
        campaign = configuration.current_campaign
        production = configuration.mode == "production"
        # The current mode's mail is paused (Testing's too, #531); use the
        # pause control itself, since messages are held one by one as
        # workers reach them.
        paused = bool(campaign and campaign.delivery_paused)
        sent = soon = stopper = preparation = None
        if campaign is not None:
            cycle = campaign.production_cycle if production else 0
            now = database_now()
            counts = read_send(campaign.pk, configuration.mode, cycle, now)
            sent = None if counts is None else progress(counts, paused=paused)
            if counts is not None and counts.stopped_at is not None:
                stopper = actor_of(actor_names([counts.stopped_by]), counts.stopped_by)
            preparation = mail_preparation(campaign.pk, configuration.mode)
            if sent is None or not sent.active:
                # While go-live's preparation is unfinished it decides: once
                # it has failed, no send starts until it is retried (#3724).
                soon = (
                    preparation == PREPARING
                    if preparation
                    else upcoming(campaign, configuration.mode, cycle, now)
                )
        return {
            "campaign": campaign,
            "testing": not production,
            "paused": paused,
            "send": sent,
            "upcoming": bool(soon),
            "preparation": preparation,
            "stopped_by": stopper,
        }


def read_mail_queue():
    """Read the Mail queue and its Family send panel in one lock-free snapshot.

    Returns ``read_progress``'s values plus ``queue`` (a
    ``mail_queue.QueueCounts`` for the operating mode), ``rest`` (Send to
    the rest's offer line, a ``send_rest_offer.RestOffer``, or None; #2546),
    ``stop_waits`` (Stop this send is drawn unavailable, because go-live's
    catch-up is unfinished; #3722) and ``rest_by`` (the offer's stop's and
    its pending request's Administrators, each an ``actor_names.Actor``), or
    None when the system is unavailable. The nested snapshot is the outer
    one, so the queue, the Family send and the offer are counted at the same
    instant.
    """
    with read_transaction():
        data = read_progress()
        if data is None:
            return None
        mode = "testing" if data["testing"] else "production"
        campaign = data["campaign"]
        rest, by, waits = None, {}, False
        if campaign is not None:
            cycle = campaign.production_cycle if mode == "production" else 0
            shown = data["send"].counts if data["send"] else None
            # The unfinished catch-up that stop_waits refuses a stop for.
            waits = bool(shown and shown.stoppable and data["preparation"])
            # The campaign clock, as Send to the rest's preview reads it: the
            # new send time and the reminder rule are campaign times.
            rest = read_offer(campaign, mode, cycle, campaign_now(), shown)
        if rest is not None:
            names = actor_names([rest.stopped_by, rest.requested_by])
            by = {
                "stopped": actor_of(names, rest.stopped_by),
                "requested": actor_of(names, rest.requested_by),
            }
        return data | {
            "queue": read_queue(mode),
            "rest": rest,
            "rest_by": by,
            "stop_waits": waits,
        }


def read_stopped(configuration):
    """The stopped send Home names, or None while none leaves Families out (#4051).

    Mail queue's own offer (``read_offer``), so the two never disagree:
    which send, whether it is still stopped and how many Families it has not
    reached. None once Send to the rest is chosen (the offer says it is being
    applied; should that change fail, the offer and the line are back) and
    once no Family is left. ``families`` is None while it can't be known, as
    Mail queue then names no number either. None in Testing: a rehearsal's
    stop keeps no email from a Family. Runs in the caller's snapshot.
    """
    if configuration.mode != "production":
        return None
    campaign = configuration.current_campaign
    cycle = campaign.production_cycle
    offer = read_offer(campaign, "production", cycle, campaign_now())
    if offer is None or offer.state in ("pending", "nobody"):
        return None
    return offer


def audited_count(queue):
    """The emails an audited Mail queue view showed: the operating mode's queued."""
    return queue.total


def read_history(parameters):
    """List the sends and count the shown page in one lock-free snapshot.

    ``parameters`` holds the already-filtered ``page`` and ``size``. Returns
    ``campaign`` and ``table`` (a ``web.tables.TablePage`` of
    ``send_history.SendRow``), or None when the system is unavailable.
    """
    with read_transaction():
        configuration = _configuration()
        if configuration is None:
            return None
        campaign = configuration.current_campaign
        if parameters.get("size", str(PAGE_SIZE)) not in SIZES:
            raise ValueError("Unsupported table page size.")
        table = replace(
            paginate(
                list_sends(campaign.pk) if campaign else [],
                parameters,
                default=PAGE_SIZE,
            ),
            sizes=WINDOW_SIZES,
            allow_all=False,
        )
        if campaign is not None and table.rows:
            mode = configuration.mode
            # Either mode's mail can be paused (see read_progress).
            paused = campaign.delivery_paused
            now = database_now()
            rows = [
                count_row(campaign, sent, mode=mode, paused=paused, now=now)
                for sent in table.rows
            ]
            # Only the send the progress panel shows links to it, so read
            # the panel's choice when any shown send is in progress.
            if any(row.current and row.send.active for row in rows):
                cycle = campaign.production_cycle if mode == "production" else 0
                rows = mark_live(rows, read_send(campaign.pk, mode, cycle, now))
            # Likewise Send to the rest's offer, only when a shown send of
            # this mode is stopped (#3741). It reuses that row's counts when
            # it is the send the offer reads.
            halted = [row for row in rows if row.current and row.stopped]
            if halted:
                cycle = campaign.production_cycle if mode == "production" else 0
                shown = halted[0].send.counts
                rows = mark_rest(
                    rows, read_offer(campaign, mode, cycle, campaign_now(), shown)
                )
            table = replace(table, rows=rows)
        return {"campaign": campaign, "table": table}
