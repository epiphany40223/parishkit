"""Create the campaign: the deployment's first campaign, after system setup (#142).

System setup creates no campaign. While the deployment has never had one, an
Administrator creates it here, on step 1 of the campaign wizard (#1404 PR 3,
``campaign_wizard.creation``): every Campaign settings question (name,
modules, dates, Ministries, Ministry leader roles and funds) in the Campaign
settings form itself, so no later step asks one again, then a review, then one
versioned configuration request that adds the draft campaign with the
built-in default text for every applicable page and email. This is not a
multi-campaign control: ``single_campaign.first_campaign_admitted`` refuses
it as soon as any campaign row exists (admin-portal spec, "Create the
campaign").

The form's Create the campaign and continue button posts its Review without a page load
and is answered with a confirmation in the shared review dialog (UX
conventions, "Review dialog", #750, #1356): one sentence saying what Apply
does, the number of pages and emails it adds with the default text (the one
fact the page above does not show), and the signed preview, which the
dialog's Apply posts back here. It lists no values again: every one of them
is in the filled-in form behind the dialog. A Review refused for the form's
values is the page again with status 400, so the errors stay on the form
and the dialog stays shut; any other refusal (no longer admitted, a stale
page, an out-of-date preview) is a plain refusal shown in the dialog.

Apply is answered with this page naming the request (``?request=``), whose
region holds the change's live status; the dialog follows it there and,
once the change is applied, redraws the page's region from that address,
because the page's own address could only be refused by then (the campaign
exists, so the form has nothing left to create).

The campaign's Families and Family codes are not created here: a refresh reads
the current campaign when it is requested, so it can only follow the
request's activation. The change's live status then offers "Load the
campaign's ParishSoft data" (``created_campaign_refresh``),
in this page's region and on Change status alike. The load starts by itself
anyway (#1951): the new campaign changes the refresh scope, so the refresh
scheduler's next loop requests the current full refresh for it, and the
Load ParishSoft data step the dialog opens shows that load
(``campaign_wizard.LOAD_START_WAIT``); pressing the offer as well joins
that load while it still waits for a worker (``source.requests``
coalescing).
"""

from contextlib import contextmanager, nullcontext
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from django.core import signing
from django.core.exceptions import ValidationError
from django.db import DatabaseError
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_http_methods

from parishkit.config import ConfigError
from parishkit.stewardship.campaigns import campaign_families
from parishkit.stewardship.campaigns.active_roles import roster_roles
from parishkit.stewardship.campaigns.leader_roles import effective_roles, role_choices
from parishkit.stewardship.campaigns.single_campaign import (
    first_campaign_admitted,
    first_campaign_refused,
)
from parishkit.stewardship.campaigns.work_locks import (
    read_transaction,
    work_transaction,
)
from parishkit.stewardship.storage import StaleRecordError
from parishkit.stewardship.web.refusals import (
    expired_preview,
    stale_page,
    with_default_code,
)

from . import admin_navigation, families_choice, field_tips, setup_help
from . import campaign_setup_create as from_file
from . import campaign_setup_upload as setup_files
from .admin_editing import (
    confirm,
    confirmed,
    error_response,
    form_action,
    load_intent,
    principal,
    receipt_status,
    record_intent,
    requested_status,
    sign_preview,
    summary_errors,
)
from .authentication import runtime
from .campaign_forms import CampaignSettingsForm, suggest_periods
from .campaign_setup_upload_views import (
    FILE_FIRST,
    PAGE_WAIT,
    UPLOAD_WAIT,
    busy,
    panel,
)
from .campaign_views import MULTIPLE_FIELDS, _catalog, _state
from .content_forms import default_content
from .limiting import LimiterUnavailable
from .policy import Capability, allows
from .request_models import ConfigurationChangeRequest
from .request_patch import MAX_OPERATIONS, build_candidate
from .sessions import authenticated_admin
from .timezone_field import browser_default

# A salt of its own, so a creation preview can never be confirmed on Campaign
# settings (whose confirmation refuses any added campaign) or the reverse.
SALT = "stewardship-campaign-create-preview-v1"
# A preview that starts from last year's file (#527) signs what the change is made
# from, not the change (``campaign_setup_create``), so it has another salt.
FILE_SALT = "stewardship-campaign-create-from-file-preview-v1"
# What the review of such a campaign posts beside its preview.
FROM_FILE = "from_file"
# How the person starts: "fresh" or "file" (campaign-setup-choice.html).
START = "start"
# The page region that Apply's answer, its status and the redraw after it
# share (campaign-create.html).
REGION = "campaign-create-region"


def created_campaign_refresh(receipt):
    """A refresh key when this applied change created the current campaign.

    Create the campaign (#142) adds the deployment's first campaign; its
    Families and Family codes come from a full ParishSoft refresh, which can
    only be requested once the campaign is current (a refresh reads the
    current campaign when it is requested). The status page then offers the
    one-click refresh, posted to Refresh from ParishSoft's own action, until
    a refresh has added the campaign's Families. The page itself already
    required the Administrator capability.
    """
    from .runtime_models import SystemConfiguration

    if receipt.state != "applied":
        return None
    patch = (
        ConfigurationChangeRequest.objects.filter(pk=receipt.request_id)
        .values_list("patch", flat=True)
        .first()
    ) or []
    # The stored patch is canonical JSON written by the request path, but
    # this read must never fail on an unexpected item shape.
    added = {
        item.get("id")
        for item in patch
        if type(item) is dict
        and item.get("section") == "campaigns"
        and item.get("operation") == "add"
    }
    current = SystemConfiguration.objects.values_list(
        "current_campaign_id", flat=True
    ).first()
    if current is None or str(current) not in added:
        return None
    # Once a refresh has given the campaign its Families, there is nothing
    # left to load from here; scheduled refreshes keep it current.
    from parishkit.stewardship.campaigns.credential_models import FamilyCampaign

    if FamilyCampaign.objects.filter(
        campaign_id=current, portal_eligible=True
    ).exists():
        return None
    return uuid4()


def _admitted(state):
    """Whether the first campaign may be created now, from the editing state.

    ``state`` is ``campaign_views._state``'s tuple, read under the caller's
    transaction; its fourth item is "held" (background campaign work or a
    Testing cleanup).
    """
    return not state[3] and first_campaign_admitted(state[0])


def _scope(service):
    """Confirmation rechecks admission and the same domain version under the lock."""
    state = _state(service)
    if not _admitted(state):
        raise first_campaign_refused()
    return state[0], state[-1]


def _page(request, state, form, *, status=200, receipt=None, begun=None, reading=False):
    """The creation page: its form, or the status of a confirmed creation.

    With ``receipt`` (Apply's answer, the dialog's polls of it, the redraw
    once it is applied, or a reload of that address) the page's region holds
    the change's live status instead of the form, which by then could only
    create a second campaign or be refused; once a campaign exists it points
    to Campaign settings, saying the campaign was created only if this change
    was applied. A Review refused for its values (400) draws its errors'
    summary, which the page script places above the heading.

    ``begun`` is the kept starting file (#527), if any; ``reading`` says that it is
    kept and somebody else's page or file is being read just now, so there is no form.
    """
    configuration = state[0]
    admin_navigation.place(request, flow="change", step="apply" if receipt else "edit")
    held = from_file.compared(form, state) if begun and begun.checked else None
    response = render(
        request,
        "stewardship/campaign-create.html",
        {
            "configuration": configuration,
            "form": form,
            "families": families_choice.section_context(form) if form else None,
            "created": receipt is not None
            and configuration.current_campaign_id is not None,
            # The status polls Change status; nothing follows up on this
            # page once it is applied.
            **receipt_status(receipt),
            "refresh_key": created_campaign_refresh(receipt) if receipt else None,
            "errors": summary_errors(form) if status == 400 else [],
            # Review and the dialog's Apply post here.
            "page_url": request.path,
            # Start fresh, or from last year's starting file (#527).
            "upload": panel(chosen=request.POST.get(START) == "file")
            if receipt is None and begun is None
            else None,
            "begun": begun,
            "reading": reading,
            "look": from_file.look_choices(form) if form else (),
            "gone": setup_files.groups(held.gone) if held else (),
            "also": from_file.also(held) if held else "",
        },
        status=status,
    )
    if status != 200:
        response.stewardship_safe_error = True
        # The refusal log's code for this page's own refusal (#1444).
        with_default_code(response)
    return response


def creation_form(configuration, source, data=None, *, begun=None):
    """The creation form over the current source's Ministries and funds.

    It is Campaign settings' own form (#1404 PR 3), so step 1 asks every
    campaign setting once, the Ministry leader roles included: they start
    on the default list, ticked, as Campaign settings offers a new draft,
    and leaving them so writes no roles of the campaign's own
    (``CampaignSettingsForm.values``), as leaving every role that counts as
    active ticked does (#3369). It is drawn at the applied
    configuration's version. The local seeder (``seed_web``) fills in the
    same form.

    ``begun`` is last year's starting file (#527), if the campaign starts from one:
    the form then opens with its values where they still fit, and asks which look
    the site gets.
    """
    document = configuration.active_configuration.canonical_document
    parish_zone = ZoneInfo(configuration.active_configuration.parish.timezone)
    today = timezone.now().astimezone(parish_zone).date()
    ministries, funds = _catalog(configuration, source, {})
    roles, in_data = effective_roles({}), roster_roles()
    setup = begun.checked.setup if begun is not None else None
    suggested = from_file.roles(setup) if setup else {}
    ticked = effective_roles(suggested) if setup else roles
    initial = {
        "timezone": configuration.active_configuration.parish.timezone,
        "census": True,
        "additional_information": True,
        "ministry_leader_roles": ticked,
        "base_digest": configuration.active_configuration.digest,
    }
    if setup:
        names = setup_files.parishsoft(document, source)
        initial |= from_file.initial(setup, names, today)
    form = CampaignSettingsForm(
        data,
        initial=initial,
        previous={},
        ministries=ministries,
        funds=funds,
        leader_choices=role_choices([*roles, *ticked], in_data),
        leader_roles=roles,
        roster_roles=in_data,
        suggested=suggested,
    )
    # Same plain-language field help as Campaign settings.
    setup_help.apply(form, setup_help.ADMIN_CAMPAIGN, replace=True)
    # Families in this campaign (#1393), chosen here once, over the latest
    # promoted ParishSoft data's Family groups.
    families_choice.add_fields(form, families_choice.source())
    # The periods it suggests, by the parish's own day (#3256).
    suggest_periods(form, today)
    if setup:
        from_file.add_fields(form, begun, document["sections"]["parish"][0]["values"])
        # Last year's zone is the better guess than this browser's.
        return any_zone(form, browser=not setup["campaign"]["timezone"])
    return any_zone(form)


# The fields Create the campaign posts: Campaign settings' and the Families
# section's; the section's group and status lists repeat.
CREATE_FIELDS = (
    frozenset(CampaignSettingsForm.base_fields)
    | set(families_choice.FIELDS)
    # How to start, and what a start from last year's file asks as well (#527).
    | {START}
    | set(from_file.FIELDS)
)
CREATE_MULTIPLE = MULTIPLE_FIELDS | {families_choice.GROUPS, families_choice.STATUSES}


def families_rule(form):
    """The bound form's Families rule and its counts, or None with the error.

    Returns ``(rule, matching, emailable)``. An incomplete choice, or one
    that no Family in the latest ParishSoft data matches, is the section's
    error on the form, as the page's gate says it before Review.
    """
    data = form.families_source
    rule, field, message = families_choice.posted_rule(
        form.cleaned_data, data.groups if data is not None else ()
    )
    if rule is None:
        form.add_error(field, ValidationError(message, code="families_incomplete"))
        return None
    matching, emailable = (
        families_choice.counts(data, rule) if data is not None else (0, 0)
    )
    if not matching:
        form.add_error(
            families_choice.PRESET
            if rule["rule"] in families_choice.PRESET_LABELS
            else families_choice.GROUPS,
            ValidationError(families_choice.NO_MATCH, code="families_none"),
        )
        return None
    return rule, matching, emailable


def any_zone(form, *, browser=True):
    """Start the form's zone on the browser's; any zone may be chosen (#1330).

    The menu starts on the browser's zone when it offers it, else on the
    form's initial (parish) zone, and its help says so. The browser
    component pages build their form with this too. Without ``browser`` the
    form's own zone, last year's (#527), stays.
    """
    tip = (
        (setup_help.CREATION_TIMEZONE, setup_help.CREATION_TIMEZONE_HINT)
        if browser
        else (setup_help.LAST_TIMEZONE, setup_help.LAST_TIMEZONE_HINT)
    )
    field_tips.add(form.fields["timezone"], *tip)
    if browser:
        browser_default(form)
    return form


def creation_review(service, actor, state, form, begun=None):
    """Validate the whole new campaign and sign its review; record nothing yet.

    Returns the confirmation's ``review`` (the signed ``preview`` and the
    number of default pages and emails it adds, ``content``), or None with
    the reason on the form's errors. The page shows either; the local seeder
    (``seed_web``) confirms the signed ``preview`` the way the dialog's Apply
    does. ``begun`` is the starting file that the form was filled in from (#527).
    """
    configuration = state[0]
    valid = form.is_valid()
    # A script holds the button then; this holds a page whose script didn't run. The
    # campaign would be the site's only one, and the file could never be used.
    if form.data.get(START, "fresh") != "fresh":
        form.add_error(None, ValidationError(FILE_FIRST, code="file_first"))
        return None
    if not valid:
        return None
    if form.cleaned_data["base_digest"] != configuration.active_configuration.digest:
        raise stale_page()
    # Any catalog zone is accepted (TimezoneField, campaign_values), not only
    # the parish zone: the campaign's dates and schedules are resolved in its
    # own zone (Administrator, 2026-10-15, #1330).
    values = form.values()
    chosen = families_rule(form)
    if chosen is None:
        return None
    rule, matching, emailable = chosen
    values[campaign_families.KEY] = rule
    target, made = str(uuid4()), None
    base = service.store.active()
    if base is None or base.digest != configuration.active_configuration.digest:
        raise stale_page()
    if begun is not None:
        values |= from_file.workgroup(form)
        plan = {
            "setup": begun.named,
            "target": target,
            "values": values,
            "look": from_file.chosen_look(form),
        }
        made = _draft(begun, plan, configuration)
        if made.full:
            form.add_error(None, ValidationError(NO_ROOM, code="library_full"))
            return None
        return _review(
            service,
            actor,
            state,
            form,
            chosen,
            patch=made.with_images(target),
            made=made,
            plan=plan | {"digest": made.digest},
        )
    # The campaign starts with the default text for every page and email its
    # modules use, added in this same configuration change so it never exists
    # without content (#125). Each default passes the normal editor
    # validation, and build_candidate below validates the whole candidate.
    content, values["content_versions"] = default_content(target, values)
    patch = [
        {"operation": "add", "section": "campaigns", "id": target, "values": values},
        *({"operation": "add", "section": "content", **row} for row in content),
    ]
    return _review(service, actor, state, form, chosen, patch=patch)


# Said on the form, since only the person can make room.
NO_ROOM = _(
    "Hosted files has no room for the pictures and documents of last year's texts. "
    "Delete files there that nobody needs, then try again."
)


def _draft(begun, plan, configuration):
    """The change that ``plan``, a review's, makes of the starting file ``begun``."""
    document = configuration.active_configuration.canonical_document
    return from_file.draft(
        begun.checked,
        plan["values"],
        plan["look"],
        target=plan["target"],
        parish_id=document["sections"]["parish"][0]["id"],
    )


def _review(service, actor, state, form, chosen, *, patch, made=None, plan=None):
    """Hold the whole change against the site's rules, then sign its review.

    Without ``made``, a ``campaign_setup_create.Draft``, ``patch`` itself is signed;
    with it, the ``plan`` that makes it again.
    """
    configuration, fingerprint = state[0], state[-1]
    rule, matching, emailable = chosen
    if made is not None and len(patch) > MAX_OPERATIONS:
        words = _(
            "Last year's file has too many pages and emails to create at once. "
            "Start fresh instead."
        )
        form.add_error(None, ValidationError(words, code="candidate_refused"))
        return None
    try:
        build_candidate(service.store.active(), patch, candidate_id=uuid4())
    except ConfigError:
        words = (
            _("Check the campaign name and dates.")
            if made is None
            else _(
                "Last year's file doesn't fit these settings. Check the campaign name, "
                "dates and modules, or start fresh."
            )
        )
        form.add_error(None, ValidationError(words, code="candidate_refused"))
        return None
    return {
        # Worked out here, from the modules chosen: the page does not show it.
        "content": sum(row["section"] == "content" for row in patch)
        if made is None
        else made.usual,
        "made": made,
        "look": [part.label for part in form.look if part.name in plan["look"]]
        if made is not None
        else (),
        "left": setup_files.groups(made.left) if made is not None else (),
        # The Families choice in words and its counts, which the
        # confirmation repeats with the lock (#1393).
        "families": {
            "words": families_choice.describe(
                rule, form.families_source.groups if form.families_source else ()
            ),
            "matches": matching,
            "emailable": emailable,
        },
        # Once applied, the dialog opens the next Campaign setup step
        # (#1404): Campaign settings is completed by the creation, and a new
        # campaign has no Families yet, so it is Load ParishSoft data (PR 5).
        "next_url": reverse("admin:source_refresh"),
        "preview": sign_preview(
            actor=actor,
            configuration=configuration,
            patch=patch if made is None else [],
            salt=SALT if made is None else FILE_SALT,
            snapshot=fingerprint,
            extra=plan,
        ),
    }


def _confirm_from_file(request, service, actor):
    """Apply for a campaign that starts from last year's file (#527).

    The kept bytes are read again and the change is made again; another file, or
    another result, is an out-of-date page. One such creation runs at a time, so the
    second of two presses finds the first one's request and is answered with it.
    """
    link = request.path
    intent = load_intent(
        request.POST.get("preview", ""), actor, salt=FILE_SALT, link=link
    )
    plan = intent["extra"]

    def send(patch, prepare=None):
        """Record the change under this review's own key."""
        return record_intent(
            request,
            service,
            actor,
            intent | {"patch": patch},
            link=link,
            current_scope=_scope,
            first_campaign=True,
            prepare=prepare,
        )

    with setup_files.FileLock(setup_files.READ_LOCK, UPLOAD_WAIT):
        earlier = (
            ConfigurationChangeRequest.objects.filter(
                actor_id=actor.identity, request_key=UUID(intent["key"])
            )
            .values_list("patch", flat=True)
            .first()
        )
        if earlier is not None:
            return confirmed(request, send(earlier), REGION)
        begun = from_file.start()
        with read_transaction():
            configuration, fingerprint = _scope(service)
            base = service.store.active()
            if (
                base.digest != intent["base"]
                or configuration.active_configuration.digest != intent["base"]
                or str(fingerprint) != intent["snapshot"]
            ):
                raise expired_preview(link)
            if begun is None or begun.checked is None or begun.named != plan["setup"]:
                raise from_file.replaced()
            made = _draft(begun, plan, configuration)
        if made.digest != plan["digest"]:
            raise expired_preview(link)
        receipt = from_file.record(
            request,
            service,
            actor,
            made,
            target=plan["target"],
            base=base,
            named=plan["setup"],
            send=send,
        )
    return confirmed(request, receipt, REGION)


@contextmanager
def _started(service, action, data):
    """The kept starting file that this request's form is about, read, or None.

    A page takes the one that is kept now. A Review takes the one that its form names,
    so a form that started fresh stays fresh, and refuses if another is kept. One file
    is read at a time on the site (``FileBusy``), and none for a page that will be
    refused anyway.
    """
    named = from_file.named_in(data) if action == "preview" else None
    with read_transaction():
        kept = setup_files.waiting()
        needed = kept is not None and _admitted(_state(service))
    if named is not None and (kept is None or not from_file.still_kept(named)):
        raise from_file.replaced()
    if not needed or (action == "preview" and named is None):
        yield None
        return
    with setup_files.FileLock(
        setup_files.READ_LOCK, UPLOAD_WAIT if action else PAGE_WAIT
    ):
        with read_transaction():
            begun = from_file.start()
        if named is not None and (
            begun is None or begun.checked is None or begun.named != named
        ):
            raise from_file.replaced()
        yield begun


def _preview(request, service, actor, state, form, begun):
    """The review dialog's confirmation, or the page with the form's errors."""
    review = creation_review(service, actor, state, form, begun)
    if review is None:
        return _page(request, state, form, status=400, begun=begun)
    return render(
        request, "stewardship/campaign-create-review.html", {"review": review}
    )


@require_http_methods(["GET", "HEAD", "POST"])
def campaign_create(request):
    """Read the creation form, confirm the new campaign in the dialog, or apply it.

    The page, its Review and its Apply each require admission
    (``first_campaign_admitted``, and no campaign work or credential hold);
    Apply rechecks it under the work lock that records the request
    (``_scope``). A refused Review or Apply raises its refusal, which the
    dialog shows; a plain load of the page is refused whole. One read skips
    admission, because it shows a change already recorded rather than
    offering a new one: the page naming one of this Administrator's own
    changes (``?request=``, Apply's answer, by which time the campaign may
    exist).
    """
    try:
        service = runtime()
        # Reading a change's status is passive, as Change status is: it never
        # renews idle time.
        actor = principal(
            request,
            service,
            passive=request.method != "POST" and "request" in request.GET,
        )
        action = None
        if request.method == "POST":
            action = form_action(
                request.POST,
                preview_fields=CREATE_FIELDS,
                multiple_fields=CREATE_MULTIPLE,
                confirm_fields={FROM_FILE},
            )
            if action == "confirm":
                response = (
                    _confirm_from_file(request, service, actor)
                    if FROM_FILE in request.POST
                    else confirm(
                        request,
                        service,
                        actor,
                        salt=SALT,
                        current_scope=_scope,
                        first_campaign=True,
                        region=REGION,
                    )
                )
                response["Cache-Control"] = "no-store"
                return response
        try:
            with (
                nullcontext()
                if "request" in request.GET
                else _started(service, action, request.POST)
            ) as begun:
                response = _drawn(request, service, actor, action, begun)
        except setup_files.FileBusy:
            if action is not None:
                raise
            response = _drawn(request, service, actor, action, None, reading=True)
        # Recheck access after the observation ends, so a GET's read-only
        # snapshot cannot hide a revocation committed while it rendered.
        if not allows(
            authenticated_admin(request, store=service.store, read_only=True),
            Capability.CONFIGURE,
        ):
            raise PermissionError("Configuration access was revoked.")
        response["Cache-Control"] = "no-store"
        return response
    except setup_files.FileBusy:
        response = busy()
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


def _drawn(request, service, actor, action, begun, *, reading=False):
    """``campaign_create``'s page or Review, in one transaction of its own."""
    usable = begun if begun is not None and begun.checked is not None else None
    with (
        read_transaction() if request.method in {"GET", "HEAD"} else work_transaction()
    ):
        receipt = (
            requested_status(request, service, actor, request.GET)
            if request.method != "POST"
            else None
        )
        state = _state(service)
        if receipt is None and not _admitted(state):
            raise first_campaign_refused()
        if reading:
            return _page(request, state, None, reading=True)
        form = creation_form(
            state[0],
            state[2],
            request.POST if action == "preview" else None,
            begun=usable,
        )
        if action == "preview":
            return _preview(request, service, actor, state, form, usable)
        return _page(request, state, form, receipt=receipt, begun=begun)


@require_http_methods(["POST"])
def campaign_create_families(request):
    """Create the campaign's Families count preview (#1393): two numbers.

    The page posts its form here each time the Families choice changes
    (campaign-families-v1.js). Only the section's fields are read, the
    choice is counted in the latest promoted ParishSoft data, and the
    answer is the preview line's words: how many Families match and how
    many of them can be emailed, or, for an incomplete choice, no count and
    the reason it holds the page (``posted_line``). No name or
    Family data is returned. It is passive (it never renews idle time),
    saves nothing, records no request or audit entry and is never cached;
    it needs the page's Configure capability and admission, and only the
    page's own fields may be posted.
    """
    from django.http import JsonResponse

    from parishkit.stewardship.web.refusals import unexpected_fields

    try:
        service = runtime()
        principal(request, service, passive=True)
        allowed = {"action", "csrfmiddlewaretoken", *CREATE_FIELDS}
        if (
            request.GET
            or not set(request.POST) <= allowed
            or any(
                len(values) != 1 and name not in CREATE_MULTIPLE
                for name, values in request.POST.lists()
            )
        ):
            raise unexpected_fields(
                request.GET, request.POST, allowed=allowed, multiple=CREATE_MULTIPLE
            )
        with read_transaction():
            state = _state(service)
            if not _admitted(state):
                raise first_campaign_refused()
            data = families_choice.source()
            form = families_choice.SectionForm(request.POST, source=data)
            form.is_valid()
            answer = families_choice.posted_line(data, form.cleaned_data)
        if not allows(
            authenticated_admin(request, store=service.store, read_only=True),
            Capability.CONFIGURE,
        ):
            raise PermissionError("Configuration access was revoked.")
        response = JsonResponse(answer)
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
