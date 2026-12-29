"""Hosted files (#346): the Administrator library page.

The page lists, uploads, renames and deletes files; every action needs a
current Administrator and a CSRF token, like content edits (no fresh
sign-in). Its table is an action table (#879): each unused file's Edit opens
the placeholder-name page and its Delete, like Delete selected, confirms in
the shared dialog, which posts here and redraws the table in place.

The content editor's Insert image dialog (#3268) lists the library's images
from ``images`` and uploads through the same ``upload``, which answers it with
JSON; its Link dialog asks ``link_targets``. See
docs/specs/stewardship/hosted-files/spec.md.
"""

from urllib.parse import urlencode
from uuid import UUID

from django import forms
from django.core import signing
from django.db import DatabaseError
from django.http import HttpResponseRedirect, JsonResponse, UnreadablePostError
from django.shortcuts import render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.http import require_http_methods

from parishkit.config import ConfigError
from parishkit.stewardship.storage import StaleRecordError
from parishkit.stewardship.web.admin_forms import AdminForm
from parishkit.stewardship.web.contracts import filters
from parishkit.stewardship.web.field_rules import refuse_empty_file
from parishkit.stewardship.web.hosted_file_types import FileRefused
from parishkit.stewardship.web.refusals import (
    UserFacingStale,
    unexpected_fields,
    with_codes,
    with_default_code,
)
from parishkit.stewardship.web.tables import Sorting, paginate, table_parameters

from . import hosted_file_content, hosted_file_uses, hosted_files
from . import hosted_file_storage as storage
from .admin_editing import error_response, principal, summary_errors
from .authentication import runtime
from .configuration_installation import coherent_configuration
from .content_editor import EMAIL_FULL_WIDTH
from .hosted_file_models import (
    IMAGE_KINDS,
    MAX_FILE_BYTES,
    MAX_FILES,
    MAX_LIBRARY_BYTES,
    MAX_SLUG,
    HostedFile,
)
from .limiting import LimiterUnavailable
from .sessions import csrf_header_only

# The one request body larger than the 6 MB default: a 10 MiB file plus form
# overhead. Caddy admits a larger body on this route only, up to one MiB more
# (runtime_ingress, #2435), so this view is the one that refuses and explains.
MAX_UPLOAD_REQUEST = 11 * 1024 * 1024
ERRORS = (
    ConfigError,
    DatabaseError,
    LimiterUnavailable,
    LookupError,
    PermissionError,
    StaleRecordError,
    ValueError,
    signing.BadSignature,
)
ACCEPT = ".pdf,.docx,.xlsx,.pptx,.png,.jpg,.jpeg,.gif"
KIND_LABELS = {
    "pdf": gettext_lazy("PDF"),
    "docx": gettext_lazy("Word document"),
    "xlsx": gettext_lazy("Excel workbook"),
    "pptx": gettext_lazy("PowerPoint presentation"),
    "png": gettext_lazy("PNG image"),
    "jpeg": gettext_lazy("JPEG image"),
}
REFUSALS = {
    "empty": gettext_lazy("Choose a file to upload."),
    "too_large": gettext_lazy("Choose a file no larger than 10 MB."),
    "type": gettext_lazy(
        "This file type isn't accepted. Upload a PDF, Word (.docx), Excel "
        "(.xlsx), PowerPoint (.pptx), PNG, JPEG or GIF file."
    ),
    "legacy_office": gettext_lazy(
        "Older Office files (.doc, .xls, .ppt) and password-protected Office "
        "files can't be hosted. Open the file in Office and save it as .docx, "
        ".xlsx or .pptx without a password."
    ),
    "macro": gettext_lazy(
        "Office files with macros, embedded objects or links to outside "
        "templates can't be hosted. Save it as .docx, .xlsx or .pptx without "
        "macros or embedded objects, or save it as a PDF."
    ),
    "heic": gettext_lazy(
        "This is an iPhone photo (HEIC), which can't be hosted. Open it on a "
        "computer, save or export it as a JPEG, then upload the JPEG."
    ),
    "animated": gettext_lazy("Animated images can't be hosted; upload a still image."),
    "image": gettext_lazy(
        "This image can't be read, or is larger than 16 million pixels."
    ),
    "slug_invalid": gettext_lazy(
        "Use lowercase letters, digits and single hyphens, up to 64 characters."
    ),
    "slug_taken": gettext_lazy("Another file already uses this placeholder name."),
    "full": gettext_lazy(
        "The library is full (100 files or 200 MB). Delete unused files first."
    ),
}
# The same refusals where only an image will do (the Insert image dialog).
IMAGE_REFUSALS = REFUSALS | dict.fromkeys(
    ("type", "legacy_office", "macro", "document"),
    gettext_lazy("This isn't a JPEG, PNG or GIF image. Choose one that is."),
)


# The placeholder-name rule (SLUG_PATTERN) for the browser's own check
# (#563), allowing the spaces around it that the server strips.
SLUG_INPUT = r" *[a-z0-9]+(-[a-z0-9]+)* *"


def _upload_limits(form, files):
    """Give the upload form the library's room, and say whether it is full.

    The browser then refuses a file larger than the 10 MB limit, or than
    the room left in the library, at the field (data-max-bytes in ui-v1.js),
    and a full library shows Upload unavailable with why (#563). The
    server still checks both on every upload.
    """
    total = sum(row.size for row in files)
    room = MAX_LIBRARY_BYTES - total
    attrs = form.fields["file"].widget.attrs
    # data-table-sync: an in-place deletion's redraw gives the field its
    # fresh limit, keeping the chosen file (syncControls in ui-v1.js, #1252).
    attrs["data-table-sync"] = True
    attrs["data-max-bytes"] = max(min(MAX_FILE_BYTES, room), 0)
    attrs["data-max-bytes-message"] = (
        REFUSALS["too_large"]
        if room >= MAX_FILE_BYTES
        else _(
            "This file is larger than the room left in the library. "
            "Delete unused files first, or choose a smaller file."
        )
    )
    return len(files) >= MAX_FILES or room <= 0


class UploadForm(AdminForm):
    """The file and an optional placeholder name; everything else is derived."""

    # A 0-byte file is refused as soon as it is chosen (#1577).
    file = refuse_empty_file(
        forms.FileField(
            label=gettext_lazy("File"),
            max_length=255,
            widget=forms.ClearableFileInput(
                attrs={
                    "accept": ACCEPT,
                    "data-slug-from": "",
                    "data-missing-hint": REFUSALS["empty"],
                    # After an in-place Upload (#519) the emptied form holds
                    # Upload until a file is chosen, so focus goes here, to
                    # the field the reader uses next.
                    "data-in-place-focus": "",
                }
            ),
            help_text=gettext_lazy(
                "PDF, Word, Excel, PowerPoint, PNG, JPEG or GIF, up to 10 MB."
            ),
        )
    )
    slug = forms.CharField(
        label=gettext_lazy("Placeholder name"),
        max_length=MAX_SLUG,
        required=False,
        widget=forms.TextInput(
            attrs={
                "data-slug-to": "",
                "autocomplete": "off",
                "spellcheck": "false",
                "pattern": SLUG_INPUT,
                "data-missing-hint": REFUSALS["slug_invalid"],
            }
        ),
        help_text=gettext_lazy(
            "Lowercase letters, digits and hyphens. Leave blank to use the file name."
        ),
    )


class RenameForm(AdminForm):
    """A new placeholder name for an unused file."""

    slug = forms.CharField(
        label=gettext_lazy("Placeholder name"),
        max_length=MAX_SLUG,
        widget=forms.TextInput(
            attrs={
                "autocomplete": "off",
                "spellcheck": "false",
                "pattern": SLUG_INPUT,
                "data-missing-hint": REFUSALS["slug_invalid"],
                "data-empty-hint": gettext_lazy("Type the new placeholder name."),
            }
        ),
        help_text=gettext_lazy("Lowercase letters, digits and hyphens."),
    )


# Every data column sorts on the server over the whole library (at most
# MAX_FILES rows, read in placeholder order, so equal values keep that
# order). Preview is a thumbnail of the Type column and Actions holds
# controls, so neither is a sort key; Used in sorts by how many uses.
LIBRARY_SORTING = Sorting.by_column(
    {
        "name": lambda row: row["file"].original_name.casefold(),
        "placeholder": lambda row: row["file"].slug,
        "type": lambda row: str(row["type"]).casefold(),
        "size": lambda row: row["file"].size,
        "uses": lambda row: len(row["uses"]),
    },
    default="placeholder",
    descending_first={"size", "uses"},
)


def _no_store(response):
    """Admin pages carry configuration; browsers keep no copy."""
    response["Cache-Control"] = "no-store"
    return response


def _rows(files):
    """Library rows with their uses, presentation strings and state."""
    origin = hosted_files.public_origin()
    root = hosted_files.media_root()
    uses = hosted_file_uses.file_uses([row.pk for row in files])
    return [
        {
            "file": row,
            "link": hosted_files.link(origin, row.token),
            "placeholder": hosted_files.placeholder(row.slug),
            "image_tag": (
                f'<img src="{hosted_files.placeholder(row.slug)}" alt="" '
                f'width="{min(row.width, EMAIL_FULL_WIDTH)}">'
                if row.kind in IMAGE_KINDS
                else ""
            ),
            "image": row.kind in IMAGE_KINDS,
            "type": KIND_LABELS[row.kind],
            "uses": uses.get(row.pk, []),
            "edit_url": reverse("admin:hosted_file_rename", args=[row.pk]),
            "missing": not storage.exists(root, row.pk, row.size),
        }
        for row in files
    ]


def _library(request, *, form=None, status=200):
    """Render the library page with its upload form."""
    selected = filters(request.GET, allowed=table_parameters() | {"uploaded"})
    files = list(HostedFile.objects.order_by("slug"))
    uploaded = None
    if selected.get("uploaded"):
        uploaded = next(
            (row for row in files if str(row.pk) == selected["uploaded"]), None
        )
    table = paginate(_rows(files), selected, sorting=LIBRARY_SORTING)
    form = form or UploadForm()
    full = _upload_limits(form, files)
    # The table region, the usage line and the upload notice redraw from
    # this address after a deletion: the page as shown (sort, page and size)
    # and its upload notice, which the redraw drops once that file is gone.
    shown = urlencode(selected)
    refresh_url = reverse("admin:hosted_files") + (f"?{shown}" if shown else "")
    response = render(
        request,
        "stewardship/hosted-files.html",
        {
            "form": form,
            "library_full": full,
            "table": table,
            "refresh_url": refresh_url,
            "uploaded": uploaded,
            "uploaded_placeholder": (
                hosted_files.placeholder(uploaded.slug) if uploaded else ""
            ),
            # A refused upload's errors, for the page's error summary: an
            # in-place Upload (#519) moves it into the Upload panel, focuses
            # it and reads it out, so the reason is said, not only shown.
            "errors": summary_errors(form) if status == 400 else [],
            "count": len(files),
            "total": sum(row.size for row in files),
            "max_files": MAX_FILES,
            "max_bytes": MAX_LIBRARY_BYTES,
        },
        status=status,
    )
    if status != 200:
        response.stewardship_safe_error = True
        # The refusal log's code for this page's own refusal (#1444).
        with_default_code(response)
    return _no_store(response)


@require_http_methods(["GET", "HEAD"])
def library(request):
    """List the hosted files, where each is used, and the upload form."""
    try:
        principal(request, runtime())
        return _library(request)
    except ERRORS as error:
        return error_response(error)


def _image_row(row):
    """One image as the Insert image dialog lists it. Its address is this
    site's own path, like the one the writing area shows."""
    return {
        "slug": row.slug,
        "name": row.original_name,
        "url": hosted_files.link("", row.token),
        "width": row.width,
        "height": row.height,
    }


def _library_state():
    """The dialog's list of images, newest first, and the library's room.

    An image whose stored copy is Missing is left out, since it would show
    nothing. ``full`` says that nothing more fits.
    """
    files = list(HostedFile.objects.order_by("-created_at", "slug"))
    images = [row for row in files if row.kind in IMAGE_KINDS]
    total = sum(row.size for row in files)
    return {
        "images": [_image_row(row) for row in hosted_file_content.stored_files(images)],
        "full": len(files) >= MAX_FILES or total >= MAX_LIBRARY_BYTES,
    }


@require_http_methods(["GET"])
def images(request):
    """The library's images, for the content editor's Insert image dialog.

    A passive read, like the editor's live preview: it never renews the idle
    session, and it changes nothing.
    """
    try:
        principal(request, runtime(), read_only=True)
        filters(request.GET, allowed=set())
        return _no_store(JsonResponse(_library_state()))
    except ERRORS as error:
        return error_response(error)


def _file_row(row):
    """One file as the Link dialog lists it; see ``_image_row``."""
    return {
        "slug": row.slug,
        "name": row.original_name,
        "type": str(KIND_LABELS[row.kind]),
        "url": hosted_files.link("", row.token),
    }


@require_http_methods(["GET"])
def link_targets(request):
    """What the content editor's Link dialog can link to (#3268): the hosted
    files, newest first, and the parish's own two addresses as they are now.

    ``giving`` is empty while Parish settings has no giving page; a link to it
    then goes to the website (``giving_url``), which the dialog says. A file
    whose stored copy is Missing is left out, since its link shows the
    unavailable page. A passive read, like ``images``.
    """
    try:
        service = runtime()
        principal(request, service, read_only=True)
        filters(request.GET, allowed=set())
        parish = coherent_configuration(service.store).active_configuration.parish
        files = HostedFile.objects.order_by("-created_at", "slug")
        return _no_store(
            JsonResponse(
                {
                    "files": [
                        _file_row(row)
                        for row in hosted_file_content.stored_files(files)
                    ],
                    "website": parish.website,
                    "giving": parish.online_giving_url or "",
                }
            )
        )
    except ERRORS as error:
        return error_response(error)


@csrf_header_only
@require_http_methods(["POST"])
def upload(request):
    """Store one validated upload, then return to the library.

    The token comes from the X-CSRFToken header (#4282), which both upload
    forms' scripts send, so a request is refused before its body is read.
    ``image_only`` is posted by the Insert image dialog: the file must be an
    image, and the answer is JSON: the dialog's list again with the new
    image's slug, or the refusal's words. Every check and limit is the same.
    """
    try:
        length = request.META.get("CONTENT_LENGTH") or "0"
        if not length.isdecimal() or int(length) > MAX_UPLOAD_REQUEST:
            raise ValueError("The upload is too large.")
        actor = principal(request, runtime())
        filters(request.GET, allowed=set())
        if (
            set(request.POST) - {"slug", "image_only", "csrfmiddlewaretoken"}
            or set(request.FILES) - {"file"}
            or any(len(values) != 1 for _, values in request.POST.lists())
            or any(len(values) != 1 for _, values in request.FILES.lists())
        ):
            raise unexpected_fields(
                request.POST,
                request.FILES,
                allowed={"slug", "image_only", "csrfmiddlewaretoken", "file"},
            )
        image_only = "image_only" in request.POST
        refusals = IMAGE_REFUSALS if image_only else REFUSALS
        form = UploadForm(request.POST, request.FILES)
        if form.is_valid():
            value = form.cleaned_data["file"]
            try:
                if value.size > MAX_FILE_BYTES:
                    raise FileRefused("too_large")
                row = hosted_files.upload(
                    actor,
                    value,
                    name=value.name,
                    slug=form.cleaned_data["slug"].strip(),
                    image_only=image_only,
                )
            except (FileRefused, hosted_files.HostedFileError) as refusal:
                field = "slug" if refusal.reason.startswith("slug") else "file"
                form.add_error(
                    field,
                    forms.ValidationError(
                        str(refusals[refusal.reason]), code=refusal.reason
                    ),
                )
            else:
                if image_only:
                    answer = _library_state() | {"uploaded": row.slug}
                    return _no_store(JsonResponse(answer))
                return _no_store(
                    HttpResponseRedirect(
                        reverse("admin:hosted_files") + f"?uploaded={row.pk}"
                    )
                )
        if image_only:
            [refused, *_rest] = form.errors.as_data().values()
            response = JsonResponse({"refused": refused[0].messages[0]}, status=400)
            response.stewardship_safe_error = True
            # The refusal log's code (#1444).
            return _no_store(with_codes(response, refused[0].code))
        return _library(request, form=form, status=400)
    except UnreadablePostError:
        # The connection broke while the body was read: no fault of the site's.
        return error_response(ValueError("The upload broke off."))
    except ERRORS as error:
        return error_response(error)


def _selected(request):
    """The distinct file IDs the dialog posted, validated as UUIDs."""
    values = request.POST.getlist("file_id")
    if not values or len(values) > MAX_FILES or len(set(values)) != len(values):
        raise ValueError("Select at least one file.")
    return [UUID(value) for value in values]


# The dialog's refusals (#879), by what went wrong. They name no file: the
# reader reloads the page, whose Used in column then says where each file is
# used.
DELETE_REFUSALS = {
    "in_use": (
        gettext_lazy(
            "A chosen file is now used by a page, an email or unsent mail, so "
            "nothing was deleted."
        ),
        gettext_lazy("Reload the page to see where each file is used."),
    ),
    "busy": (
        gettext_lazy("The library was busy, so nothing was deleted."),
        gettext_lazy("Try again in a moment."),
    ),
}


def _delete_refusal(reason):
    """A fresh 409 refusal for the dialog, from ``DELETE_REFUSALS``."""
    message, fix = DELETE_REFUSALS[reason]
    return UserFacingStale(message, fix=fix)


@require_http_methods(["POST"])
def delete(request):
    """Delete the files the confirmation dialog names, then return to the library.

    The dialog (admin-portal spec, "Row actions and confirmation") posts the
    chosen ``file_id`` values. ``hosted_file_uses.delete_many`` deletes them
    all or none: under one hold of the storage lock and in one transaction it
    locks every chosen row, rechecks their uses and deletes them (one already
    gone counts as deleted). So the whole request is refused, and nothing is
    deleted, when any chosen file is in use, or when the storage lock is busy
    or the database fails. Success redirects to the library, which the dialog
    then redraws in place.
    """
    try:
        actor = principal(request, runtime())
        filters(request.GET, allowed=set())
        allowed = {"file_id", "csrfmiddlewaretoken"}
        if request.FILES or set(request.POST) - allowed:
            raise unexpected_fields(
                request.POST, request.FILES, allowed=allowed, multiple={"file_id"}
            )
        ids = _selected(request)
        try:
            hosted_file_uses.delete_many(actor, ids)
        except hosted_files.HostedFileError:
            raise _delete_refusal("in_use") from None
        except (ConfigError, DatabaseError):
            # Busy storage or a brief database problem: the transaction
            # rolled back, so every chosen file is untouched.
            raise _delete_refusal("busy") from None
        return _no_store(HttpResponseRedirect(reverse("admin:hosted_files")))
    except ERRORS as error:
        return error_response(error)


@require_http_methods(["GET", "HEAD", "POST"])
def rename(request, file_id):
    """Change an unused file's placeholder name; its link never changes."""
    try:
        actor = principal(request, runtime())
        filters(request.GET, allowed=set())
        row = HostedFile.objects.filter(pk=file_id).first()
        if row is None:
            raise LookupError("The hosted file no longer exists.")
        uses = hosted_file_uses.file_uses([row.pk]).get(row.pk, [])
        status, codes = 200, ()
        if request.method == "POST":
            allowed = {"slug", "csrfmiddlewaretoken"}
            if set(request.POST) - allowed:
                raise unexpected_fields(request.POST, allowed=allowed)
            form = RenameForm(request.POST)
            if form.is_valid():
                try:
                    hosted_file_uses.rename(
                        actor, row.pk, form.cleaned_data["slug"].strip()
                    )
                except hosted_files.HostedFileError as refusal:
                    uses = list(refusal.uses) or uses
                    # In use is shown by the uses list, not at the field.
                    codes = (refusal.reason,) if refusal.reason == "in_use" else ()
                    if refusal.reason != "in_use":
                        form.add_error(
                            "slug",
                            forms.ValidationError(
                                str(REFUSALS[refusal.reason]), code=refusal.reason
                            ),
                        )
                else:
                    return _no_store(
                        HttpResponseRedirect(reverse("admin:hosted_files"))
                    )
            status = 400
        else:
            form = RenameForm(initial={"slug": row.slug})
        response = render(
            request,
            "stewardship/hosted-file-rename.html",
            {"file": row, "form": form, "uses": uses},
            status=status,
        )
        if status != 200:
            response.stewardship_safe_error = True
            # The refusal log's codes for this page's own refusal (#1444).
            with_default_code(response, *codes)
        return _no_store(response)
    except ERRORS as error:
        return error_response(error)
