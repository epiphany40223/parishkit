"""The pages of last year's starting file on a new site (#527).

Step 1 of Create the campaign starts with a choice: start fresh, or start from the
file that last year's site gave. ``panel`` is that choice for Create the campaign's
own page. ``upload`` takes the file, ``found`` shows what is in the one that is kept,
``last_logo`` is its logo, and ``start_fresh`` forgets it. Create the campaign itself
starts from a kept file (``campaign_create_views``, ``campaign_setup_create``).

- ``upload`` (POST, ``uploads/``) is the third route whose body may be over the
  ingress default (``runtime_ingress``). It refuses everything it can before
  anything reads the body: the CSRF token comes from the X-CSRFToken header only
  (``csrf_header_only``), then the role, whether a first campaign may be created now,
  the ``Content-Length``, and the lock that has one file sent at a time.
  A file that is refused, or that didn't arrive whole, is the file field's error on
  the page drawn again (400), and the one that was kept before it stays. After a kept
  one the page script goes to its page (``data-in-place-leaves``), so the file is read
  once more and not twice.
- ``found`` (GET) reads the kept bytes again, one page at a time. A kept file is never
  answered as an error because the site is busy: the page then says to open it again.

Both need what Create the campaign needs (``single_campaign``), but the page of a
kept file opens while ParishSoft's data isn't loaded yet, and says so. Once the campaign
was created from the file, ``found`` shows what it leaves to do and nothing else
(``_later``), until the campaign goes live and the file is deleted.
"""

import hashlib
import re

from django.db import DatabaseError
from django.http import HttpResponse, HttpResponseRedirect, UnreadablePostError
from django.http.multipartparser import MultiPartParserError
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.http import require_http_methods

from parishkit.config import ConfigError
from parishkit.stewardship.campaigns.single_campaign import (
    first_campaign_admitted,
    first_campaign_offer,
    first_campaign_refused,
)
from parishkit.stewardship.campaigns.work_locks import (
    read_transaction,
    work_transaction,
)
from parishkit.stewardship.storage import StaleRecordError
from parishkit.stewardship.web.contracts import (
    ErrorCode,
    FieldError,
    validation_response,
)
from parishkit.stewardship.web.refusals import (
    Refusal,
    UserFacingStale,
    nothing_changed,
    unexpected_fields,
    with_default_code,
)

from . import admin_navigation
from . import campaign_setup_upload as files
from .actor_names import actor_names
from .admin_editing import error_response, principal
from .authentication import runtime
from .campaign_setup_create import to_check_later
from .campaign_setup_file import FILE_LIMIT, FORMAT
from .campaign_setup_mailings import last_year, left_over
from .campaign_setup_reader import REFUSALS, SetupFileRefused, logo
from .campaign_views import _state
from .hosted_files import clean_name
from .limiting import LimiterUnavailable
from .policy import Capability, allows
from .schedule_reads import campaign_schedules
from .sessions import authenticated_admin, csrf_header_only

# The upload's limit: one file and the form around it. Caddy admits a little more on
# this route (runtime_ingress), so this view is the one that refuses and explains.
FORM_ROOM = 64 * 1024
MAX_REQUEST = FILE_LIMIT + FORM_ROOM
UPLOAD_FIELDS = {"start", "csrfmiddlewaretoken"}
DISCARD_FIELDS = {"version", "sha256", "csrfmiddlewaretoken"}
# How long an upload and a page wait for the file that is being read just now.
UPLOAD_WAIT, PAGE_WAIT = 20, 5
NO_FILE = gettext_lazy("Choose last year's starting file.")
# Also said by the page script, since after a cut-off the answer rarely arrives.
CUT_OFF = gettext_lazy(
    "The file didn't arrive whole. The connection was too slow or broke off, or this "
    "site was being updated. Check the file again, on a faster connection if you can."
)
ERRORS = (
    ConfigError,
    DatabaseError,
    LimiterUnavailable,
    LookupError,
    PermissionError,
    StaleRecordError,
    ValueError,
)


# Why the campaign's form waits while the file is chosen and none is kept: a fresh
# campaign is for good. The page says it at the button, and the server refuses it too.
FILE_FIRST = gettext_lazy(
    "Check last year's file above first, or choose Start fresh there."
)


def panel(error="", *, chosen=False):
    """The context of the two choices, or of another file's field once one is kept.
    ``chosen`` says that the file is, as it always is after its refusal (``error``)."""
    return {
        "kept": files.waiting(),
        "max_bytes": FILE_LIMIT,
        "name_start": FORMAT,
        "cut_off": CUT_OFF,
        "error": error,
        "chosen": bool(error) or chosen,
        "first": FILE_FIRST,
    }


# The two pages that open ``_later``, by what their link says after ``?from=``.
OPENERS = {"content": "content_catalog", "schedules": "schedule_settings"}


def _opener(query):
    """The page that ``_later`` returns to: the link names one of ``OPENERS``, never
    an address. Without a name it is Pages and emails."""
    if not query:
        return OPENERS["content"]
    if set(query) != {"from"} or len(query.getlist("from")) != 1:
        raise unexpected_fields(query, allowed={"from"})
    if query["from"] not in OPENERS:
        raise unexpected_fields(query, allowed=())
    return OPENERS[query["from"]]


def _no_store(response):
    """The page holds the parish's texts by name; browsers keep no copy."""
    response["Cache-Control"] = "no-store"
    return response


def _admit(state):
    """What Create the campaign may do now (``first_campaign_offer``), or its refusal.

    ``state`` is ``campaign_views._state``'s, read in the caller's transaction.
    """
    offer = first_campaign_offer(state[0])
    if offer is None:
        raise first_campaign_refused()
    return offer


def _admit_upload(state):
    """Raise unless the first campaign may be created now, as its own page asks."""
    if state[3] or not first_campaign_admitted(state[0]):
        raise first_campaign_refused()


def _still_allowed(request, service):
    """Refuse a role that was taken away while the page or the file was read."""
    if not allows(
        authenticated_admin(request, store=service.store, read_only=True),
        Capability.CONFIGURE,
    ):
        raise PermissionError("Configuration access was revoked.")


def busy():
    """Somebody else's file is being sent or read. Nothing was changed."""
    return nothing_changed(
        validation_response(
            [FieldError(ErrorCode.UNAVAILABLE)],
            status=503,
            refusal=Refusal(
                message=_("Another starting file is being checked right now."),
                fix=_("Wait a few minutes, then try again."),
            ),
        )
    )


def _refused(request, message):
    """The two choices again, with the refusal at the file field (400).

    The page script puts them in place of those on the page, whichever page it is.
    The request's body may be unread, so it isn't asked for anything.
    """
    response = render(
        request,
        "stewardship/campaign-setup-check.html",
        {
            "upload": panel(message),
            "ready": True,
            "errors": [{"field_id": "campaign-setup-input", "message": message}],
        },
        status=400,
    )
    response.stewardship_safe_error = True
    # The refusal log's code for this page's own refusal (#1444).
    with_default_code(response)
    return _no_store(response)


@require_http_methods(["GET", "HEAD"])
def found(request):
    """What is in the kept file, or the form to choose one."""
    try:
        service = runtime()
        principal(request, service)
        _opener(request.GET)
        with read_transaction():
            state = _state(service)
            if not to_check_later(state[0].current_campaign):
                _admit(state)
            kept = files.waiting()
        try:
            if kept is None:
                # Nothing to read, so nobody else's file matters.
                raise files.FileBusy
            with files.FileLock(files.READ_LOCK, PAGE_WAIT), read_transaction():
                response = _page(request, _state(service))
        except files.FileBusy:
            with read_transaction():
                response = _page(request, _state(service), read=False)
        _still_allowed(request, service)
        return _no_store(response)
    except ERRORS as error:
        return error_response(error)


def _page(request, state, *, read=True):
    """``found``'s page, in its caller's transaction and lock. Without ``read`` a kept
    file is named, and its page says that it is being checked."""
    if to_check_later(state[0].current_campaign):
        return _later(request, state, read=read)
    offer = _admit(state)
    kept = files.CampaignSetupUpload.objects.first() if read else files.waiting()
    context = {"ready": offer == "ready", "upload": panel()}
    if kept is not None:
        context |= {
            "kept": kept,
            "by": actor_names([kept.uploaded_by]).get(str(kept.uploaded_by)),
        }
    if kept is not None and read:
        try:
            checked = files.check(bytes(kept.data))
            document = state[0].active_configuration.canonical_document
            context["look"] = files.look(
                checked,
                document["sections"]["parish"][0]["values"],
                files.parishsoft(document, state[2]),
            )
        except SetupFileRefused:
            # The bytes are the ones that passed, so an update changed the rules. The
            # reader's words, which send a person to last year's site, would be wrong.
            context["refused"] = True
    return render(request, "stewardship/campaign-setup-check.html", context)


def _later(request, state, *, read):
    """What the file that the campaign was created from leaves to do, to read only:
    what to check, and what of last year's was not suggested or not taken over."""
    parent = _opener(request.GET)
    admin_navigation.place(request, parent=parent)
    configuration, campaign = state[0], state[0].current_campaign
    # Before the row below, so that the bytes are in memory once.
    last = last_year(configuration, campaign) if read else None
    kept = files.CampaignSetupUpload.objects.first() if read else files.waiting()
    if kept is None:
        raise LookupError("The campaign went live, so the file is deleted.")
    context = {"kept": kept, "read": read, "again": request.get_full_path()}
    if read:
        try:
            checked = files.check(bytes(kept.data))
            # A line about a schedule or report email is in the list of those.
            mailed = last.mailings.left if last else ()
            context |= {
                "check": files.groups(checked.check),
                "added": bool(campaign_schedules(configuration, campaign.pk)),
                "not_offered": left_over(last, configuration, campaign, timezone.now())
                if last
                else (),
                "left": files.groups(
                    line for line in checked.left if line not in mailed
                ),
                "year": checked.setup["campaign_year"],
            }
        except SetupFileRefused:
            context["refused"] = True
    return render(request, "stewardship/campaign-setup-later.html", context)


def _read_upload(request):
    """The chosen file's name and bytes: no name for none, no bytes for too many.

    The spooled file is closed, and so deleted, before returning: the lock that
    allows one at a time covers the whole time that it exists. Raises
    ``UnreadablePostError`` for a body that broke off. The server mostly ends such a
    body as if it were whole, so one that is much shorter than declared counts too.
    """
    try:
        sent = list(request.FILES.lists())
    except MultiPartParserError:
        # No sources: a malformed body, which Django leaves unread, names no field.
        raise unexpected_fields() from None
    size = sum(one.size for _name, values in sent for one in values)
    try:
        if int(request.META["CONTENT_LENGTH"]) - size > FORM_ROOM:
            raise UnreadablePostError("The body is shorter than its Content-Length.")
        fields = request.POST.lists()
        if (
            set(request.POST) - UPLOAD_FIELDS
            or set(request.FILES) - {"file"}
            or any(len(values) != 1 for _name, values in [*fields, *sent])
            or request.POST.get("start", "file") != "file"
        ):
            raise unexpected_fields(
                request.POST, request.FILES, allowed=UPLOAD_FIELDS | {"file"}
            )
        upload = request.FILES.get("file")
        if upload is None:
            return None, None
        if upload.size > FILE_LIMIT:
            return upload.name, None
        return upload.name, upload.read(FILE_LIMIT + 1)
    finally:
        for _name, values in sent:
            for one in values:
                one.close()


@csrf_header_only
@require_http_methods(["POST"])
def upload(request):
    """Check one uploaded file and keep it, or say why it can't be used."""
    try:
        service = runtime()
        actor = principal(request, service).identity
        if request.GET:
            raise unexpected_fields(request.GET, allowed=())
        with read_transaction():
            _admit_upload(_state(service))
        length = request.META.get("CONTENT_LENGTH") or ""
        if not length.isdecimal():
            raise ValueError("An upload needs its Content-Length.")
        if int(length) > MAX_REQUEST:
            return _refuse(request, actor, "too_large", int(length))
        try:
            with files.FileLock(files.UPLOAD_LOCK):
                return _received(request, service, actor)
        except files.FileBusy:
            return _no_store(busy())
        except UnreadablePostError:
            return _refused(request, str(CUT_OFF))
    except ERRORS as error:
        return error_response(error)


def _refuse(request, actor, code, size, sha256=None):
    """Record a refused file by its code, then say why at the field."""
    with work_transaction():
        files.record_refusal(actor, code, size=size, sha256=sha256)
    return _refused(request, str(REFUSALS[code]))


def _received(request, service, actor):
    """``upload`` once its lock is held: take the file, check it, and go to its page."""
    name, data = _read_upload(request)
    if name is None:
        return _refused(request, str(NO_FILE))
    if data is None:
        return _refuse(request, actor, "too_large", request.FILES["file"].size)
    with files.FileLock(files.READ_LOCK, UPLOAD_WAIT):
        return _checked(request, service, actor, name, data)


def _checked(request, service, actor, name, data):
    """Check the received bytes and keep them, or say why not."""
    sha256 = hashlib.sha256(data).hexdigest()
    try:
        with read_transaction():
            checked = files.check(data)
    except SetupFileRefused as refusal:
        return _refuse(request, actor, refusal.code, len(data), sha256)
    counts = {
        "to_check": len({line.label for line in checked.check}),
        "left_out": len({line.label for line in checked.left}),
    }
    # The pictures are the largest part, and only the bytes are kept.
    del checked
    with work_transaction():
        # The site may have changed while the file was read.
        _admit_upload(_state(service))
        _still_allowed(request, service)
        files.keep(actor, name=clean_name(name), data=data, sha256=sha256, **counts)
    return _no_store(HttpResponseRedirect(reverse("admin:campaign_setup_upload")))


@require_http_methods(["GET", "HEAD"])
def last_logo(request):
    """The large logo of the kept file, encoded here again, for the choice of a look."""
    try:
        service = runtime()
        principal(request, service, passive=True)
        if request.GET:
            raise unexpected_fields(request.GET, allowed=())
        with files.FileLock(files.READ_LOCK, PAGE_WAIT), read_transaction():
            _admit(_state(service))
            kept = files.CampaignSetupUpload.objects.first()
            image = None if kept is None else logo(bytes(kept.data), "large")
        if image is None:
            raise LookupError("The starting file has no such logo.")
        _still_allowed(request, service)
        return _no_store(HttpResponse(image, content_type="image/png"))
    except files.FileBusy:
        return _no_store(busy())
    except ERRORS as error:
        return error_response(error)


@require_http_methods(["POST"])
def start_fresh(request):
    """Forget the kept file that the person saw, then show the form to choose one."""
    try:
        service = runtime()
        actor = principal(request, service).identity
        version, sha256 = (request.POST.get(key, "") for key in ("version", "sha256"))
        if (
            request.GET
            or request.FILES
            or set(request.POST) - DISCARD_FIELDS
            or any(len(values) != 1 for _name, values in request.POST.lists())
            or not version.isdecimal()
            or not re.fullmatch("[0-9a-f]{64}", sha256)
        ):
            raise unexpected_fields(
                request.GET, request.POST, request.FILES, allowed=DISCARD_FIELDS
            )
        try:
            with work_transaction():
                _admit(_state(service))
                files.discard(actor, int(version), sha256)
        except StaleRecordError as error:
            if hasattr(error, "refusal"):
                raise
            raise UserFacingStale(
                _("The starting file changed in another tab or session."),
                fix=_("Reload the page to see the one that is kept now."),
            ) from None
        return _no_store(HttpResponseRedirect(reverse("admin:campaign_setup_upload")))
    except ERRORS as error:
        return error_response(error)
