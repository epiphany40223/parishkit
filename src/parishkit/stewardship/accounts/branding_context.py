"""Public parish chrome references only selected normalized media, never staging."""

import functools
from contextvars import ContextVar

from django.conf import settings
from django.db import DatabaseError
from django.db.models import Subquery
from django.urls import reverse
from django.utils.translation import gettext as _

from parishkit.config import ConfigError
from parishkit.parishsoft import DEFAULT_API_BASE_URL
from parishkit.stewardship.deployment import (
    DeploymentProfile,
    recorded_parishsoft_base_url,
)
from parishkit.stewardship.web import dates, design_tokens, first_times

from .authentication import runtime
from .branding_models import BrandingAsset
from .configuration_installation import coherent_configuration
from .limiting import LimiterUnavailable

# The header draws the menu logo within this many CSS pixels (width,
# height): 4rem tall, the height the header reserves for it (#638), and up
# to 4 times as wide for a wordmark (#1062). The stored menu file is up to
# twice this, so it stays sharp on a high-density screen.
HEADER_LOGO = (256, 64)

# The request's branding lookup (``parish_branding``'s values), lent by
# ``DateFormatMiddleware`` for a page rendered without the request: an Admin
# sign-in refusal (``web.security.login_denial``, #3153). Lazy, so a request
# that draws no such page reads nothing for it.
_request_branding = ContextVar("stewardship_request_branding", default=None)


def header_logo_size(width, height):
    """The menu logo's drawn size in the header, from its stored size.

    The file is fitted within ``HEADER_LOGO`` and never enlarged, keeping
    its shape. The header gives the image these as its width and height, so
    the browser reserves the logo's whole box before the file arrives and
    the parish name beside it never moves (no layout shift); CSS may still
    narrow it on a small screen, keeping the same shape.
    """
    scale = min(1, HEADER_LOGO[0] / width, HEADER_LOGO[1] / height)
    return max(1, round(width * scale)), max(1, round(height * scale))


def branding_for(parish):
    """Render one owner's pinned Parish projection, never silently the latest logo.

    ``menu_width`` and ``menu_height`` are the menu logo's drawn size in the
    header (``header_logo_size``), present with ``menu``.
    """
    if parish is None:
        return {}
    found = {
        pk: (width, height)
        for pk, width, height in BrandingAsset.objects.filter(
            pk__in=[parish.menu_logo_id, parish.favicon_id], bundle__state="ready"
        ).values_list("pk", "width", "height")
    }
    branding = {
        "name": parish.name,
        "menu": None,
        "favicon": reverse("public:branding_asset", args=[parish.favicon_id])
        if parish.favicon_id in found
        else None,
    }
    if parish.menu_logo_id in found:
        width, height = header_logo_size(*found[parish.menu_logo_id])
        branding |= {
            "menu": reverse("public:branding_asset", args=[parish.menu_logo_id]),
            "menu_width": width,
            "menu_height": height,
        }
    return branding


def campaign_artwork(values, *, origin=""):
    """The campaign's selected, ready artwork images (#248), keyed by slot.

    ``values`` are a campaign configuration's values; unset slots are absent.
    """
    return artwork_images(values.get("artwork", {}).get("images", {}), origin=origin)


def banner_for_email(values, slot, *, origin):
    """The campaign banner for one Family email, unless that email hides it."""
    if slot in values.get("artwork", {}).get("hide_banner", []):
        return None
    return campaign_artwork(values, origin=origin).get("banner")


def artwork_images(references, *, origin=""):
    """Resolve ``{slot: asset id}`` to ``{slot: {"url", "width", "height"}}``.

    Unset or unavailable slots are absent, so callers render nothing there.
    Pass ``origin`` for absolute URLs (emails).
    """
    # Read only the columns mail dispatch may SELECT (family_dispatch_grants):
    # dispatch re-renders each message and resolves the banner itself.
    assets = {
        str(pk): (width, height)
        for pk, width, height in BrandingAsset.objects.filter(
            pk__in=list(references.values()), bundle__state="ready"
        ).values_list("pk", "width", "height")
    }
    return {
        slot: {
            "url": origin + reverse("public:branding_asset", args=[reference]),
            "width": assets[str(reference)][0],
            "height": assets[str(reference)][1],
        }
        for slot, reference in references.items()
        if str(reference) in assets
    }


def display_parish(request):
    """The request's active Parish projection, or None on bootstrap/error pages.

    The lookup is cached on the request so branding, the date format, the
    palette and any owning view share one configuration read per request. A
    failed one is remembered too, so a page drawn in an outage tries once.
    """
    try:
        service = runtime()
        if not service.configured():
            return None
        # An owning view may lend its already verified projection for this
        # render only. Never consume this presentation hint for authorization.
        root = getattr(request, "_stewardship_display_configuration", None)
        if root is None:
            if getattr(request, "_stewardship_display_failed", False):
                return None
            root = coherent_configuration(service.store)
            request._stewardship_display_configuration = root
        if root.restore_review_required:
            return None
        return getattr(root.active_configuration, "parish", None)
    except (ConfigError, DatabaseError, LimiterUnavailable, OSError):
        request._stewardship_display_failed = True
        return None


def parish_branding(request):
    """Keep unavailable/bootstrap/error pages functional without inventing logo URLs."""
    parish = display_parish(request)
    if parish is None:
        return {}
    try:
        return {"parish_branding": branding_for(parish)}
    except (DatabaseError, OSError):
        return {}


def link_preview(request):
    """What a chat or a social site shows for a link to ``/`` (#4404), or None.

    The names of the campaign and the parish, and one description, the same
    before, during and after the campaign: a site keeps a preview for long, so
    a post made before the opening must not go on saying "not opened yet".
    They come from the configuration alone, never from what the request holds,
    so no preview can have a Family's name or code or an address with a token.
    The template escapes them. It reads the configuration that the header's
    ``display_parish`` keeps on the request, not once more. Without a parish or
    a campaign, or when they can't be read, there is no preview.
    """
    parish = display_parish(request)
    if parish is None:
        return None
    try:
        campaign = request._stewardship_display_configuration.current_campaign
        if campaign is None:
            return None
        names = (campaign.active_configuration.name, parish.name)
    except DatabaseError:
        return None
    return {
        "title": " – ".join(name for name in names if name),
        "site_name": parish.name,
        "description": _(
            "Registered households: open your form with the Family code from your "
            "invitation email or letter."
        ),
    }


def request_branding():
    """The current request's parish name and logo, or ``{}`` without one.

    For a page that renders without the request, so no context processor
    runs (an Admin sign-in refusal, #3153). It is ``parish_branding``'s
    lookup, whose configuration read is cached on the request, and it gives
    ``{}`` outside a request, before setup has saved a parish, during a
    restore review, or when the settings cannot be read, so such a page
    still opens, unbranded.
    """
    lookup = _request_branding.get()
    return {} if lookup is None else lookup()


def date_format(request):
    """Feed ``<body data-date-format>`` so date-format-v1.js matches the server."""
    return {"date_format": dates.current()}


def local_environment(request):
    """Flag the LOCAL deployment (#476) so base.html shows its standing banner.

    The banner tells a developer, on every Admin and Family page, that this is
    the local laptop environment, and whether it reads the synthetic parish
    from the fake ParishSoft or real data from the real API (#1399; see
    ``local_banner``). The flag is set only
    when the running profile is LOCAL (never for development, test or
    production), and emails are untouched, so what the mail catcher shows is
    exactly what a Family would receive. ``configure_web`` records the
    profile; a process without it (tests, management commands) shows nothing.

    ``google_sign_in`` is whether LOCAL holds a real Google OAuth client
    (#1399) rather than the sentinel ``up`` installs; with it, the sign-in
    page and the fresh-authentication prompt offer Google beside the test
    sign-in. Other profiles get neither flag, so their pages are unchanged.
    """
    value = getattr(settings, "STEWARDSHIP_DEPLOYMENT_PROFILE", None)
    if value is not None and DeploymentProfile(value) is DeploymentProfile.LOCAL:
        return local_banner()
    return {}


def local_banner():
    """The LOCAL flags: always ``local_environment``, ``local_real_parishsoft``
    when this deployment reads the real API, and ``google_sign_in`` when it
    holds a real Google OAuth client (#1399).

    Called only for a LOCAL process. A misrecorded choice shows the default
    (fake) wording; such a process cannot read ParishSoft at all.
    """
    try:
        real = recorded_parishsoft_base_url() == DEFAULT_API_BASE_URL
    except ConfigError:
        real = False
    return {
        "local_environment": True,
        "local_real_parishsoft": real,
        "google_sign_in": getattr(settings, "STEWARDSHIP_GOOGLE_SIGN_IN", False),
    }


def active_date_format():
    """The active configuration's parish date format, for request-less workers."""
    return _active_parish_value("date_format")


def _active_parish_value(name):
    """One of the active configuration's parish values, None when it is unset.

    Reads the canonical document's value directly: every consumer role may
    read configuration versions, while some may not read the Parish row.
    """
    from .configuration_models import AppliedConfigurationVersion
    from .runtime_models import SystemConfiguration

    return (
        AppliedConfigurationVersion.objects.filter(
            pk=Subquery(
                SystemConfiguration.objects.values("active_configuration_id")[:1]
            )
        )
        .values_list(
            f"canonical_document__sections__parish__0__values__{name}", flat=True
        )
        .first()
    )


def request_palette(request):
    """The code of the request's parish's palette (#3012); None is teal, as
    when no parish has been set up or its settings can't be read."""
    parish = display_parish(request)
    return None if parish is None else parish.configuration.palette


def active_palette():
    """The active configuration's palette code, for request-less workers."""
    return _active_parish_value("palette")


class DateFormatMiddleware:
    """Lend the request's parish date format to every server-side formatter,
    its time zone to a printed spreadsheet's footer (#4239), its palette to
    every page's sheets and everything drawn on the server (#3012), and its
    branding to a page drawn without the request (``request_branding``). A
    page the browser opens gets readable first texts for its times
    (``web.first_times``, #3840).

    All are lazy, so requests that never format a date or draw such a page
    (JSON, static redirects) never read the configuration for them.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # The parish the page was drawn for, kept when the page asks for the
        # date format, as every streamed page does: its first times then need
        # no read of their own, which its read guard would have to carry
        # (#3994). A page drawn inside ``dates.using`` (a report email's saved
        # copy) never asks here, so its parish is looked up afterwards.
        drawn = None

        def resolve():
            nonlocal drawn
            drawn = display_parish(request)
            return None if drawn is None else drawn.date_format

        def branding():
            return parish_branding(request).get("parish_branding") or {}

        def zone():
            return getattr(display_parish(request), "timezone", None)

        token = dates.use(resolve)
        zoned = dates.use_zone(zone)
        # Asked once, so one page never mixes two palettes.
        palette = design_tokens.use_palette(
            functools.cache(lambda: request_palette(request))
        )
        lent = _request_branding.set(branding)
        try:
            return first_times.readable(
                request,
                self.get_response(request),
                lambda: drawn or display_parish(request),
            )
        finally:
            _request_branding.reset(lent)
            design_tokens.reset_palette(palette)
            dates.reset_zone(zoned)
            dates.reset(token)
