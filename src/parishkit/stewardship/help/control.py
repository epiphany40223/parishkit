"""The address of an Admin page's Help control (UI-R-009, "Page help links").

The control opens the page topic that names the page, so its address comes
from the page registry (``admin_navigation``) and the topics, never from a
page's own template: a page cannot point at another page's topic.
``admin_context.portal_chrome`` gives each page its address, and the Admin
bases draw the control and the panel (the ``page_help`` template tag).

The setup wizard and the Restore review stand outside the page registry, so
no topic names them in ``pages``; ``OUTSIDE`` gives their topics instead
(Stewardship's UI spec, "Retiring About this page"; #3196), and ``DURING``
the one topic the access gate lets an Administrator read while each of them
closes the rest of the portal.
"""

from types import MappingProxyType

from parishkit.stewardship.accounts import admin_navigation as navigation
from parishkit.stewardship.accounts import setup_wizard
from parishkit.stewardship.accounts.policy import role_level

from .access import sees
from .rendering import topic_url
from .topics import ARGUMENTS, PageRef, load_topics, page_topics

# Set up Stewardship, the setup wizard's topic, with a section for each step.
SETUP = "set-up-stewardship"
# Held emails, whose Restore review section is the Restore review's help.
HELD_EMAILS = "held-emails"


def _outside():
    """``{(route, argument): (topic, anchor)}`` for the pages outside the
    registry that have help.

    Each setup wizard step opens the setup topic at the section named for
    its key in the wizard's one ordered list (``setup_wizard.PAGES``), so a
    new step needs its section, which the topic tests check. The overview
    opens the topic at its top, and Finishing setup, which no step lists,
    at its own section.
    """
    found = {
        ("setup", None): (SETUP, None),
        ("setup_finishing", None): (SETUP, "finishing"),
    }
    for page in setup_wizard.PAGES:
        route = page.route.removeprefix(f"{navigation.NAMESPACE}:")
        argument = page.args[0] if page.args else None
        found[route, argument] = (SETUP, page.key.replace("_", "-"))
    found["maintenance", None] = (HELD_EMAILS, "restore-review")
    return MappingProxyType(found)


OUTSIDE = _outside()
# The topic the access gate admits an Administrator's GET of while the
# portal is closed for setup or a restore review (accounts/access_gate.py),
# so the Help control of the one page open then can open it; every other
# topic, and the help centre, stay closed until setup completes or the site
# is released. Topics hold no parish data.
DURING = MappingProxyType({"setup": SETUP, "maintenance": HELD_EMAILS})


def page_ref(match):
    """The page a resolved request is, as a topic names it; None if no page.

    A page that one address pattern serves several of (``topics.ARGUMENTS``)
    is told apart by its one argument.
    """
    if match is None or match.namespace != navigation.NAMESPACE:
        return None
    key = match.url_name
    if key not in navigation.PAGES:
        return None
    arguments = ARGUMENTS.get(key)
    if not arguments:
        return PageRef(key)
    argument = next(iter(match.kwargs.values()), None)
    return PageRef(key, argument) if argument in arguments else None


def outside_topic(match):
    """``(topic, anchor)`` of a page outside the registry, or None (``OUTSIDE``)."""
    if match is None or match.namespace != navigation.NAMESPACE:
        return None
    argument = next(iter(match.kwargs.values()), None)
    return OUTSIDE.get((match.url_name, argument))


def page_help(principal, match, closed=None):
    """The address the Help control of the page ``match`` opens, or None.

    It comes from the page registry and the topics, never from the page's
    template (UI-R-009, "Page help links"): the topic that names the page,
    or for the setup wizard and the Restore review the topic ``OUTSIDE``
    gives, at the page's own section if its entry names one and
    ``principal`` reads that section, else at its top. None when the page
    has no topic or ``principal`` does not read it (help is role-filtered).

    ``closed`` is "setup" or "maintenance" while the access gate closes the
    portal for either. Then only the topic the gate lets be read (``DURING``)
    is offered, so a refusal drawn for another page carries no Help control
    that could only be refused in turn.
    """
    found = page_topics().get(page_ref(match)) or outside_topic(match)
    if found is None or (closed and found[0] != DURING[closed]):
        return None
    slug, anchor = found
    topic = load_topics()[slug]
    if not sees(principal, topic):
        return None
    if anchor and role_level(principal.roles) not in topic.anchors[anchor]:
        anchor = None
    return topic_url(slug, anchor)
