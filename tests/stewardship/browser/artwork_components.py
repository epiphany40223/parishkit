"""Campaign images (#248) reviewed and applied in the review dialog (#750).

The real Campaign images template is served at its real address, ``PAGE``,
and the answers its forms post for are served by the fixture server:

- ``PAGE`` lists the five slots, the welcome icon set, for a campaign
  without Financial stewardship: the Financial page icon's upload is
  unavailable with its reason (#563). Its forms post to ``PAGE`` (Remove
  this image and the dialog's Apply) and its slots are redrawn from
  ``SETTLED`` once a change is applied;
- an upload's POST to ``UPLOAD`` (the banner's upload address) answers, as
  the view does, with the review dialog's fragment of the staged banner;
- ``REFUSED_UPLOAD`` (the member icon's upload address) answers 400 with the
  page again, the slot's field error and its summary;
- ``REFUSED_IMAGE`` (the welcome icon's upload address) answers 400 the same
  way with the real refusal of a file that is not a usable image, the
  longest common refusal a slot's status line shows;
- a test answers Remove this image's Review with ``REMOVAL``, the review
  dialog's fragment of removing the welcome icon (``PAGE`` takes both that
  Review and Apply, which the fixture server cannot tell apart);
- Apply's POST to ``PAGE`` answers with a redirect to ``APPLIED``, the
  change's status, Applied; ``SETTLED`` is the page with the banner set too.

``STEP`` is Campaign images as the campaign wizard draws it, saving
directly (#1404 PR 4c): no Upload and review, and the action row's Save and
continue stages each chosen image at its slot's upload address (the answers
above) before it posts the save to ``PAGE``, answered as Apply is. Its
slots are redrawn from ``STEP_SETTLED`` (the wizard's page with the
welcome icon removed) once a removal is applied.

``SMALL_ICON`` is ``PAGE`` with a 64-pixel welcome icon, smaller than the
Family pages draw a page icon, so its preview's width can be checked
against theirs (#3001).

``EMPTY`` is ``PAGE`` with no image in any slot, as a new campaign starts
(#3425); an upload applied there redraws its slots from ``BANNER_SET``, with
the banner alone.

``HELP_PAGE`` is ``PAGE`` with its Help control, which opens the
campaign-images topic (#3196: no About panel).
"""

from types import SimpleNamespace as Value
from uuid import UUID

from django import forms
from django.core.files.uploadedfile import SimpleUploadedFile
from django.template.loader import render_to_string

from parishkit.stewardship.accounts import campaign_wizard
from parishkit.stewardship.accounts.admin_editing import summary_errors
from parishkit.stewardship.accounts.artwork_views import (
    NOT_STATIC_IMAGE,
    SLOT_LABELS,
    UNAVAILABLE,
    ArtworkForm,
    name_unavailable,
)
from parishkit.stewardship.campaigns.configuration import ARTWORK_SLOTS
from parishkit.stewardship.help import rendering

PAGE = "/admin/campaign/images/"
BUNDLE = UUID("75000000-0000-4000-8000-0000000000b1")
REQUEST = UUID("75000000-0000-4000-8000-0000000000c1")
UPLOAD = f"{PAGE}banner/"
REFUSED_UPLOAD = f"{PAGE}member/"
REFUSED_IMAGE = f"{PAGE}welcome/"
REMOVAL = "/artwork-removal-review"
APPLIED = "/artwork-applied"
SETTLED = "/artwork-settled"
# Campaign images as a Campaign setup step (#1404), with its action row.
STEP = "/artwork-step"
STEP_SETTLED = "/artwork-step-settled"
SMALL_ICON = "/artwork-small-icon"
EMPTY = "/artwork-no-images"
BANNER_SET = "/artwork-banner-set"
HELP_PAGE = "/page-help/artwork-settings"
# The answers the fixture server gives the page's POSTs; the upload's and
# the refused upload's are added by ``components``.
POSTS = {PAGE: (303, APPLIED, "")}


def _asset(label, width, height, number):
    """A normalized image as the page reads it."""
    return Value(pk=UUID(int=number), label=label, width=width, height=height)


def components(context, admin):
    """Every page above, keyed by the exact path it is fetched at."""
    welcome = _asset("section", 256, 256, 1)
    banner = _asset("banner", 1024, 217, 2)
    campaign = Value(pk=UUID(int=86), active_configuration=Value(name="Annual"))
    applied = Value(state="applied", request_id=REQUEST, failure_code="")
    steps = [
        {"label": label, "state": "current" if index == 0 else "upcoming"}
        for index, label in enumerate(("Make changes", "Review", "Apply"))
    ]

    def page(current, forms=None, wizard=None, refresh=SETTLED, chrome=admin):
        """Campaign images with ``current`` ({slot: asset}) set, in the Admin
        ``chrome``; ``forms`` holds a refused upload's bound form;
        ``refresh`` is where its slots are redrawn from."""
        forms = forms or {}

        def form(slot):
            """The slot's upload form; the Financial one named as unavailable."""
            drawn = forms.get(slot) or ArtworkForm(
                initial={"base_digest": "a" * 64}, auto_id=f"id_{slot}_%s"
            )
            return name_unavailable(drawn, slot) if slot == "financial" else drawn

        slots = [
            {
                "slot": slot,
                "label": SLOT_LABELS[slot],
                "asset": current.get(slot),
                "unavailable": UNAVAILABLE[slot] if slot == "financial" else None,
                "form": form(slot),
            }
            for slot in ARTWORK_SLOTS
        ]
        refused = next(iter(forms.values()), None)
        return render_to_string(
            "stewardship/artwork-settings.html",
            context
            | {
                "admin_chrome": chrome
                | {"flow_steps": steps, "campaign_wizard": wizard},
                "campaign": campaign,
                "slots": slots,
                "base_digest": "a" * 64,
                "page_url": PAGE,
                "refresh_url": refresh,
                "errors": summary_errors(refused) if refused is not None else [],
            },
        )

    def review(slot, asset):
        """The review dialog's fragment of ``slot`` taking ``asset`` (or
        losing its image, with None)."""
        return render_to_string(
            "stewardship/artwork-review.html",
            {
                "review": {
                    "removing": asset is None,
                    "slot": slot,
                    "bundle": BUNDLE,
                    "asset": asset,
                    "label": SLOT_LABELS[slot],
                    "preview": "synthetic-signed-intent",
                }
            },
        )

    def step():
        """Campaign images' stepper as the wizard draws it, saving directly."""
        return campaign_wizard.build(
            False, "images", done={"settings"}, mail_test_url=None, direct=True
        )

    refused = ArtworkForm(
        data={"base_digest": "a" * 64}, files={}, auto_id="id_member_%s"
    )
    refused.is_valid()
    POSTS[UPLOAD] = (200, None, review("banner", banner))
    POSTS[REFUSED_UPLOAD] = (400, None, page({"welcome": welcome}, {"member": refused}))
    # A file that reads as no usable image, refused at its field as the view
    # refuses it.
    unusable = ArtworkForm(
        data={"base_digest": "a" * 64},
        files={"image": SimpleUploadedFile("notes.png", b"not an image")},
        auto_id="id_welcome_%s",
    )
    unusable.is_valid()
    unusable.add_error(
        "image",
        forms.ValidationError(NOT_STATIC_IMAGE["section"], code="unsupported_image"),
    )
    POSTS[REFUSED_IMAGE] = (
        400,
        None,
        page({"welcome": welcome}, {"welcome": unusable}),
    )
    return {
        PAGE: ("text/html", page({"welcome": welcome})),
        HELP_PAGE: (
            "text/html",
            page(
                {"welcome": welcome},
                chrome=admin | {"page_help": rendering.topic_url("campaign-images")},
            ),
        ),
        STEP: (
            "text/html",
            page({"welcome": welcome}, wizard=step(), refresh=STEP_SETTLED),
        ),
        STEP_SETTLED: ("text/html", page({}, wizard=step(), refresh=STEP_SETTLED)),
        REMOVAL: ("text/html", review("welcome", None)),
        APPLIED: (
            "text/html",
            render_to_string(
                "stewardship/configuration-request.html",
                context | {"admin_chrome": admin, "receipt": applied},
            ),
        ),
        SETTLED: ("text/html", page({"welcome": welcome, "banner": banner})),
        EMPTY: ("text/html", page({}, refresh=BANNER_SET)),
        BANNER_SET: ("text/html", page({"banner": banner}, refresh=BANNER_SET)),
        SMALL_ICON: ("text/html", page({"welcome": _asset("section", 64, 64, 3)})),
    }
