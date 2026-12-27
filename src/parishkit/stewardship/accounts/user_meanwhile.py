"""What other people's changes mean for one change of a user (#4002).

Two Administrators often add Ministry leaders at the same time, so New user,
Edit user, Delete and the leader import go on when the configuration changed
since their form was opened or their review was signed. What each of them does
rests on one thing that the person looked at, and that must be as it was:

- **a new user**: the address was no user's then, and has been nobody's since;
- **a changed or deleted user**: the same Name, role and Family pledges
  designation in every version since;
- **the leader import**: nothing but the users changed, since the campaign's
  settings say who counts as a leader; and each address as for a new user.

Every version since is looked at, not only the current one. So an old form never
brings back a user who was added and deleted meanwhile, nor raises one whose role
was taken away and given back: that is a new decision, made on a page that shows
the user as it is now. A version that is not known counts as a change.

This only says whether the change may go on. The caller then plans or records it
on the current configuration, where every guard holds as it does for any change:
the actor's own right, the last Administrator, one user per address.
"""

from dataclasses import dataclass

from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.web.refusals import (
    UserFacingMissing,
    UserFacingStale,
    stale_page,
)

from .admin_editing import same_but_users
from .policy_models import AddressRule
from .runtime_models import ConfigurationActivation

# Every field of a user (``users_schema``): one that isn't compared could be
# changed by somebody else without refusing an older page.
COMPARED = ("email", "name", "role", "pledges")


@dataclass(frozen=True)
class Since:
    """The versions applied from the one a form was opened at to the current one."""

    configurations: tuple
    current: object

    def address(self, email):
        """``taken`` when ``email`` is a user now, ``deleted`` when it was, or None."""
        found = set(self._rows(email=email).values_list("configuration", flat=True))
        if not found:
            return None
        return "taken" if self.current in found else "deleted"

    def user(self, identifier):
        """``missing`` when this user is gone, ``changed`` when it was, or None."""
        rows = list(
            self._rows(record_id=identifier).values_list("configuration", *COMPARED)
        )
        if self.current not in {row[0] for row in rows}:
            return "missing"
        same = len({row[1:] for row in rows}) == 1
        return None if same and len(rows) == len(self.configurations) else "changed"

    def _rows(self, **chosen):
        """The users of these versions that match ``chosen``."""
        return AddressRule.objects.filter(
            configuration__in=self.configurations, **chosen
        )


def since(digest, configuration):
    """``Since`` for the version ``digest``, or None when it was never applied.

    ``configuration`` is the runtime row; a version applied after it was read is
    left to the check under the work lock.
    """
    applied = dict(
        ConfigurationActivation.objects.filter(
            configuration__digest__in={
                str(digest),
                configuration.active_configuration.digest,
            }
        ).values_list("configuration__digest", "sequence")
    )
    first = applied.get(digest)
    last = applied.get(configuration.active_configuration.digest)
    if first is None or last is None or first > last:
        return None
    versions = ConfigurationActivation.objects.filter(
        sequence__range=(first, last)
    ).values_list("configuration", flat=True)
    return Since(tuple(versions), configuration.active_configuration.pk)


def missing():
    """An unknown user ID, such as one deleted meanwhile or an old link."""
    return UserFacingMissing(
        _("That user no longer exists."),
        fix=_("Return to Users to see the current list."),
        link=reverse("admin:users"),
        link_label=_("Users"),
    )


def _stale(message, fix):
    """A refusal logged as a stale page, in its own words."""
    return UserFacingStale(message, fix=fix, reason="stale_page")


def changed(*, deleting=False):
    """The user of an open Edit page, or of a row's Delete, was changed."""
    return _stale(
        _(
            "This user was changed in another tab or session after you opened "
            "this page."
        ),
        _(
            "Nothing was deleted. Reload the page to see the user as it is now, "
            "then delete it if that is still right."
        )
        if deleting
        else _(
            "Nothing was changed. Reloading the page discards what you typed. "
            "Reload it to see the user as it is now, then make your change again "
            "if it is still right."
        ),
    )


def added(state):
    """The address of a new user became one meanwhile, or was one and is deleted."""
    if state == "taken":
        return _stale(
            _("This address was added as a user after you opened this page."),
            _(
                "Nothing was changed. Look at that user on Users, and choose Edit "
                "there if the Name or role should be different."
            ),
        )
    return _stale(
        _("This address was a user, and was deleted after you opened this page."),
        _(
            "Nothing was changed. If the person should be a user after all, reload "
            "the page, which discards what you typed, and add them again."
        ),
    )


def imported():
    """The review of a leader import no longer says what it would do."""
    return _stale(
        _(
            "After this review, one of these leaders was added or deleted as a "
            "user, or other settings changed."
        ),
        _("Nothing was imported. Import again: the new review shows who is left."),
    )


def meanwhile(intent, configuration):
    """Why a reviewed change of users may not go on, or None (``record_intent``).

    ``intent`` is the signed review, which names the version it was made at and
    holds the change itself; ``configuration`` is the runtime row.
    """
    versions = since(intent["base"], configuration)
    if versions is None:
        return stale_page()
    importing = bool((intent["extra"] or {}).get("leader_import"))
    if importing and not same_but_users(intent["base"], configuration):
        return imported()
    for operation in intent["patch"]:
        if operation["operation"] == "add":
            state = versions.address(operation["values"]["email"])
            if state is not None:
                return imported() if importing else added(state)
            continue
        state = versions.user(operation["id"])
        if state is not None:
            return (
                missing()
                if state == "missing"
                else changed(deleting=operation["operation"] == "remove")
            )
    return None
