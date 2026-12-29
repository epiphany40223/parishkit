"""Admin structural editing of the current campaign through exact YAML requests.

Creating another campaign is refused, since an installation runs one (#145):
the one campaign is created by Create the campaign (campaign_create_views,
#142; admin-portal spec, decision 11), the old New campaign address only
redirects here, and ``_target`` refuses a new draft for every caller.
"""

import hashlib
import json
from copy import copy
from urllib.parse import urlencode
from uuid import uuid4

from django.core import signing
from django.core.exceptions import ValidationError
from django.db import DatabaseError
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils.text import format_lazy
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_http_methods

from parishkit.config import ConfigError
from parishkit.stewardship.campaigns.active_roles import change_notes, roster_roles
from parishkit.stewardship.campaigns.configuration import (
    MINISTRY_INACTIVE_ROLES,
    MINISTRY_LEADER_ROLES,
)
from parishkit.stewardship.campaigns.credential_models import CampaignCredentialState
from parishkit.stewardship.campaigns.domain import CampaignState
from parishkit.stewardship.campaigns.leader_roles import effective_roles, role_choices
from parishkit.stewardship.campaigns.lifecycle import structural_edit_admitted
from parishkit.stewardship.campaigns.live_end_date import LIVE_STATES
from parishkit.stewardship.campaigns.live_ministries import live_ministries_editable
from parishkit.stewardship.campaigns.models import Campaign, CampaignWorkGate
from parishkit.stewardship.campaigns.single_campaign import creation_refused
from parishkit.stewardship.campaigns.work_locks import (
    read_transaction,
    work_transaction,
)
from parishkit.stewardship.source.catalog_names import (
    fund_display_name,
    ministry_display_name,
)
from parishkit.stewardship.source.ministry_catalog import (
    configured_organization,
    last_names,
)
from parishkit.stewardship.source.snapshot_models import SourceCurrent
from parishkit.stewardship.source.version_models import SnapshotFund, SnapshotMinistry
from parishkit.stewardship.storage import StaleRecordError
from parishkit.stewardship.web.contracts import filters
from parishkit.stewardship.web.refusals import (
    UserFacingError,
    UserFacingStale,
    stale_page,
    stale_typed,
    unexpected_fields,
    with_default_code,
)

from . import (
    admin_navigation,
    campaign_wizard,
    campaign_work_status,
    families_choice,
    field_tips,
    setup_help,
)
from .admin_editing import (
    confirm,
    direct_key,
    editable_configuration,
    error_response,
    form_action,
    principal,
    refuse_other_changes,
    sign_preview,
    summary_errors,
)
from .authentication import runtime
from .campaign_family_test import chosen_family_test_url
from .campaign_forms import CampaignSettingsForm, initial_fields
from .campaign_preview import describe_changes, leader_effect
from .left_out_texts import left_out_texts, left_out_words, shown_again_words
from .limiting import LimiterUnavailable
from .policy import Capability, allows
from .request_patch import build_candidate
from .sessions import authenticated_admin, passive_read

SALT = "stewardship-campaign-structure-preview-v1"
# The review's note when the change turns financial stewardship off.
REMOVES_SHARE_OPTIONS = _(
    "Disabling financial stewardship removes this draft's sharing options. "
    "Re-enabling it starts with the default options, not your customized "
    "labels. The previous configuration remains in retained history."
)
MULTIPLE_FIELDS = frozenset(
    {
        "ministry_duids",
        "fund_duids",
        "comparison_fund_duids",
        "ministry_leader_roles",
        "ministry_active_roles",
    }
)
# The form field of a live setting whose stored value has another name.
FIELD_NAMES = {MINISTRY_INACTIVE_ROLES: "ministry_active_roles"}
# What the form carries for itself: no setting, so never locked or compared.
CARRIED_FIELDS = frozenset(
    {"base_digest", "ministry_roles_offered", "ministries_offered"}
)
# The settings a live campaign may still change (#1119): its end date (#912),
# Ministry leader roles (#922), the roles that count as active (#3369, stored
# as those that don't) and Ministry selections (#342). Every other
# setting is drawn disabled in place, and Django's disabled fields take their
# saved values whatever is posted, so the server alone decides what a Review
# can change.
LIVE_FIELDS = (
    "end_date",
    "ministry_leader_roles",
    "ministry_inactive_roles",
    "ministry_duids",
)
# Why a setting is locked. Each locked field carries its reason in its "i"
# tip (UX conventions, Conditional fields), never in a line of its own. The
# reasons that background work holds a setting never say to reload: the page
# follows the hold and draws the setting again once it ends (#1619).
LOCKED_LIVE = _(
    "Locked: this campaign is scheduled or live in Production, so this setting "
    "can no longer change."
)
LOCKED_CLOSED = _(
    "Locked: this campaign has closed, so this setting can no longer change."
)
LOCKED_HELD = _(
    "Locked while background work or going live is under way. Background "
    "work usually finishes in minutes; going live holds it until it completes "
    "or is cancelled."
)
LOCKED_OTHER = _(
    "Locked: these settings change only on the current Testing-mode draft, "
    "before it has ever been live."
)
END_HELD = _(
    "The end date can change once the background work now running finishes, "
    "usually within minutes."
)
MINISTRIES_HELD = _(
    "The Ministries can change once the background work now running "
    "finishes, usually within minutes."
)
# A live Ministry change is reviewed on its own. SQL restores a refused live
# Ministry addition (one that a ParishSoft refresh dropped after the review)
# only for a request whose one update changes the Ministry selections alone
# (#342), so a combined request could never be refused cleanly.
MINISTRIES_ALONE = _(
    "Change the Ministries on their own: their review shows what the change "
    "touches, and it is applied by itself."
)
MINISTRIES_ALONE_FIX = _(
    "Put the end date and Ministry roles back as they were and review the "
    "Ministries; once that is applied, change the rest."
)
# A draft's dates and time zone, while it has mail schedules, are reviewed
# with every mailing on Dates and mail schedules (``_draft_review``), so they
# change on their own there; Save waits with these words meanwhile (#1330).
WINDOW_FIELDS = ("start_date", "end_date", "timezone")
DATES_ALONE = _(
    "Change the dates and time zone on their own: this campaign has mail "
    "schedules, and Dates and mail schedules reviews the new dates with every "
    "mailing. Save the other settings separately."
)
# A live campaign's end date: the help that replaces the draft's, since the
# date may move either way (#912).
LIVE_END_HELP = _(
    "The last day Families can respond, in the campaign's time zone. Choose a "
    "later day to extend the campaign or an earlier one to end it sooner. "
    "Family codes and links keep working until the end date you choose."
)
# The refusal of a Review that changes nothing. The page's change gate keeps
# Review unavailable then, so only a request that bypasses the page script
# meets it, in the review dialog (#750).
UNCHANGED = _("No settings have changed.")


def _state(service):
    """Pin current source, campaign lifecycle and all work gates beside applied YAML.

    A later lifecycle/source change invalidates the preview even when YAML has
    not changed. The caller owns the common work lock so the read is coherent
    with source promotion, lifecycle commands, and configuration installation.

    An installed configuration advances the runtime row, its sequence and the
    current campaign by one each. The fingerprint leaves those steps out: which
    configuration is applied is the digest's to say, and ``record_intent``
    compares that beside it (#3998). Every other step still changes it.
    """
    configuration = editable_configuration(service)
    campaigns = list(
        Campaign.objects.select_related("active_configuration").order_by("id")
    )
    source = SourceCurrent.objects.first()
    gates = list(
        CampaignWorkGate.objects.filter(state__in=("preparing", "running"))
        .order_by("id")
        .values_list("id", "version")
    )
    cleanup = CampaignCredentialState.objects.filter(go_live_gate=True).exists()
    installed = configuration.configuration_sequence
    scope = {
        "runtime": configuration.version - installed,
        "campaigns": [
            (
                str(row.pk),
                row.version - installed
                if row.pk == configuration.current_campaign_id
                else row.version,
            )
            for row in campaigns
        ],
        "source": str(source.snapshot_id) if source else None,
        "gates": [(str(key), version) for key, version in gates],
        "cleanup": cleanup,
    }
    fingerprint = hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()
    return configuration, campaigns, source, bool(gates) or cleanup, fingerprint


def _scope(service):
    """Confirmation rechecks the same domain version under intake's owning lock."""
    configuration, _, _, _, fingerprint = _state(service)
    return configuration, fingerprint


def _catalog(configuration, source, previous):
    """Expose Ministry/fund names only from the configured tenant's current corpus."""
    selected = set(previous.get("ministry_duids", []))
    financial = previous.get("financial") or {}
    retained_funds = set(financial.get("fund_duids", [])) | set(
        financial.get("comparison_fund_duids", [])
    )

    def missing_choices(identifiers, kind, organization_id=None):
        """Retain saved IDs, labelled by name and never by DUID (#1123).

        With the configured tenant's source promoted (``organization_id``),
        a saved Ministry or fund that its current data no longer has shows
        its last name (``last_names``). Without a promoted source, no name
        is borrowed from an unavailable tenant, so the label only says it is
        unavailable.
        """
        model, display = (
            (SnapshotMinistry, ministry_display_name)
            if kind == "ministry"
            else (SnapshotFund, fund_display_name)
        )
        known = last_names(model, organization_id, identifiers)
        choices = []
        for duid in sorted(identifiers):
            if duid in known:
                label = _("%(name)s (no longer in ParishSoft; retained selection)") % {
                    "name": display(duid, known[duid])
                }
            elif kind == "ministry":
                label = _("Unavailable Ministry (retained selection)")
            else:
                label = _("Unavailable fund (retained selection)")
            choices.append((str(duid), label))
        return choices

    organization = configured_organization(
        configuration.active_configuration.canonical_document
    )
    if (
        source is None
        or source.snapshot_id is None
        or str(source.organization_id) != organization
    ):
        return missing_choices(selected, "ministry"), missing_choices(
            retained_funds, "fund"
        )
    catalogs = []
    for model in (SnapshotMinistry, SnapshotFund):
        choices = []
        rows = list(
            model.objects.filter(snapshot_id=source.snapshot_id).select_related(
                "payload"
            )
        )
        for row in rows:
            duid, payload = int(row.source_key), row.payload.payload
            # Every Ministry in this snapshot can be chosen: upstream Ministry
            # activity is not reliable and there is no local override (#1267).
            # A fund keeps ParishSoft's own active flag.
            active = (
                model is SnapshotMinistry or payload.get("active", True) is not False
            )
            retained = selected if model is SnapshotMinistry else retained_funds
            if active or duid in retained:
                # A blank, null or odd ParishSoft name must not break
                # campaign settings (#341).
                name = (
                    ministry_display_name
                    if model is SnapshotMinistry
                    else fund_display_name
                )(duid, payload.get("name"))
                if not active:
                    name = _("%(name)s (inactive; retained selection)") % {"name": name}
                choices.append((str(duid), name))
        retained = selected if model is SnapshotMinistry else retained_funds
        choices.extend(
            missing_choices(
                retained - {int(row.source_key) for row in rows},
                "ministry" if model is SnapshotMinistry else "fund",
                source.organization_id,
            )
        )
        choices.sort(key=lambda row: (row[1].casefold(), int(row[0])))
        catalogs.append(choices)
    return catalogs


def _target(configuration, campaigns, held, campaign_id):
    """Structural mutation uses the canonical current-campaign guards.

    ``campaign_id`` None asks for a new draft, which is refused: an
    installation runs one campaign (#145; navigation rule 10).
    """
    if campaign_id is None:
        raise creation_refused()
    campaign = next((row for row in campaigns if row.pk == campaign_id), None)
    if campaign is None:
        raise LookupError("Campaign is unavailable.")
    editable = (
        not held
        and campaign.pk == configuration.current_campaign_id
        and configuration.mode == "testing"
        and structural_edit_admitted(
            CampaignState(campaign.state),
            ever_active=campaign.ever_active,
            locked=campaign.structural_locked,
        )
    )
    return campaign, editable


def _roles_editable(configuration, campaign, editable):
    """Whether a locked campaign's Ministry roles stay open (#922, #3369).

    True for a current campaign whose other settings are locked (a live one, or
    a draft while going live, which they don't stop: #4026), that is not archived
    and asks about Ministries. Any other draft changes them with its settings.
    """
    return (
        not editable
        and campaign.pk == configuration.current_campaign_id
        and campaign.state != "archived"
        and "ministry" in campaign.active_configuration.values["modules"]
    )


def _with_leader_roles(values):
    """A campaign's values with its effective leader roles filled in (#922).

    A campaign without the key uses the default roles, so a review compares
    a change with the roles really in effect, never with "Not set".
    """
    if "ministry" not in values["modules"] or MINISTRY_LEADER_ROLES in values:
        return values
    return {**values, MINISTRY_LEADER_ROLES: effective_roles(values)}


def _lock_reason(campaign, held):
    """Why this campaign's settings are locked, for each locked field's tip."""
    if campaign.structural_locked or campaign.ever_active:
        return LOCKED_LIVE if campaign.state in LIVE_STATES else LOCKED_CLOSED
    return LOCKED_HELD if held else LOCKED_OTHER


def _waiting(editable, reason, reasons):
    """Whether background work holds any of the page's settings now (#1619).

    ``reason`` is the locked fields' ``_lock_reason`` and ``reasons`` the
    fields' own (``_openness``), which name only held settings. The page then
    follows the campaign work status and draws itself again once the hold
    ends; a page whose locks no hold explains has nothing to wait for.
    """
    return not editable and (reason is LOCKED_HELD or bool(reasons))


def _openness(state, campaign, editable):
    """Which settings can change now, and why some held ones are locked.

    Returns ``(open_fields, live_at, reasons)``: the names of the fields the
    form leaves enabled (every one on an editable draft; on a live campaign
    its end date while it may move, #912, its leader roles, #922, the roles
    that count as active, #3369, and its Ministry selections, #342), the
    instant a live end date was found open
    at (``schedule_reads.live_end_at``, else None), and the locked fields
    whose tip gives a reason of their own: a live end date or Ministry list
    that background work alone holds says it can change once that work
    finishes (#944).
    """
    from .schedule_reads import live_end_at, live_end_held

    if editable:
        return (
            frozenset(CampaignSettingsForm.base_fields) - CARRIED_FIELDS,
            None,
            {},
        )
    configuration, held = state[0], state[3]
    live_at = live_end_at(state, campaign)
    open_fields, reasons = set(), {}
    if live_at is not None:
        open_fields.add("end_date")
    elif live_end_held(state, campaign):
        reasons["end_date"] = END_HELD
    if _roles_editable(configuration, campaign, editable):
        open_fields |= {"ministry_leader_roles", "ministry_active_roles"}
    if live_ministries_editable(campaign, configuration.current_campaign_id):
        if held:
            reasons["ministry_duids"] = MINISTRIES_HELD
        else:
            open_fields.add("ministry_duids")
    return frozenset(open_fields), live_at, reasons


def _settings_form(
    configuration,
    campaign,
    data=None,
    *,
    source=None,
    open_fields=None,
    reason=None,
    reasons=None,
    live_end=False,
):
    """The campaign's settings form, drawn from its applied values.

    ``source`` is the promoted source for the Ministry and fund names.
    ``open_fields`` names the fields that can change now (all of them when
    None); every other one is locked in place with ``reason`` in its tip, or
    with its own reason from ``reasons`` (a live end date or Ministry list
    that background work holds). ``live_end`` says a live campaign's end
    date is open, whose help then says it may move either way. A live
    campaign's open Ministry list offers only what may be added now.
    """
    previous = campaign.active_configuration.values
    ministries, funds = _catalog(configuration, source, previous)
    # A draft's settings are all open; a live campaign's few are judged by
    # their own reviews (the end date's, #912).
    whole = open_fields is None or "name" in open_fields
    if not whole and "ministry_duids" in open_fields:
        # A live campaign may add only Ministries ParishSoft still lists; the
        # installer and SQL check it again (#342).
        from .campaign_ministry_changes import addable

        ministries = addable(ministries, source, previous["ministry_duids"])
    initial = initial_fields(previous, digest=configuration.active_configuration.digest)
    leader_roles = (
        effective_roles(previous) if "ministry" in previous["modules"] else []
    )
    # A draft without Ministry stewardship still offers the default roles,
    # ticked, for when it is turned on.
    shown = leader_roles or effective_roles({})
    initial["ministry_leader_roles"] = shown
    roles = roster_roles()
    form = CampaignSettingsForm(
        data,
        initial=initial,
        previous=previous,
        ministries=ministries,
        funds=funds,
        leader_choices=role_choices(shown, roles),
        leader_roles=shown,
        roster_roles=roles,
        whole=whole,
    )
    # Same plain-language field help as the setup wizard (setup_help.py).
    setup_help.apply(form, setup_help.ADMIN_CAMPAIGN, replace=True)
    if open_fields is not None:
        lock_settings(
            form,
            open_fields=open_fields,
            reason=reason,
            reasons=reasons,
            live_end=live_end,
        )
    return form


def lock_settings(form, *, open_fields, reason, reasons=None, live_end=False):
    """Lock every field of ``form`` but ``open_fields``, each where it stands.

    Each locked field takes ``reason`` in its tip, or its own reason from
    ``reasons``. ``live_end`` gives a live campaign's open end date the help
    that says it may move either way (#912). The page's fixtures (browser
    tests) lock their forms the same way.
    """
    if live_end:
        field_tips.add(form.fields["end_date"], LIVE_END_HELP)
    for name, field in form.fields.items():
        if name not in CARRIED_FIELDS and name not in open_fields:
            field_tips.lock(field, (reasons or {}).get(name, reason))
    return form


def locked_refusal(name, reason, reasons):
    """The refusal of a change to ``name``, a setting locked now.

    ``reason`` is the locked fields' ``_lock_reason`` and ``reasons`` the
    fields' own (``_openness``). ``_refuse_locked_changes`` raises it for
    the page's Review (#463).
    """
    from .campaign_end_date import END_LOCKED

    why = (reasons or {}).get(name) or (END_LOCKED if name == "end_date" else reason)
    return UserFacingStale(
        _("Some settings you changed can no longer change now."),
        # A reason that already says to reload is not told twice. A held
        # setting's reason no longer says so, since a page drawn during the
        # hold follows it (#1619); a Review refused here was posted from a
        # page drawn before the hold, which does not, so it is told to.
        fix=why
        if why is END_LOCKED
        else format_lazy("{} {}", why, _("Reload this page to start again.")),
    )


def _refuse_locked_changes(form, open_fields, reason, reasons):
    """Refuse a Review that changes a setting locked since the page loaded.

    The page is drawn with the settings open then; background work, going
    live or the campaign's closing instant can lock some of them before
    Review, without changing the configuration's version. A locked field is
    disabled, so Django would quietly keep its saved value and drop the
    reader's change. Instead, the Review is refused (409, in the dialog)
    with that setting's reason: any posted locked field whose value differs
    from the saved one, and any post from a draft's whole form (it sends the
    name, which only an open draft sends) once the draft is locked, since
    unticked boxes are not sent and their change could not be seen. A live
    campaign's Ministry list with nothing chosen is not sent either: the
    page's ``ministries_offered`` says it was open, so it counts as empty
    (#3806).
    """

    def refuse(name):
        """The refusal naming why ``name`` is locked now."""
        return locked_refusal(name, reason, reasons)

    if "name" in form.data and "name" not in open_fields:
        raise refuse("name")
    sent = set(form.data)
    if form.data.get("ministries_offered"):
        sent.add("ministry_duids")
    for name, field in form.fields.items():
        if name in CARRIED_FIELDS | open_fields or name not in sent:
            continue
        key = form.add_prefix(name)
        posted = field.widget.value_from_datadict(form.data, form.files, key)
        # A disabled field never reports a change, so a copy that is not
        # disabled compares the posted value with the saved one.
        probe = copy(field)
        probe.disabled = False
        if probe.has_changed(form.get_initial_for_field(field, name), posted):
            raise refuse(name)


def offer_mending(form):
    """Let the page's Save (Save and continue in the wizard) be used at once.

    The page script holds it until a setting differs from the saved one
    (data-require-change). Here saving changes something although every setting is
    as saved, so the form's version field counts as a change. The page's fixtures
    (browser tests) use it too.
    """
    form.fields["base_digest"].widget.attrs |= {
        "data-change-setting": "",
        "data-saved-value": "",
    }


def _page(
    request,
    configuration,
    campaign,
    form,
    *,
    editable,
    open_fields,
    live_at,
    waiting=False,
    status=200,
):
    """Campaign settings: every setting once, open or locked where it stands.

    ``editable`` says the whole draft can change; ``open_fields`` names the
    fields that can change now and ``live_at`` is set while a live
    campaign's end date may move, whose field is then checked as it is
    typed (#944). While background work holds some of its settings
    (``waiting``, ``_waiting``) the page follows the campaign work status
    and re-reads itself once the hold ends (#1619). A Review refused for the
    values posted (``status`` 400)
    is this page with the form's errors and their summary, which the page
    script marks on the form it shows (UX conventions, Review dialog). A draft
    whose form leaves out a page's saved text says so, and its Save puts the
    text back with nothing else changed (#4191).
    """
    if open_fields:
        admin_navigation.place(request, flow="change", step="edit")
    left_out = editable and left_out_texts(
        configuration.active_configuration.canonical_document,
        campaign.pk,
        campaign.active_configuration.values,
    )
    if left_out:
        offer_mending(form)
    response = render(
        request,
        "stewardship/campaign-settings.html",
        {
            "configuration": configuration,
            "campaign": campaign,
            "form": form,
            "left_out": left_out_words(left_out) if left_out else None,
            "editable": editable,
            "open": bool(open_fields),
            # The end-date live check compares the typed date with this
            # saved ISO date (ui-v1.js); templates never format dates.
            "end_saved": None
            if live_at is None
            else campaign.active_configuration.values["end_date"],
            "end_check": None if live_at is None else end_check_words(),
            # A live campaign's open Ministry list says what a change does.
            "live_ministries": not editable and "ministry_duids" in open_fields,
            # The campaign's Families rule in words (#1393), always locked.
            "families_rule": families_choice.locked_words(
                campaign.active_configuration.values
            ),
            # Review waits while the Ministries and another setting both
            # changed, in the words the server refuses that with (#1330).
            "ministries_alone": MINISTRIES_ALONE,
            # A draft with mail schedules changes its dates on their own.
            "dates_alone": editable and has_schedules(configuration, campaign),
            "dates_alone_hint": DATES_ALONE,
            "family_test_url": chosen_family_test_url(configuration, campaign),
            # Review posts here, and the review dialog's Apply too.
            "page_url": request.path,
            # Once a change is applied, the dialog redraws the form's region
            # from this page's own address.
            "refresh_url": request.path,
            "errors": summary_errors(form) if status == 400 else [],
            # The campaign work status region while work holds settings.
            **(campaign_work_status.settings_context(True) if waiting else {}),
        },
        status=status,
    )
    if status != 200:
        response.stewardship_safe_error = True
        # The refusal log's code for this page's own refusal (#1444).
        with_default_code(response)
    return response


def end_check_words():
    """What the page script says about a live end date's check (#944), and
    the longest words its reserved line keeps room for (#1119)."""
    from .campaign_end_date import CHECK_FAILED, CHECKING, SIGNED_OUT, longest_answer

    return {
        "checking": CHECKING,
        "failed": CHECK_FAILED,
        "signed_out": SIGNED_OUT,
        "size": longest_answer(),
    }


# Settings whose words are a long list (every Ministry or fund named, every
# share option's label): a change of one keeps the full review's table even
# alone, since a "Field: old → new" line of two such lists is no shorter.
LONG_FIELDS = frozenset({"ministry_duids", "financial", "share_options"})


def _compact(changed):
    """Whether a change's review is a compact one (#1356, class A2).

    A change of one or two short settings (a name, the modules, a date)
    repeats only the form behind the dialog, plus each old value, so it is
    one "Field: old → new" line each. More settings, or a long one, keep the
    full review.
    """
    return len(changed) <= 2 and not LONG_FIELDS.intersection(changed)


def _review(request, review):
    """The signed review for the review dialog: a fragment, never a page.

    ``review`` holds each change (label, current and proposed), the change's
    notes and its signed ``preview``, which the dialog's Apply posts here;
    ``compact`` (``_compact``) draws the changes as one line each.
    """
    return render(
        request, "stewardship/campaign-settings-review.html", {"review": review}
    )


def _signed(actor, configuration, patch, fingerprint, key=None):
    """Sign a Campaign settings change (not a live end date) for Apply.

    ``key`` is a direct save's page-drawn request key (#1404 PR 4); a
    Review shown in the dialog takes a fresh one.
    """
    return sign_preview(
        actor=actor,
        configuration=configuration,
        patch=patch,
        salt=SALT,
        snapshot=fingerprint,
        key=key,
    )


def review_settings(
    service, actor, state, campaign, editable, opened, form, reason, key=None
):
    """The page's Review of a bound settings form, without a request (#463).

    Campaign settings' Review post calls this (``pk-admin campaign
    preview`` did too, until #2780 retired it). ``opened`` is ``_openness``'s
    ``(open_fields, live_at, reasons)`` and ``reason`` the locked fields'
    ``_lock_reason``. A change to a setting locked since the page loaded,
    or any change while nothing is open, is refused (``UserFacingStale``).
    Returns the review: ``kind`` (``settings``, ``end_date`` or
    ``ministries``, which confirmation it takes), ``values`` (each changed
    stored value as ``(before, after)``), the dialog's ``changes`` and
    ``notes``, a Ministries review's ``ministries``, an end date's
    ``replanned`` and the signed ``preview``. Returns None when the form now
    holds the refusal (the page answers 400 with it), or ``{"reconcile":
    values}`` when only a draft's dates change while it has mail schedules,
    which Dates and mail schedules reviews together. Nothing is requested.
    ``key`` signs a draft's change with a direct save's request key
    (``_signed``).
    """
    open_fields, live_at, reasons = opened
    _refuse_locked_changes(form, open_fields, reason, reasons)
    if not open_fields:
        raise UserFacingStale(
            _("These campaign settings are locked."),
            fix=_(
                "They can be changed only for the current draft "
                "campaign in Testing mode, before it has ever been "
                "active, and while no background work is running. "
                "A live campaign's end date, Ministries, Ministry leader "
                "roles and roles that count as active "
                "can still change here, while no background work is "
                "running."
            ),
        )
    if editable:
        return _draft_review(service, actor, state, campaign, form, key)
    return _live_review(service, actor, state, campaign, form, (open_fields, live_at))


def has_schedules(configuration, campaign):
    """Whether ``configuration`` holds a mail schedule of ``campaign``."""
    return any(
        row["values"]["campaign_id"] == str(campaign.pk)
        for row in configuration.active_configuration.canonical_document[
            "sections"
        ].get("schedules", [])
    )


def _answer(request, campaign, review, page):
    """Answer a Review post with ``review_settings``' result.

    ``page(status)`` draws this page again: a refusal held by the form is
    status 400. A draft's dates-only change with schedules leads to Dates
    and mail schedules' combined review, where every mailing is reconciled
    with the new dates; any other review is the dialog's fragment. Only here
    are its ``leaders`` counted (``_leaders``): nobody reads the review of a
    wizard's direct save.
    """
    if review is None:
        return page(400)
    if "reconcile" in review:
        return HttpResponseRedirect(
            reverse("admin:schedule_settings") + "?" + urlencode(review["reconcile"])
        )
    leaders = _leaders(campaign, review["values"])
    return _review(request, review | {"leaders": leaders})


def _draft_review(service, actor, state, campaign, form, key=None):
    """Review a draft's change: its review, or why it is refused.

    None means the form holds the refusal. A change of only the campaign's
    dates, while it has schedules, is ``{"reconcile": ...}``: Dates and
    mail schedules' combined review, where every mailing is reconciled with
    the new dates.

    A page that is in the form after this change shows its saved text again
    (``left_out_texts``, #4191), also when an earlier change left it out and
    nothing else changes now.
    """
    configuration, fingerprint = state[0], state[-1]
    if not form.is_valid():
        return None
    refuse_other_changes(form.cleaned_data["base_digest"], configuration)
    values = form.values()
    again = left_out_texts(
        configuration.active_configuration.canonical_document, campaign.pk, values
    )
    values["content_versions"] |= again
    previous = _with_leader_roles(campaign.active_configuration.values)
    changed = {
        key: value for key, value in values.items() if previous.get(key) != value
    }
    if not changed:
        raise UserFacingError(UNCHANGED, fix=_("Nothing was changed."))
    window = [name for name in WINDOW_FIELDS if name in changed]
    if window and has_schedules(configuration, campaign):
        # A text put back is no setting that somebody changed: it waits for the
        # next save here.
        if set(changed) - {*WINDOW_FIELDS, "content_versions"}:
            # At the first changed window field, in the words the page's
            # Save already waits with (data-change-alone, #1330).
            form.add_error(
                window[0], ValidationError(DATES_ALONE, code="schedules_first")
            )
            return None
        return {"reconcile": {name: values[name] for name in sorted(WINDOW_FIELDS)}}
    patch = [
        {
            "operation": "update",
            "section": "campaigns",
            "id": str(campaign.pk),
            "values": changed,
        }
    ]
    base = service.store.active()
    if base is None or base.digest != configuration.active_configuration.digest:
        raise stale_page()
    try:
        build_candidate(base, patch, candidate_id=uuid4())
    except ConfigError:
        form.add_error(
            None,
            ValidationError(
                _(
                    "Check the campaign name and dates. Existing invitation and "
                    "reminder times must remain within the campaign."
                ),
                code="candidate_refused",
            ),
        )
        return None
    removes_share_options = (
        bool(previous.get("share_options")) and "financial" not in values["modules"]
    )
    return {
        "kind": "settings",
        "values": _pairs(previous, changed),
        "changes": describe_changes(
            previous,
            values,
            ministries=form.fields["ministry_duids"].choices,
            funds=form.fields["fund_duids"].choices,
        ),
        "notes": [
            *([REMOVES_SHARE_OPTIONS] if removes_share_options else []),
            *([shown_again_words(again)] if again else []),
            *_role_notes(previous, changed),
        ],
        "compact": _compact(changed),
        "preview": _signed(actor, configuration, patch, fingerprint, key),
    }


def _role_notes(previous, changed):
    """What a change of the roles that count touches (#3369), else nothing."""
    if MINISTRY_INACTIVE_ROLES not in changed:
        return []
    return change_notes(
        previous.get(MINISTRY_INACTIVE_ROLES), changed[MINISTRY_INACTIVE_ROLES]
    )


def _leaders(campaign, values):
    """Who gains and loses Ministries by a change of the leader roles (#3801).

    ``values`` are the review's changed ``(before, after)`` pairs. None when the
    leader roles stay as they are. Any other setting in the same review, such as
    a draft's Ministries, counts as reviewed. Without saved leader roles the
    count takes the default itself.
    """
    if MINISTRY_LEADER_ROLES not in values:
        return None
    saved = campaign.active_configuration.values
    return leader_effect(
        saved, saved | {key: after for key, (_before, after) in values.items()}
    )


def _pairs(previous, changed):
    """Each changed stored value as ``(before, after)``, in the change's order."""
    return {key: (previous.get(key), value) for key, value in changed.items()}


def _live_review(service, actor, state, campaign, form, opened):
    """Review a live campaign's change of the settings still open (#1119).

    ``opened`` is ``(open_fields, live_at)`` from ``_openness``. The locked
    fields are disabled, so the bound form holds their saved values, and only
    the open ones are compared. A change that moves the end date is reviewed
    as the Dates and mail schedules change it is (``end_review``), with a
    change of either Ministry role list in the same campaign update, so one
    Apply applies all or none. Either role list without the date is one
    campaign update of ``ministry_leader_roles``, ``ministry_inactive_roles``
    or both, which the installer and the SQL structural lock admit while live.
    A refusal for the date itself (passed, before the start, mail it would
    strand) is the end date's field error. A change of the Ministry selections
    is reviewed on its own
    (``_ministries_review``; ``MINISTRIES_ALONE`` says why). None means the
    form holds the refusal.
    """
    from datetime import date

    from .campaign_end_date import BLOCKING, LiveEndDateForm, end_review

    configuration, fingerprint = state[0], state[-1]
    open_fields, live_at = opened
    if not form.is_valid():
        return None
    digest = form.cleaned_data["base_digest"]
    refuse_other_changes(digest, configuration)
    previous = _with_leader_roles(campaign.active_configuration.values)
    values = _with_leader_roles(form.values())
    changed = {
        key: values[key]
        for key in LIVE_FIELDS
        if FIELD_NAMES.get(key, key) in open_fields
        and key in values
        and values[key] != previous.get(key)
    }
    if not changed:
        raise UserFacingError(UNCHANGED, fix=_("Nothing was changed."))
    if "ministry_duids" in changed:
        if len(changed) > 1:
            raise UserFacingError(MINISTRIES_ALONE, fix=MINISTRIES_ALONE_FIX)
        return _ministries_review(service, actor, state, campaign, form, changed)
    if "end_date" in changed:
        saved = date.fromisoformat(previous["end_date"])
        end_form = LiveEndDateForm(
            {"end_date": changed["end_date"], "base_digest": digest},
            initial={"end_date": saved, "base_digest": digest},
        )
        region = end_review(
            service,
            actor,
            state,
            campaign,
            end_form,
            live_at,
            extra={key: value for key, value in changed.items() if key != "end_date"},
        )
        if "review" in region:
            return region["review"] | {
                "kind": "end_date",
                "values": _pairs(previous, changed),
                "notes": [*region["review"]["notes"], *_role_notes(previous, changed)],
            }
        refusal = region.get("refusal")
        if refusal is not None and refusal.message == BLOCKING:
            # Not about the date: mail is being sent now. Shown in the dialog.
            raise UserFacingError(BLOCKING)
        # The date itself is refused; its words go at the field. Stranded
        # mail names where to resolve it, which the live check links.
        texts = (
            [refusal.message, refusal.fix]
            if refusal is not None
            else [item for errors in end_form.errors.values() for item in errors]
        )
        form.add_error(
            "end_date",
            ValidationError(
                " ".join(str(text) for text in texts if text), code="end_date_refused"
            ),
        )
        return None
    patch = [
        {
            "operation": "update",
            "section": "campaigns",
            "id": str(campaign.pk),
            "values": changed,
        }
    ]
    base = service.store.active()
    if base is None or base.digest != configuration.active_configuration.digest:
        raise stale_page()
    build_candidate(base, patch, candidate_id=uuid4())
    return {
        "kind": "settings",
        "values": _pairs(previous, changed),
        "changes": describe_changes(previous, changed),
        "notes": _role_notes(previous, changed),
        "compact": _compact(changed),
        "preview": _signed(actor, configuration, patch, fingerprint),
    }


def _ministries_review(service, actor, state, campaign, form, changed):
    """Review a live campaign's Ministry change and its impact (#342, #1119).

    The change is one campaign update of ``ministry_duids`` alone. Its
    choices offer only the current selections and the Ministries
    ParishSoft still lists (``campaign_ministry_changes.addable``), so the
    form has already refused any other addition; the installer and SQL check
    it again. The review lists the Ministries to add and to remove, with what
    each touches, and the Families with a form open now; the signed preview
    carries the audit companion that confirming records.
    """
    from . import campaign_ministry_changes
    from .ministry_views import current_catalog

    configuration, source, fingerprint = state[0], state[2], state[-1]
    before = sorted(campaign.active_configuration.values["ministry_duids"])
    after = changed["ministry_duids"]
    patch = [
        {
            "operation": "update",
            "section": "campaigns",
            "id": str(campaign.pk),
            "values": {"ministry_duids": after},
        }
    ]
    base = service.store.active()
    if base is None or base.digest != configuration.active_configuration.digest:
        raise stale_page()
    build_candidate(base, patch, candidate_id=uuid4())
    ministries, extra = campaign_ministry_changes.review(
        campaign,
        dict(form.fields["ministry_duids"].choices),
        before,
        after,
        current_catalog(configuration.active_configuration.canonical_document, source),
    )
    return {
        "kind": "ministries",
        "values": {"ministry_duids": (before, after)},
        "changes": [],
        "ministries": ministries,
        "notes": [],
        "preview": sign_preview(
            actor=actor,
            configuration=configuration,
            patch=patch,
            salt=campaign_ministry_changes.SALT,
            snapshot=fingerprint,
            extra=extra,
        ),
    }


def _confirm(request, service, actor, campaign_id):
    """Apply a reviewed change: record it and answer with its Change status.

    The preview's salt says which change it is and how it is confirmed: a
    live end date (#912) is signed as the Dates and mail schedules change it
    is, so it is confirmed as that page's own are, refusing an archived
    campaign (#1258) so that no Mail schedules review signed before
    archiving is confirmed here instead; a live Ministry change (#342)
    records its audit companion with the request; anything else is an
    ordinary Campaign settings change. The review dialog follows the
    answer's status, then redraws this page in place. A refusal (an
    out-of-date preview, settings changed elsewhere) is raised and shown
    inside the dialog.
    """
    route = confirm_route(request.POST.get("preview", ""), campaign_id)
    # No settings form, nor its review, reads the users (#4002).
    return confirm(request, service, actor, over_users=stale_typed, **route)


def confirm_route(token, campaign_id):
    """How Apply confirms ``token``: ``confirm_intent``'s salt, scope, companion.

    Campaign settings' Apply routes through this (#463), as ``pk-admin
    campaign confirm`` did until #2780 retired it. Only the salt is tried
    here; ``confirm_intent`` checks the token in full. Returns ``salt``,
    ``current_scope`` and ``attach`` (the Ministry change's audit
    companion, else None).
    """
    from . import campaign_ministry_changes
    from .campaign_end_date import signed_for
    from .schedule_changes import confirm_scope, preview_salt

    if signed_for(token, campaign_id):
        return {
            "salt": preview_salt(campaign_id),
            "current_scope": lambda service: confirm_scope(
                service, campaign_id, page=True
            ),
            "attach": None,
        }
    if _signed_with(token, campaign_ministry_changes.SALT):
        return {
            "salt": campaign_ministry_changes.SALT,
            "current_scope": _scope,
            "attach": campaign_ministry_changes.audit,
        }
    return {"salt": SALT, "current_scope": _scope, "attach": None}


def _signed_with(token, salt):
    """Whether ``token`` is signed with ``salt``; ``confirm`` checks it in full."""
    try:
        signing.loads(token, salt=salt)
    except signing.BadSignature:
        return False
    return True


@require_http_methods(["GET", "HEAD", "POST"])
def campaign_settings(request, campaign_id):
    """Campaign settings: one editor, one Review changes (#1119).

    Every setting is drawn once, in the same place in every campaign state:
    open where it can change now, otherwise disabled with the reason in its
    tip. Review posts the form without a page load and answers the shared
    review dialog's fragment (UX conventions, Review dialog, #750); Apply
    posts its signed preview here and is answered with the change's status.
    Inside the campaign wizard the form's Save and continue posts ``save``
    instead (#1404 PR 4): the same Review, recorded at once by
    ``campaign_wizard.save_step`` once the work transaction has ended, and
    answered with the change's status. A draft's dates-only change that
    leads to Dates and mail schedules' combined review leads there either
    way. No configuration is written directly.
    """
    try:
        service = runtime()
        # The page's own re-read once a hold on its settings ends (#1619) is
        # passive: the reader did not act, so it never extends the sign-in.
        actor = principal(
            request,
            service,
            passive=request.method in {"GET", "HEAD"} and passive_read(request),
        )
        # The page takes no query: its address is all there is (no legacy
        # addresses, navigation rule 10).
        filters(request.GET, allowed=set())
        action = None
        if request.method == "POST":
            action = form_action(
                request.POST,
                preview_fields=set(CampaignSettingsForm.base_fields),
                multiple_fields=MULTIPLE_FIELDS,
                direct=True,
            )
            if action == "confirm":
                response = _confirm(request, service, actor, campaign_id)
                response["Cache-Control"] = "no-store"
                return response
        key = direct_key(request.POST) if action == "save" else None
        saved = None
        if key is not None and (
            repeat := campaign_wizard.repeated_save(request, actor, key)
        ):
            repeat["Cache-Control"] = "no-store"
            return repeat
        with (
            read_transaction()
            if request.method in {"GET", "HEAD"}
            else work_transaction()
        ):
            state = _state(service)
            configuration, campaigns, source, held = state[:4]
            campaign, editable = _target(configuration, campaigns, held, campaign_id)
            open_fields, live_at, reasons = _openness(state, campaign, editable)
            form = _settings_form(
                configuration,
                campaign,
                request.POST if action in {"preview", "save"} else None,
                source=source,
                open_fields=open_fields,
                reason=(reason := _lock_reason(campaign, held)),
                reasons=reasons,
                live_end=live_at is not None,
            )

            def page(status=200):
                """This page, with the form as it is now."""
                return _page(
                    request,
                    configuration,
                    campaign,
                    form,
                    editable=editable,
                    open_fields=open_fields,
                    live_at=live_at,
                    waiting=_waiting(editable, reason, reasons),
                    status=status,
                )

            if action is None:
                response = page()
            else:
                review = review_settings(
                    service,
                    actor,
                    state,
                    campaign,
                    editable,
                    (open_fields, live_at, reasons),
                    form,
                    reason,
                    key,
                )
                if action == "save" and review and review.get("kind") == "settings":
                    saved = review["preview"]
                elif action == "save" and review and "reconcile" not in review:
                    # Only a draft's change saves directly; the wizard is
                    # never shown for any other (``save_step`` refuses it).
                    raise campaign_wizard.setup_ended()
                else:
                    response = _answer(request, campaign, review, page)
        if saved is not None:
            response = campaign_wizard.save_step(
                request,
                service,
                actor,
                token=saved,
                salt=SALT,
                current_scope=_scope,
                campaign_id=campaign_id,
                over_users=stale_typed,
            )
        # Recheck access after the observation ends, so a GET's read-only
        # snapshot cannot hide a revocation committed while it rendered.
        if not allows(
            authenticated_admin(request, store=service.store, read_only=True),
            Capability.CONFIGURE,
        ):
            raise PermissionError("Configuration access was revoked.")
        response["Cache-Control"] = "no-store"
        return response
    except (
        ConfigError,
        DatabaseError,
        LimiterUnavailable,
        PermissionError,
        ValueError,
        LookupError,
        StaleRecordError,
        signing.BadSignature,
    ) as error:
        return error_response(error)


@require_http_methods(["POST"])
def campaign_end_date_check(request, campaign_id):
    """A live campaign's end-date live check (#944): what blocks its Review.

    Campaign settings posts its form here each time a live campaign's end
    date changes (ui-v1.js, ``form[data-live-check]``). Only the end date
    and the page's version are read; the date is checked exactly as a
    Review would check it (``campaign_end_date.end_check``), including mail
    the new date would strand, and the answer is the message the page shows
    at the field, or none. It saves nothing, records no request or audit
    entry and is never cached; it needs the page's own Configure capability,
    and only the page's own fields may be posted. The page's Review is still
    checked in full on its own post.
    """
    from datetime import date

    from .campaign_end_date import END_LOCKED, LiveEndDateForm, end_check
    from .schedule_reads import live_end_at

    try:
        service = runtime()
        actor = principal(request, service)
        allowed = {"action", "csrfmiddlewaretoken", *CampaignSettingsForm.base_fields}
        if (
            request.GET
            or not set(request.POST) <= allowed
            or any(
                len(values) != 1 and name not in MULTIPLE_FIELDS
                for name, values in request.POST.lists()
            )
        ):
            raise unexpected_fields(
                request.GET, request.POST, allowed=allowed, multiple=MULTIPLE_FIELDS
            )
        with read_transaction():
            state = _state(service)
            configuration, campaigns, _source, held = state[:4]
            campaign, editable = _target(configuration, campaigns, held, campaign_id)
            live_at = None if editable else live_end_at(state, campaign)
            if live_at is None:
                answer = {"message": END_LOCKED}
            else:
                end_form = LiveEndDateForm(
                    {
                        "end_date": request.POST.get("end_date", ""),
                        "base_digest": request.POST.get("base_digest", ""),
                    },
                    initial={
                        "end_date": date.fromisoformat(
                            campaign.active_configuration.values["end_date"]
                        ),
                    },
                )
                answer = end_check(service, actor, state, campaign, end_form, live_at)
        response = render(request, "stewardship/campaign-end-check.html", answer)
        # As the page does: a revocation while checking is not answered.
        if not allows(
            authenticated_admin(request, store=service.store, read_only=True),
            Capability.CONFIGURE,
        ):
            raise PermissionError("Configuration access was revoked.")
        response["Cache-Control"] = "no-store"
        return response
    except (
        ConfigError,
        DatabaseError,
        LimiterUnavailable,
        PermissionError,
        ValueError,
        LookupError,
        StaleRecordError,
    ) as error:
        return error_response(error)
