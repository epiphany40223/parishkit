"""What a Settings section declares (``Section``), and what sections share."""

from collections.abc import Callable
from dataclasses import dataclass, field

from django.urls import reverse

from parishkit.sync.accounts.models import AllowlistEntry

# What a change answers: its refusal (field to message, empty once saved)
# and the status line's words for a saved one.
Outcome = tuple[dict[str, str], str]


@dataclass(frozen=True, eq=False)
class Section:
    """One section of Settings: one page, one address, one Save.

    A section with nothing to save (Coming later) declares only its
    ``slug``, ``title``, ``page`` and ``context``.
    """

    slug: str  # its address (/settings/<slug>/) and URL name (settings-<slug>)
    title: str  # the section link's words
    page: str  # its page's template, which extends sync/settings.html
    # The settings it holds, by key; a CoreSettings field is its own key.
    keys: tuple[str, ...] = ()
    # The region its forms swap (UI-R-010): the element's id, and the
    # template of its content.
    region: str = ""
    template: str = ""
    # The version its forms carry (UI-R-004): a fingerprint of what the
    # section shows as saved, never of a secret.
    version: Callable[[], str] = str
    # Each posted field's element, which the error summary links to.
    field_ids: dict[str, str] = field(default_factory=dict)
    # The fields a refusal shows as submitted; never a secret (UI-R-017).
    shown: tuple[str, ...] = ()
    # What its templates need beside ``form``: context(request, form).
    context: Callable[..., dict] = lambda request, form: {}
    # Its page's own Save: save(posted, who) makes the change, audited with
    # ``who`` as the actor. None: the page's address takes no POST.
    save: Callable[..., Outcome] | None = None

    def __post_init__(self):
        """Refuse a section whose forms save without a version: ``str``'s
        empty one matches a form that carries none, so its save would
        overwrite another person's unseen (UI-R-004). A region means forms,
        row actions (Administrators') included."""
        if (self.save or self.region) and self.version is str:
            raise TypeError(f"Settings section {self.slug!r} saves: give it a version")

    @property
    def url(self) -> str:
        """The address of the section's page, and of its Save."""
        return reverse(f"sync:settings-{self.slug}")


def number_fields(fields, saved: dict[str, int], form: dict) -> list[dict]:
    """What ``settings_number.html`` needs for each (posted name, element id,
    label, help): its error, and its value as typed after a refusal, else as
    saved."""
    values = form["posted"] or saved
    return [
        {
            "name": name,
            "id": element,
            "label": label,
            "help": help_text,
            "value": values.get(name, ""),
            "error": form["errors"].get(name, ""),
        }
        for name, element, label, help_text in fields
    ]


def me(request) -> AllowlistEntry | None:
    """The signed-in administrator's entry, or ``None`` once a change ended
    their own session (their entry removed, or its binding reset)."""
    return AllowlistEntry.objects.filter(
        user_id=request.user.pk, user__isnull=False
    ).first()
