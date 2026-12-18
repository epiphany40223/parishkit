"""Hosted files (#346): the library page and a Family page with a hosted image.

The library is an action table (#879). ``/hosted-files`` lists one file in
use and two unused ones; its dialog posts to the real ``DELETE`` address,
which the fixture server answers as the view does (a redirect back), and its
refresh address shows the picnic image gone. ``BULK`` is the same library
whose refresh address shows both unused files gone, for Delete selected, and
``REFUSED`` one whose post is refused with the server's explanation.
``POSTS`` lists those answers, filled in by ``components``. ``RENAME`` is
Change placeholder name for an unused file, and ``RENAME_USED`` the same
page for a file in use, which says where instead of drawing the form.
``CLASSIC`` is the library's action table and its Delete dialog alone on
the classic base (admin-base.html, ``CLASSIC_PAGE``), for tests that
compare a classic page's shared parts with a converted page's, since
Hosted files itself converted (#3072).
"""

import json
from types import SimpleNamespace
from uuid import uuid4

from django.template import engines
from django.template.loader import render_to_string
from django.urls import reverse

from parishkit.stewardship.accounts.hosted_file_uses import Use
from parishkit.stewardship.accounts.hosted_file_views import (
    LIBRARY_SORTING,
    RenameForm,
    UploadForm,
)
from parishkit.stewardship.accounts.hosted_files import placeholder
from parishkit.stewardship.web.tables import paginate

# One small image the component server also serves, as the public route would.
IMAGE_TOKEN = "I" * 43
LIBRARY = "/hosted-files"
BULK = "/hosted-files-bulk"
REFUSED = "/hosted-files-refused"
RENAME = "/hosted-file-rename"
RENAME_USED = "/hosted-file-rename-used"
CLASSIC = "/hosted-files-classic"
DELETE = reverse("admin:hosted_file_delete")
# The refusal's own explanation, which the dialog shows.
REFUSAL = "A chosen file is now used by a page, an email or unsent mail."
POSTS = {}
# The file table's one unused row and its Delete dialog, on admin-base.html.
CLASSIC_PAGE = (
    "{% extends 'stewardship/admin-base.html' %}{% load stewardship %}"
    "{% block title %}Hosted files{% endblock %}{% block content %}"
    "<h1>Hosted files</h1>"
    '<div id="classic-files" data-table-region'
    ' data-refresh-url="/hosted-files-classic">'
    '<form method="post" action="/hosted-files-classic" id="classic-actions"'
    " data-row-actions>{% csrf_token %}</form>"
    '<div class="table-scroll" tabindex="0" role="region"'
    ' aria-labelledby="classic-caption"><table class="data-table">'
    '<caption id="classic-caption">Hosted files</caption><thead><tr>'
    '<th scope="col">Name</th><th scope="col">Actions</th></tr></thead>'
    '<tbody><tr><th scope="row">parish-map.pdf</th>'
    # A Django tag must stay on one line, so each is one string.
    '{% table_actions name="parish-map" edit="/hosted-file-rename" delete="1"'
    ' confirm="classic-delete" field="file_id" %}'
    "</tr></tbody></table></div>"
    '{% include "stewardship/components/confirm-dialog.html"'
    ' with dialog_id="classic-delete" form_id="classic-actions"'
    ' fallback="classic-caption" title_one="Delete {name}?"'
    ' title_many="Delete {count} files?"'
    ' body="Its link stops working everywhere." accept="Delete"'
    ' done_one="Deleted {name}." done_many="Deleted {count} files." %}'
    "</div>{% endblock %}"
)


def limited_form():
    """An upload form whose file may be at most 2,000 bytes (#563)."""
    form = UploadForm()
    form.fields["file"].widget.attrs |= {
        "data-max-bytes": 2000,
        "data-max-bytes-message": ROOM,
    }
    return form


ROOM = "This file is larger than the room left in the library."


def components(context, admin):
    """The library with one used document and one unused image."""

    def row(slug, kind, *, uses=(), image=False):
        """One library row shaped as ``hosted_file_views._rows`` builds it."""
        file = SimpleNamespace(
            pk=uuid4(),
            slug=slug,
            original_name=f"{slug}.{'png' if image else 'pdf'}",
            kind=kind,
            size=123456,
            width=800 if image else None,
            height=400 if image else None,
        )
        return {
            "file": file,
            "edit_url": f"/hosted-file-name/{slug}",
            "link": f"/files/{IMAGE_TOKEN}" if image else "/files/" + "D" * 43,
            "placeholder": placeholder(slug),
            "image_tag": (
                f'<img src="{placeholder(slug)}" alt="" width="534">' if image else ""
            ),
            "image": image,
            "type": "PNG image" if image else "PDF",
            "uses": list(uses),
            "missing": False,
        }

    rows = [
        row(
            "ministry-guide",
            "pdf",
            uses=[Use("content", "Sample campaign › Family welcome (page)")],
        ),
        row("parish-picnic", "png", image=True),
        row("parish-map", "pdf"),
    ]
    library = (
        context
        | admin
        | {
            "form": UploadForm(),
            "table": paginate(rows, {}, sorting=LIBRARY_SORTING),
            "uploaded": None,
            "uploaded_placeholder": "",
            "example_link": (
                '<a href="{{ file.ministry-guide }}">Ministry guide (PDF)</a>'
            ),
            "example_image": (
                '<img src="{{ file.parish-picnic }}" alt="Picnic" width="534">'
            ),
            "notice": None,
            "count": 3,
            "total": 370368,
            "max_files": 100,
            "max_bytes": 200 * 1024 * 1024,
        }
    )

    def page(shown, refresh_url, action=DELETE):
        """The library listing ``shown``, redrawn from ``refresh_url``.

        Its usage line counts ``shown``, and its upload notice names the
        picnic image while that is listed, as the view's ``?uploaded=`` does.
        """
        picnic = next(
            (r["file"] for r in shown if r["file"].slug == "parish-picnic"), None
        )
        html = render_to_string(
            "stewardship/hosted-files.html",
            library
            | {
                "table": paginate(shown, {}, sorting=LIBRARY_SORTING),
                "refresh_url": refresh_url,
                "count": len(shown),
                "total": sum(r["file"].size for r in shown),
                "uploaded": picnic,
                "uploaded_placeholder": placeholder("parish-picnic") if picnic else "",
            },
        )
        return "text/html", html.replace(f'action="{DELETE}"', f'action="{action}"')

    guide, _picnic, parish_map = rows
    POSTS.update(
        {
            DELETE: (303, LIBRARY, ""),
            f"{DELETE}?refused": (
                409,
                None,
                json.dumps(
                    {
                        "errors": [{"code": "stale"}],
                        "refusal": {
                            "message": REFUSAL,
                            "fix": "Reload the page to see where each file is used.",
                            "link": None,
                        },
                    }
                ),
            ),
        }
    )
    # The page the Name heading leads to, at the exact query string it
    # carries, for the in-place re-sort tests (#478).
    by_name = "/hosted-files?" + library["table"].heading_query("name")
    return {
        LIBRARY: page(rows, f"{LIBRARY}-one-deleted"),
        f"{LIBRARY}-one-deleted": page([guide, parish_map], f"{LIBRARY}-one-deleted"),
        # Only the file in use: rows, none of them selectable (#1332).
        f"{LIBRARY}-all-used": page([guide], f"{LIBRARY}-all-used"),
        BULK: page(rows, f"{BULK}-deleted"),
        f"{BULK}-deleted": page([guide], f"{BULK}-deleted"),
        REFUSED: page(rows, REFUSED, action=f"{DELETE}?refused"),
        # A library with 2,000 bytes of room, and a full one (#563).
        f"{LIBRARY}-limits": (
            "text/html",
            render_to_string(
                "stewardship/hosted-files.html",
                library | {"form": limited_form(), "refresh_url": f"{LIBRARY}-limits"},
            ),
        ),
        RENAME: (
            "text/html",
            render_to_string(
                "stewardship/hosted-file-rename.html",
                context
                | {
                    "admin_chrome": admin,
                    "file": SimpleNamespace(
                        slug="parish-map", original_name="parish-map.pdf"
                    ),
                    "uses": [],
                    "form": RenameForm(initial={"slug": "parish-map"}),
                },
            ),
        ),
        # A file in use: no form, the notice says where (#3072's look).
        RENAME_USED: (
            "text/html",
            render_to_string(
                "stewardship/hosted-file-rename.html",
                context
                | {
                    "admin_chrome": admin,
                    "file": SimpleNamespace(
                        slug="ministry-guide", original_name="ministry-guide.pdf"
                    ),
                    "uses": guide["uses"],
                    "form": None,
                },
            ),
        ),
        CLASSIC: (
            "text/html",
            engines["django"]
            .from_string(CLASSIC_PAGE)
            .render(context | {"admin_chrome": admin}),
        ),
        f"{LIBRARY}-full": (
            "text/html",
            render_to_string(
                "stewardship/hosted-files.html",
                library | {"library_full": True, "refresh_url": f"{LIBRARY}-full"},
            ),
        ),
        by_name: (
            "text/html",
            render_to_string(
                "stewardship/hosted-files.html",
                library
                | {
                    "table": paginate(rows, {"sort": "name"}, sorting=LIBRARY_SORTING),
                    "refresh_url": by_name,
                },
            ),
        ),
        "/hosted-file-unavailable": (
            "text/html",
            render_to_string(
                "stewardship/hosted-file-unavailable.html",
                {"parish": SimpleNamespace(name="Sample Parish", website="")},
            ),
        ),
        "/hosted-image-page": (
            "text/html",
            render_to_string(
                "stewardship/family-denied.html",
                context
                | {
                    "retry_path": "/",
                    "kind": "",
                    "public_content": (
                        f'<p><img src="/files/{IMAGE_TOKEN}" alt="Parish picnic"></p>'
                    ),
                },
            ),
        ),
    }
