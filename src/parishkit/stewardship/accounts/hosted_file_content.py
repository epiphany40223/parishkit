"""Hosted files in page and email content (#346): links and save-time checks.

``{{ file.<slug> }}`` expands to the file's public link when content renders
(``links_for``/``hosted_links``). Content being saved must name existing
files, show only images inline, and describe each image; the editor's copy
shows each image by its link (``visual_html``, #3268); a configuration
request holds the files its content names until it commits
(``pin_references``), so a deletion cannot slip in between.
"""

import json
import re

from django.db import connection
from django.utils.translation import gettext as _

from parishkit.config import ConfigError
from parishkit.stewardship.web.content import (
    FILE_PLACEHOLDER,
    HostedLinks,
    described_credentials,
    file_references,
    image_references,
    redraw_images,
)

from . import hosted_file_storage as storage
from .hosted_file_models import IMAGE_KINDS, HostedFile
from .hosted_files import link, media_root

# A raw hosted-file link in content, as the Admin page shows it.
FILE_LINK = re.compile(r"/files/([A-Za-z0-9_-]{43})")


def links_for(origin, *values):
    """``hosted_links(origin)`` if any of ``values`` names a file, else None.

    Rendering content without file placeholders costs no query.
    """
    if any(value and file_references(value) for value in values):
        return hosted_links(origin or "")
    return None


def hosted_links(origin):
    """Every file's public link, for rendering ``{{ file.<slug> }}``."""
    return HostedLinks(
        origin,
        {
            slug: link(origin, token)
            for slug, token in HostedFile.objects.values_list("slug", "token")
        },
    )


def stored_files(rows):
    """The rows whose bytes are still there (one may be Missing after a
    restore). Every row counts where storage can't be looked at, since saying
    an image is gone would then be wrong."""
    try:
        root = media_root()
    except ConfigError:
        return list(rows)
    return [row for row in rows if storage.exists(root, row.pk, row.size)]


def visual_html(html):
    """Sanitized content HTML as the editor's writing area shows it (#3268).

    Each image's ``src`` is the file's public link, so the real picture shows,
    with the placeholder that is stored beside it (``data-source``), which
    the editor's script writes back. Its ``height`` keeps its room while it
    loads. An image that is no longer in the library has no ``src`` and says
    so (``data-gone``). A copy for the screen only: the sanitizer would drop
    an image with the public link, never store it.
    """
    slugs, _missing = image_references(html)
    if not slugs:
        return html
    images = HostedFile.objects.filter(slug__in=slugs, kind__in=IMAGE_KINDS)
    return draw_images(html, stored_files(images))


def draw_images(html, images):
    """``visual_html`` for the library's ``images``, read already."""
    rows = {row.slug: row for row in images}

    def draw(slug, attributes):
        shown = {"data-source": attributes.pop("src")} | attributes
        row = rows.get(slug)
        if row is None:
            return shown | {"data-gone": ""}
        shown["src"] = link("", row.token)
        if "width" in shown:
            width = int(shown["width"])
            shown["height"] = str(max(round(row.height * width / row.width), 1))
        return shown

    return redraw_images(html, draw)


def content_problems(html, text, kinds=None, *, undescribed=True):
    """Plain-language problems with the hosted files content names.

    Used when content is saved: every placeholder must name an existing
    file, an inline image must name an image, and needs alt text that holds
    no Family code or link. ``kinds`` are the files' kinds by slug where they
    are known already; else the library is read. ``undescribed`` False leaves out an
    image without alt text, the one problem that last year's starting file may bring.
    """
    slugs = file_references(html) | file_references(text)
    images, missing_alt = image_references(html)
    if not slugs | images:
        return []
    if kinds is None:
        rows = HostedFile.objects.filter(slug__in=slugs | images)
        kinds = dict(rows.values_list("slug", "kind"))
    problems = [
        _(
            "The image %(slug)s is no longer in Hosted files. Choose another "
            "image, or remove it."
        )
        % {"slug": slug}
        if slug in images
        else _("{{ file.%(slug)s }} does not match any hosted file.") % {"slug": slug}
        for slug in sorted((slugs | images) - kinds.keys())
    ]
    problems += [
        _(
            "{{ file.%(slug)s }} is a document, not an image. Remove the "
            "image, and link to the file with the Link button instead."
        )
        % {"slug": slug}
        for slug in sorted(images & kinds.keys())
        if kinds[slug] not in IMAGE_KINDS
    ]
    if missing_alt and undescribed:
        problems.append(
            _(
                "An image has no description. Describe it (its alt text), or say "
                'that it is only decoration (alt="").'
            )
        )
    problems += [
        _(
            "An image's description can't hold {{ %(name)s }}. Put it in the text, "
            "where every reader sees it."
        )
        % {"name": name}
        for name in described_credentials(html)
    ]
    return problems


def pin_references(patch):
    """Hold every file a configuration request's content names until it commits.

    Called in the request's own transaction: ``FOR KEY SHARE`` conflicts
    with a deletion's or rename's row lock, so a file cannot disappear
    between this check and the pending request becoming visible to the
    in-use guard. Both placeholders and raw ``/files/<token>`` links count,
    as they do for the guard. A placeholder with no file refuses the
    request; a link to a file that is already gone does not (it only shows
    the unavailable page).
    """
    text = json.dumps(patch, ensure_ascii=False)
    slugs = set(FILE_PLACEHOLDER.findall(text))
    tokens = set(FILE_LINK.findall(text))
    if not slugs and not tokens:
        return
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT slug FROM public.stewardship_hosted_file "
            "WHERE slug = ANY(%s) OR token = ANY(%s) ORDER BY id FOR KEY SHARE",
            [sorted(slugs), sorted(tokens)],
        )
        found = {row[0] for row in cursor.fetchall()}
    if slugs - found:
        raise ConfigError("Content names a hosted file that does not exist.")
