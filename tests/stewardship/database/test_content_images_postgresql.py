"""The content editor's images and links against PostgreSQL (#3268).

The Insert image dialog's list and uploads, as the web login; the writing
area's copy of a text, which shows each image by its link and never stores
it; what the Link dialog can link to; and an image and links from the
dialogs in the email Families get.
"""

from uuid import uuid4

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError
from django.test import Client

from parishkit.stewardship.accounts import content_views, hosted_file_views
from parishkit.stewardship.accounts.content_forms import ContentForm
from parishkit.stewardship.accounts.hosted_file_content import links_for, visual_html
from parishkit.stewardship.accounts.hosted_file_models import HostedFile
from parishkit.stewardship.accounts.models import PortalSession
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import FamilyDeliveryMail
from parishkit.stewardship.web.content import prepare_content, render_template

from .. import hosted_file_samples as samples
from .auth_builders import signed_in
from .task_logins import task_login
from .test_campaign_views_postgresql import post
from .test_hosted_files_postgresql import (
    DELETE,
    ORIGIN,
    draft,
    save_page,
    uploaded,
)

pytestmark = pytest.mark.django_db(transaction=True)
IMAGES = "/admin/content/images"
TARGETS = "/admin/content/link-targets"
UPLOAD = "/admin/parish/files/uploads/"
PREVIEW = "/admin/content/plain-text"


@pytest.fixture
def media(tmp_path, settings):
    """Private media and a public origin, as the web runtime configures them."""
    root = tmp_path / "media"
    root.mkdir(mode=0o700)
    settings.STEWARDSHIP_MEDIA_ROOT = root
    settings.STEWARDSHIP_PUBLIC_ORIGIN = ORIGIN
    return root


def from_dialog(browser, name, data):
    """Upload as the dialog does."""
    return post(
        browser,
        UPLOAD,
        {"file": SimpleUploadedFile(name, data), "image_only": "1"},
    )


def image(slug, alt="Lunch", width=534):
    """An image's tag as the editor stores it."""
    return f'<img src="{{{{ file.{slug} }}}}" alt="{alt}" width="{width}">'


def test_the_dialog_lists_images_alone_newest_first(auth_service, google, media):
    """Documents and an image whose stored copy is gone are left out, the list
    is a passive read, and only an Administrator may have it."""
    browser, _ = signed_in()
    with task_login(ServiceRole.WEB):
        uploaded(browser, "Guide.pdf", samples.pdf())
        first = uploaded(browser, "Picnic.jpg", samples.image("JPEG", (400, 200)))
        second = uploaded(browser, "Logo.png", samples.image("PNG", (40, 20)))
        session = PortalSession.objects.get(revoked_at__isnull=True)
        answer = browser.get(IMAGES)
    assert answer.status_code == 200 and answer["Cache-Control"] == "no-store"
    assert answer.json() == {
        "images": [
            {
                "slug": row.slug,
                "name": row.original_name,
                "url": f"/files/{row.token}",
                "width": row.width,
                "height": row.height,
            }
            for row in (second, first)
        ],
        "full": False,
    }
    assert (
        PortalSession.objects.get(pk=session.pk).last_activity_at
        == session.last_activity_at
    )
    (media / "hosted-files" / second.pk.hex).unlink()
    names = [row["slug"] for row in browser.get(IMAGES).json()["images"]]
    assert names == ["picnic"]
    assert browser.get(IMAGES + "?x=1").status_code == 400
    assert browser.post(IMAGES).status_code in {403, 405}
    assert Client().get(IMAGES).status_code in {302, 403}


def test_a_link_can_go_to_any_file_and_the_parish_s_own_addresses(
    auth_service, google, media, monkeypatch
):
    """Documents too, newest first, without one whose stored copy is gone; an
    unset giving page is empty. A passive read, for an Administrator alone."""
    root = hosted_file_views.coherent_configuration(auth_service.store)
    parish = root.active_configuration.parish
    browser, _ = signed_in()
    with task_login(ServiceRole.WEB):
        guide = uploaded(browser, "Guide.pdf", samples.pdf())
        photo = uploaded(browser, "Picnic.jpg", samples.image("JPEG", (400, 200)))
        session = PortalSession.objects.get(revoked_at__isnull=True)
        answer = browser.get(TARGETS)
    assert answer.status_code == 200 and answer["Cache-Control"] == "no-store"
    assert answer.json() == {
        "files": [
            {
                "slug": row.slug,
                "name": row.original_name,
                "type": kind,
                "url": f"/files/{row.token}",
            }
            for row, kind in ((photo, "JPEG image"), (guide, "PDF"))
        ],
        "website": parish.website,
        "giving": parish.online_giving_url or "",
    }
    assert (
        PortalSession.objects.get(pk=session.pk).last_activity_at
        == session.last_activity_at
    )
    (media / "hosted-files" / photo.pk.hex).unlink()
    giving = "https://give.example.org/parish"
    for value, shown in ((giving, giving), (None, "")):
        parish.online_giving_url = value
        monkeypatch.setattr(
            hosted_file_views, "coherent_configuration", lambda _store: root
        )
        answer = browser.get(TARGETS).json()
        assert [row["slug"] for row in answer["files"]] == ["guide"]
        assert answer["giving"] == shown
    assert browser.get(TARGETS + "?x=1").status_code == 400
    assert browser.post(TARGETS).status_code in {403, 405}
    assert Client().get(TARGETS).status_code in {302, 403}


def test_the_dialog_uploads_an_image_through_the_same_checks(
    auth_service, google, media
):
    """It becomes an ordinary hosted file, audited, and is named in the
    answer; a document, an iPhone photo and the rest are refused in words and
    store nothing."""
    browser, _ = signed_in()
    with task_login(ServiceRole.WEB):
        answer = from_dialog(browser, "Parish Picnic.png", samples.image("PNG"))
    assert answer.status_code == 200, answer.content
    assert answer.json()["uploaded"] == "parish-picnic"
    assert [row["slug"] for row in answer.json()["images"]] == ["parish-picnic"]
    row = HostedFile.objects.get()
    assert (row.kind, row.original_name) == ("png", "Parish Picnic.png")
    assert AuditEvent.objects.filter(event_type="hosted_file_uploaded").count() == 1
    heic = b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic" + b"photo"
    for name, data, words in (
        ("Guide.pdf", samples.pdf(), "isn't a JPEG, PNG or GIF"),
        ("IMG_1.HEIC", heic, "save or export it as a JPEG"),
        ("notes.txt", b"words", "isn't a JPEG, PNG or GIF"),
        ("wave.gif", samples.image("GIF", frames=2), "still image"),
        ("broken.png", b"\x89PNG\r\n\x1a\nno", "can't be read"),
    ):
        refused = from_dialog(browser, name, data)
        assert refused.status_code == 400, name
        assert words in refused.json()["refused"], name
    assert HostedFile.objects.count() == 1
    # The library's own form says the same of an iPhone photo, at its field.
    page = post(
        browser, UPLOAD, {"file": SimpleUploadedFile("a.heic", heic), "slug": ""}
    )
    assert page.status_code == 400
    assert "save or export it as a JPEG" in page.content.decode()


def test_the_writing_area_shows_the_link_and_the_source_the_placeholder(
    auth_service, google, media
):
    """On the page as it opens and in the live preview's answer: the picture's
    link, its room and its placeholder; the source and the saved text hold the
    placeholder alone, and a posted link is not stored."""
    store = auth_service.store
    _campaign, catalog = draft(store)
    browser, _ = signed_in()
    row = uploaded(browser, "Picnic.jpg", samples.image("JPEG", (800, 400)))
    html = f"<p>{image('picnic')}</p>"
    drawn = (
        '<p><img data-source="{{ file.picnic }}" alt="Lunch" width="534" '
        f'src="/files/{row.token}" height="267"></p>'
    )
    assert visual_html(html) == drawn
    answer = post(browser, PREVIEW, {"html": html}).json()
    assert (answer["html"], answer["visual"]) == (html, drawn)
    assert answer["text"] == "[Image: Lunch]"
    preview, _accepted = save_page(store, browser, catalog, html)
    assert f"{ORIGIN}/files/{row.token}" in preview.content.decode()
    page = browser.get(catalog + "page/welcome/").content.decode()
    assert drawn in page
    # What the writing area holds, posted as it is, loses the image.
    assert post(browser, PREVIEW, {"html": drawn}).json()["html"] == "<p></p>"
    # Deleted behind the content's back, it keeps its place and says so.
    missing = visual_html(f"<p>{image('gone')}</p>")
    assert "data-gone" in missing and " src=" not in missing
    in_use = post(browser, DELETE, {"file_id": str(row.pk)})
    assert in_use.status_code == 409


def test_a_saved_text_refuses_an_image_that_is_gone(auth_service, google, media):
    """The refusal names the image and says what to do."""
    store = auth_service.store
    _campaign, catalog = draft(store)
    browser, _ = signed_in()
    refused, _accepted = save_page(
        store, browser, catalog, f"<p>{image('parish-picnic')}</p>"
    )
    assert refused.status_code == 400
    assert (
        "The image parish-picnic is no longer in Hosted files. Choose another "
        "image, or remove it." in refused.content.decode()
    )


def test_a_family_code_in_a_description_alone_is_refused(auth_service, google, media):
    """No reader sees it beside the picture, so an invitation would lack it."""
    browser, _ = signed_in()
    uploaded(browser, "Picnic.jpg", samples.image("JPEG", (800, 400)))
    tag = image("picnic", alt="{{ family_code }}")
    form = ContentForm(
        {
            "base_digest": "a" * 64,
            "subject": "Hello",
            "html": f'<p><a href="{{{{ family_url }}}}">Begin</a>{tag}</p>',
            "generate_text": "on",
        },
        kind="email",
        slot="initial",
    )
    assert not form.is_valid()
    assert form.errors["html"] == [
        "An image's description can't hold {{ family_code }}. Put it in the text, "
        "where every reader sees it."
    ]


def test_a_preview_whose_images_can_t_be_read_is_refused_in_words(
    auth_service, google, media, monkeypatch
):
    """A database fault while the images are read gets the closed answer too."""
    browser, _ = signed_in()

    def fail(_html):
        raise DatabaseError("no")

    monkeypatch.setattr(content_views, "visual_html", fail)
    assert post(browser, PREVIEW, {"html": "<p>Hi</p>"}).status_code == 503


def test_an_email_is_sent_with_the_picture_and_its_description(
    auth_service, google, media
):
    """What an email really sends: the absolute link at the width of the
    email's text, accepted by the delivery check and fitted to a phone by the
    layout, and the description in the plain text."""
    browser, _ = signed_in()
    row = uploaded(browser, "Picnic.jpg", samples.image("JPEG", (800, 400)))
    html = f"<p>Hi</p><p>{image('picnic', alt='Lunch &amp; games')}</p>"
    stored = prepare_content(html)
    files = links_for(ORIGIN, stored.html, stored.text)
    message = FamilyDeliveryMail(
        uuid4(),
        "sender@example.org",
        "office@example.org",
        ("family@example.org",),
        "Campaign",
        render_template(stored.html, {}, html=True, files=files),
        render_template(stored.text, {}, files=files),
        banner_origin=ORIGIN,
    ).message()
    plain = message.get_body(("plain",)).get_content()
    body = message.get_body(("html",)).get_content()
    assert "[Image: Lunch & games]" in plain
    assert f'src="{ORIGIN}/files/{row.token}"' in body
    assert 'width="534"' in body and "max-width:100%" in body
    assert "{{" not in body + plain


def test_an_email_is_sent_with_the_editor_s_links(auth_service, google, media):
    """A file's and the parish's own addresses are filled in, in both copies;
    a linked image stays a link, and a link alone in its paragraph is not the
    green button."""
    browser, _ = signed_in()
    guide = uploaded(browser, "Guide.pdf", samples.pdf())
    uploaded(browser, "Picnic.jpg", samples.image("JPEG", (800, 400)))
    html = (
        '<p><a href="{{ file.guide }}" rel="noopener noreferrer">The guide</a></p>'
        '<p><a href="{{ online_giving_url }}" rel="noopener noreferrer">'
        f'<strong>Give</strong></a></p><p><a href="https://example.org" '
        f'rel="noopener noreferrer">{image("picnic", alt="Sign up")}</a></p>'
    )
    stored = prepare_content(html)
    assert stored.html == html
    files = links_for(ORIGIN, stored.html, stored.text)
    values = {"online_giving_url": "https://give.example.org/?a=1&b=2"}
    message = FamilyDeliveryMail(
        uuid4(),
        "sender@example.org",
        "office@example.org",
        ("family@example.org",),
        "Campaign",
        render_template(stored.html, values, html=True, files=files),
        render_template(stored.text, values, files=files),
        banner_origin=ORIGIN,
    ).message()
    plain = message.get_body(("plain",)).get_content()
    body = message.get_body(("html",)).get_content()
    assert plain.split("\n\n") == [
        f"The guide: {ORIGIN}/files/{guide.token}",
        "Give: https://give.example.org/?a=1&b=2",
        "[Image: Sign up]: https://example.org\n",
    ]
    assert f'href="{ORIGIN}/files/{guide.token}"' in body
    assert 'href="https://give.example.org/?a=1&amp;b=2"' in body
    assert "border-collapse:separate" not in body
