"""Change the Family form's pages, from Pages and emails (#1063).

The Family pages list posts three changes to ``content_page_order``: its order, the
three "cannot" boxes and the parish's own questions under it (Save), and a page of
the parish's own renamed or deleted. Delete also takes Closing out of the form for
good, by removing its text. Add a page has a page of its own, ``content_page_add``:
the content editor with a title, where nothing is stored before Apply. A Review
(``preview``) is answered with the shared review dialog's fragment, the pages now and
after; its Apply (``confirm``) with the
change's status, which the dialog follows. A title or a text that can't be used is
answered with its form again (status 400), so what was typed stays where it was typed.

The pages become the campaign's ``family_pages`` value, or no value for the usual
order where no page was ever added. An own page and its text are one change: the
configuration is refused with either alone. The server alone gives a new page its
ID (``family_pages.with_page``). The pages can change until the campaign has
ended, also while it is live (``page_order.pages_changeable``).

The boxes become its ``family_boxes`` value (``page_boxes``) and the questions its
``family_questions`` value (``page_questions``); both are locked at go-live. When
"cannot attend Mass" or a question goes to another page, or a question is deleted,
its place goes out of the text of the page that it leaves, in the same change.
"""

from functools import partial
from uuid import uuid4

from django.core import signing
from django.db import DatabaseError
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_http_methods

from parishkit.config import ConfigError
from parishkit.stewardship.campaigns.family_pages import (
    BOXES,
    KEY,
    OWN_LIMIT,
    QUESTIONS,
    attend_page,
    boxes_off,
    own_pages,
    page_order,
    parts,
    usual_order,
    with_boxes,
    with_page,
    with_shown_order,
    with_title,
    without_page,
)
from parishkit.stewardship.campaigns.work_locks import (
    read_transaction,
    work_transaction,
)
from parishkit.stewardship.jobs.campaign_mail_values import document_parish
from parishkit.stewardship.storage import StaleRecordError
from parishkit.stewardship.web.content import (
    cut_at_parts,
    prepare_content,
    without_part,
)
from parishkit.stewardship.web.contracts import filters
from parishkit.stewardship.web.refusals import (
    UserFacingError,
    UserFacingStale,
    expired_preview,
    stale_page,
    stale_typed,
    unexpected_fields,
    with_default_code,
)

from . import admin_navigation, setup_help
from .admin_editing import (
    confirm_intent,
    error_response,
    form_action,
    principal,
    same_but_users,
    sign_preview,
    summary_errors,
)
from .authentication import runtime
from .campaign_views import _scope, _state
from .content_forms import revision_patch, sample_render
from .content_tabs import catalog_url, outcome_id
from .content_views import (
    _content_campaign,
    _records,
    catalog_entries,
    writing_area,
)
from .limiting import LimiterUnavailable
from .page_boxes import attend_pages, box_changes, posted_boxes
from .page_order import (
    NAMES,
    NewPageForm,
    RenameForm,
    order_review,
    pages_changeable,
    shown_order,
    taken_titles,
)
from .page_questions import (
    QuestionsRefused,
    held,
    posted_questions,
    question_changes,
    question_fields,
    question_list,
    refused_summary,
)
from .policy import Capability, allows
from .request_patch import build_candidate
from .sessions import authenticated_admin

SALT = "stewardship-page-order-preview-v1"
UNCHANGED = _(
    "The pages are already in this order, and the boxes and questions are as saved."
)


# What each change of the list posts, besides the page's version and the action. A
# change that names none is the Save of the order, the boxes and the questions, whose
# own fields ``question_fields`` names; ``save`` is the name of the later buttons, and
# says nothing.
FIELDS = {
    "order": {"page", "box", "box_offered", "attend_page", "save"},
    "rename": {"page", "title"},
    "delete": {"page"},
}


class Refused(Exception):
    """A title or a text that can't be used; ``form`` says why."""

    def __init__(self, form):
        """Keep the form, which the answer draws."""
        super().__init__("The page is refused.")
        self.form = form


ENDED = _("The Family pages can no longer change.")


def ended():
    """The refusal of a list drawn before the campaign ended."""
    return UserFacingStale(
        ENDED, fix=_("The campaign has ended. Reload the page."), reason="stale_page"
    )


def ended_new(*, typed):
    """The same of Add a page: a reload would lose what was ``typed``, and with
    nothing typed it would only be refused again."""
    if typed:
        fix = _(
            "The campaign has ended, so no page can be added. Your title and text "
            "stay here. Pages and emails, in another tab, shows the pages there are."
        )
        return UserFacingStale(ENDED, fix=fix, reason="stale_page")
    return UserFacingStale(
        ENDED,
        fix=_("The campaign has ended, so no page can be added."),
        link=catalog_url(tab="form"),
        link_label=_("Pages and emails"),
        reason="stale_page",
    )


def stale_new():
    """The refusal of a new page written against an older version. A reload would lose
    it, and the version may have moved because the page was added after all."""
    return UserFacingStale(
        _("Something was changed while you wrote this page."),
        fix=_(
            "Your title and text stay here. In another tab, look on Pages and emails "
            "whether the page is there. If not, open Add a page there and copy them."
        ),
        reason="stale_page",
    )


def posted_order(names, shown):
    """The pages in the order the list posted: each of ``shown`` exactly once."""
    if sorted(names) != sorted(shown):
        raise UserFacingError(
            _("The list of pages isn't complete."),
            fix=_("Nothing was changed. Reload the page and try again."),
        )
    return tuple(names)


def _unchanged(message):
    """The refusal of a Review that changes nothing. The list's own gates keep it
    out of reach, so only a request that bypasses the page script meets it."""
    return UserFacingError(message, fix=_("Nothing was changed."))


def _page_named(posted, values):
    """The own page a Rename or Delete names, and its title."""
    name = posted.get("page", "")
    title = own_pages(values).get(name)
    if title is None:
        raise _gone()
    return name, title


def _gone():
    """The refusal of a page that the list no longer has."""
    return UserFacingError(
        _("This page is no longer there."),
        fix=_("Nothing was changed. Reload the page."),
    )


def _page_text(records, slot):
    """The saved text of one page, or None."""
    return next(
        (
            row
            for row in records
            if (row["values"]["kind"], row["values"]["slot"]) == ("page", slot)
        ),
        None,
    )


def _new_page(posted, values, shown, digest):
    """The form of a new page: ``posted``, or empty (None) at version ``digest``.

    The server alone gives its name, from the applied value; a request can't."""
    try:
        slot, _value = with_page(values, "")
    except ValueError:
        raise UserFacingError(
            _("No more pages can be added: %(limit)s is the most.")
            % {"limit": OWN_LIMIT},
            fix=_("Nothing was changed. Delete a page of your own first."),
        ) from None
    form = NewPageForm(
        posted,
        slot=slot,
        taken=taken_titles(values, shown),
        initial={"base_digest": digest},
    )
    setup_help.apply(form, setup_help.CONTENT)
    return form


def _without_closing(document, campaign, shown, records):
    """Delete on Closing's row: its text goes. No list or editor has the page then
    (``content_views.catalog_entries``), and only a new campaign starts with one."""
    if "closing" not in shown:
        raise _gone()
    record = _page_text(records, "closing")
    said = {"title": NAMES["closing"], "text": record["values"], "closing": True}
    patch, _schedules = revision_patch(document, campaign, record, None)
    return {}, patch, said


def _parts_left(document, campaign, records, after):
    """The patch that takes each form part that leaves its page out of that page's text,
    with the names of the parts it takes out. ``after`` are the campaign's new values.

    A page whose module or setting is off keeps its text, but the campaign may not refer
    to it meanwhile (``CampaignForm.values``), so then the text changes alone. Campaign
    settings refers to it again when the page comes back (``left_out_texts``)."""
    before = campaign.active_configuration.values
    stay, versions = parts(after), dict(before["content_versions"])
    patch, left = [], set()
    for page, names in parts(before).items():
        if (record := _page_text(records, page)) is None:
            continue
        html = record["values"]["html"]
        gone = set(cut_at_parts(html)[1::2]) & (names - stay.get(page, frozenset()))
        if not gone:
            continue
        for name in gone:
            html = without_part(html, name)
        text = prepare_content(html)
        values = record["values"] | {"html": text.html, "text": text.text}
        for item in revision_patch(document, campaign, record, values)[0]:
            if item["section"] != "campaigns":
                patch.append(item)
            elif page in versions:
                versions[page] = item["values"]["content_versions"][page]
        left |= gone
    if versions != before["content_versions"]:
        update = {"operation": "update", "section": "campaigns", "id": str(campaign.pk)}
        patch.append(update | {"values": {"content_versions": versions}})
    return patch, left


def _saved(posted, document, campaign, records, shown, pages):
    """Save: the order of the ``shown`` pages, the "cannot" boxes and the parish's own
    questions, any of them or all."""
    values = campaign.active_configuration.values
    order = posted_order(posted.getlist("page"), shown)
    slots = attend_pages(values, pages, shown)
    locked = campaign.structural_locked
    boxes = posted_boxes(posted, values, slots, locked=locked)
    asked = posted_questions(posted, values, slots, locked=locked)
    fields, said = {}, {"moved_too": [], "reordered": order != shown}
    if order != shown:
        fields[KEY] = with_shown_order(values, order)
        said["moved_too"] = _moved_too(values, fields[KEY], shown)
    if boxes != values.get(BOXES):
        fields[BOXES] = boxes
    if asked != values.get(QUESTIONS):
        fields[QUESTIONS] = asked
    if not fields:
        raise _unchanged(UNCHANGED)
    after, names = values | fields, NAMES | own_pages(values)
    patch, left = _parts_left(document, campaign, records, after)
    if BOXES in fields:
        said["boxes"] = box_changes(
            values,
            after,
            names,
            left_text="mass" in left,
            left_shown=attend_page(values) in slots,
        )
    if QUESTIONS in fields:
        said["questions"] = question_changes(values, after, names, left=left)
    return fields, patch, said


def _refuse_held(campaign, page):
    """Refuse to delete Closing or an own page while "cannot attend Mass" or a question
    is on it. The list offers no Delete there, so only one drawn before that came meets
    this."""
    values = campaign.active_configuration.values
    can_go = page == "closing" or page in own_pages(values)
    why = held(values, page, locked=campaign.structural_locked) if can_go else None
    if why:
        raise UserFacingError(_("This page can't be deleted."), fix=why)


def _box_home(campaign, page):
    """The ``family_boxes`` change that goes with deleting ``page``: a box that is off
    goes back to Welcome, unless go-live locked it. Then its value stays, and is read
    by nobody."""
    values = campaign.active_configuration.values
    if attend_page(values) != page or campaign.structural_locked:
        return {}
    return {BOXES: with_boxes(boxes_off(values), "welcome")}


def _moved_too(values, value, shown):
    """The names of the pages that a setting keeps out of the form and that go back
    to their usual place with a new order. Otherwise each keeps its place."""
    before = page_order(values) or usual_order(values)
    after = page_order({KEY: value}) or usual_order(values)
    return [
        name
        for key, name in NAMES.items()
        if key in before
        and key not in (*shown, "closing")
        and before.index(key) != after.index(key)
    ]


def _changed(change, posted, document, campaign, records, shown, pages):
    """One change: the campaign's new values, the patch of the text that goes
    or comes with it, and what its review says. ``shown`` are the movable pages in
    the form, in order: Save orders these alone. ``pages`` are the texts' rows."""
    values = campaign.active_configuration.values
    if change == "order":
        return _saved(posted, document, campaign, records, shown, pages)
    if change == "delete":
        _refuse_held(campaign, posted.get("page"))
    if change == "delete" and posted.get("page") == "closing":
        fields, patch, said = _without_closing(document, campaign, shown, records)
        return fields | _box_home(campaign, "closing"), patch, said
    if change == "add":
        form = _new_page(posted, values, shown, posted["base_digest"])
        if not form.is_valid():
            raise Refused(form)
        title = form.cleaned_data["title"]
        text = form.values(campaign_id=campaign.pk, slot=form.slot)
        record = {"section": "content", "id": str(uuid4()), "values": text}
        return (
            {KEY: with_page(values, title)[1]},
            [{"operation": "add", **record}],
            # Pages and emails opens again at the new page's row.
            {"title": title, "text": text, "row": f"content-page-{form.slot}"},
        )
    page, title = _page_named(posted, values)
    if change == "rename":
        form = RenameForm(posted, taken=taken_titles(values, shown, page))
        form.page = page
        if not form.is_valid():
            raise Refused(form)
        new = form.cleaned_data["title"]
        if new == title:
            raise _unchanged(_("The page already has this title."))
        return {KEY: with_title(values, page, new)}, [], {"title": title, "new": new}
    record = _page_text(records, page)
    return (
        {KEY: without_page(values, page)} | _box_home(campaign, page),
        [{"operation": "remove", "section": "content", "id": record["id"]}],
        {"title": title, "text": record["values"]},
    )


def _one_update(campaign, patch, fields):
    """``patch`` with the campaign's new ``fields`` in its one update of the campaign,
    which a text's own patch may have too."""
    rest = []
    for item in patch:
        if item["section"] == "campaigns":
            fields = item["values"] | fields
        else:
            rest.append(item)
    if fields:
        update = {"operation": "update", "section": "campaigns", "id": str(campaign.pk)}
        rest.append(update | {"values": fields})
    return rest


def _review(posted, change, service, actor, state, campaign_id, salt):
    """Check a Review and sign it; what its fragment draws."""
    configuration, fingerprint = state[0], state[-1]
    campaign = _content_campaign(state, campaign_id)
    if not pages_changeable(campaign):
        raise ended_new(typed=True) if change == "add" else ended()
    base = service.store.active()
    digest = configuration.active_configuration.digest
    if (
        base is None
        or base.digest != digest
        or not same_but_users(posted.get("base_digest"), configuration)
    ):
        # Nothing is typed to delete a page; a reload loses the rest (#4372).
        stale = {"add": stale_new, "delete": stale_page}.get(change, stale_typed)
        raise stale()
    values = campaign.active_configuration.values
    pages, _emails = catalog_entries(configuration, campaign)
    shown = shown_order(values, pages)
    records = _records(configuration, campaign.pk)
    document = base.document()
    fields, patch, said = _changed(
        change, posted, document, campaign, records, shown, pages
    )
    patch = _one_update(campaign, patch, fields)
    build_candidate(base, patch, candidate_id=uuid4())
    after = values | fields
    left = [
        page
        for page in pages
        if not (said.get("closing") and page["slot"] == "closing")
    ]
    sample = "text" in said and sample_render(
        said["text"],
        parish=document_parish(document),
        campaign=values,
        mark=True,
    )
    return (
        order_review(
            shown,
            shown_order(after, left),
            own_pages(values),
            own_pages(after),
        )
        | said
        | {
            "change": change,
            "sample": sample,
            "live": campaign.state == "active",
            "preview": sign_preview(
                actor=actor,
                configuration=configuration,
                patch=patch,
                salt=salt,
                snapshot=fingerprint,
            ),
        }
    )


def _refused(response):
    """Mark the answer to a title or a text that can't be used (status 400)."""
    response.stewardship_safe_error = True
    return with_default_code(response)


def _refused_title(request, form):
    """Rename's form again, which the page script reads for its errors only."""
    context = {
        "errors": summary_errors(form),
        "key": form.page,
        "title": form["title"].value() or "",
        "title_error": True,
    }
    return _refused(
        render(request, "stewardship/own-page-refused.html", context, status=400)
    )


def _refused_questions(request, state, campaign_id, rows):
    """The questions again with what is wrong, which the page script reads into the
    rows that are open. ``state`` is the one the Save was checked against."""
    configuration, campaign = state[0], _content_campaign(state, campaign_id)
    values = campaign.active_configuration.values
    pages, _emails = catalog_entries(configuration, campaign)
    slots = attend_pages(values, pages, shown_order(values, pages))
    names = NAMES | own_pages(values)
    context = {
        "errors": refused_summary(rows),
        "questions": question_list(values, slots, names, locked=False, rows=rows),
    }
    return _refused(
        render(request, "stewardship/page-questions-refused.html", context, status=400)
    )


def _add_page(request, form, campaign, *, status=200):
    """Add a page, drawn for its GET, and again to refuse its Review: the page
    script then reads the errors into the page that is open."""
    return render(
        request,
        "stewardship/own-page-add.html",
        {
            "form": form,
            "campaign": campaign,
            "visual": writing_area(form),
            "post_url": request.path,
            "catalog_url": catalog_url(tab="form"),
            "outcome_id": outcome_id("form"),
            "errors": summary_errors(form) if status == 400 else [],
        },
        status=status,
    )


def _new(state, campaign_id):
    """What Add a page draws: its empty form and the campaign."""
    configuration = state[0]
    campaign = _content_campaign(state, campaign_id)
    if not pages_changeable(campaign):
        raise ended_new(typed=False)
    values = campaign.active_configuration.values
    pages, _emails = catalog_entries(configuration, campaign)
    digest = configuration.active_configuration.digest
    form = _new_page(None, values, shown_order(values, pages), digest)
    return form, campaign


def _confirmed(request, service, actor, salt, *, link=None):
    """Apply: the signed change recorded, and its status page. ``link`` is where an
    expired review is asked for again; Add a page has none, since its text stays."""
    # Change status leads back to the list, which these addresses are not.
    listing = catalog_url(tab="form")
    receipt = confirm_intent(
        request,
        service,
        actor,
        token=request.POST["preview"],
        salt=salt,
        link=link,
        current_scope=_scope,
        over_users=partial(expired_preview, link),
    )
    admin_navigation.remember_origin(request, receipt.request_id, path=listing)
    return HttpResponseRedirect(
        reverse("admin:configuration_request", args=[receipt.request_id])
    )


def _reviewed(request, service, actor, campaign_id, change, salt):
    """Preview: the review's fragment, or the form again with what is wrong."""
    try:
        with work_transaction():
            state = _state(service)
            review = _review(
                request.POST, change, service, actor, state, campaign_id, salt
            )
        return render(request, "stewardship/page-order-review.html", {"review": review})
    except QuestionsRefused as refused:
        return _refused_questions(request, state, campaign_id, refused.rows)
    except Refused as refused:
        if change == "rename":
            return _refused_title(request, refused.form)
        campaign = _content_campaign(state, campaign_id)
        return _refused(_add_page(request, refused.form, campaign, status=400))


def _answer(request, campaign_id, answer):
    """``answer(service, actor)``'s response, within the checks of every request."""
    try:
        service = runtime()
        actor = principal(request, service)
        filters(request.GET, allowed=set())
        if request.FILES:
            raise unexpected_fields(request.FILES, allowed=())
        response = answer(service, actor)
        if not allows(
            authenticated_admin(request, store=service.store, read_only=True),
            Capability.CONFIGURE,
        ):
            raise PermissionError("Content access was revoked.")
        response["Cache-Control"] = "no-store"
        return response
    except (
        ConfigError,
        DatabaseError,
        LimiterUnavailable,
        LookupError,
        PermissionError,
        StaleRecordError,
        ValueError,
        signing.BadSignature,
    ) as error:
        return error_response(error)


@require_http_methods(["POST"])
def content_page_order(request, campaign_id):
    """Review or apply a change of the Family pages list (see the module)."""

    def answer(service, actor):
        """The list's own three changes."""
        change = request.POST.get("change", "order")
        if change not in FIELDS:
            # No sources: an unknown change value, not an unexpected field.
            raise unexpected_fields()
        fields, many = {"base_digest", "change"} | FIELDS[change], set()
        if change == "order":
            asked, many = question_fields(request.POST)
            fields |= asked
            many |= {"page", "box", "box_offered"}
        action = form_action(request.POST, preview_fields=fields, multiple_fields=many)
        salt = f"{SALT}:{campaign_id}"
        if action == "confirm":
            listing = catalog_url(tab="form")
            return _confirmed(request, service, actor, salt, link=listing)
        return _reviewed(request, service, actor, campaign_id, change, salt)

    return _answer(request, campaign_id, answer)


@require_http_methods(["GET", "HEAD", "POST"])
def content_page_add(request, campaign_id):
    """Add a page: its editor, and the review and Apply of what it holds."""

    def answer(service, actor):
        """The page, or its one change."""
        if request.method != "POST":
            with read_transaction():
                form, campaign = _new(_state(service), campaign_id)
                return _add_page(request, form, campaign)
        action = form_action(
            request.POST, preview_fields={"base_digest", "title", "html"}
        )
        salt = f"{SALT}:add:{campaign_id}"
        if action == "confirm":
            return _confirmed(request, service, actor, salt)
        return _reviewed(request, service, actor, campaign_id, "add", salt)

    return _answer(request, campaign_id, answer)
