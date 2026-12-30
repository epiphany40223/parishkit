"""The words the Users page and its alerts use for the three roles (#952).

Roles are levels: Ministry leader < Staff < Administrator, each including
everything below it (``users_schema.ROLE_LEVELS``). ``ROLE_LABELS`` lists
them highest first, the order every page and alert shows them in, and
``ROLE_HELP`` is each role's one plain-language line on New and Edit user.
"""

from django.utils.translation import gettext_lazy as _

ROLE_LABELS = {
    "administrator": _("Administrator"),
    "staff": _("Staff"),
    "ministry_leader": _("Ministry leader"),
}
ROLE_HELP = {
    "ministry_leader": _(
        "Signs in and sees only the Ministries they lead in ParishSoft."
    ),
    # Says that Staff see every household (#4330), not only every Ministry.
    "staff": _(
        "Sees every Family's contact details and answers, and reviews every "
        "Ministry's requests. A Family's pledge needs the box below."
    ),
    "administrator": _(
        "Everything Staff can do, and can see and change everything, including users."
    ),
}


# The Family pledges designation (#3018) on New and Edit user: the Staff
# checkbox's label and help, and what the same place says for the other
# roles, so it keeps one height whatever the role.
PLEDGES_LABEL = _("Can see individual Family pledges")
PLEDGES_HELP = _(
    "Needed to give out a Family's code or fill in its form by phone. Also "
    "shows each Family's pledge and the Pledges review work. All Staff see "
    "campaign totals."
)
PLEDGES_ALWAYS = _("Family pledges: always (Administrator)")
PLEDGES_NOT_OFFERED = _("Family pledges: not offered to Ministry leaders")
# How a review line words the designation (``user_changes.pledges_shown``).
PLEDGES_SHOWN = {True: _("Yes"), False: _("No"), "always": _("Always")}


def role_labels(roles):
    """Present roles in one fixed order rather than a set's arbitrary one."""
    return [ROLE_LABELS[role] for role in ROLE_LABELS if role in roles]
