"""The address of an Admin page's Help control (UI-R-009, "Page help links").

The control opens the page topic that names the page, so its address comes
from the page registry (``admin_navigation``) and the topics, never from a
page's own template: a page cannot point at another page's topic.
``admin_context.portal_chrome`` gives each page its address, and the Admin
bases draw the control and the panel (the ``page_help`` template tag).
"""

from parishkit.stewardship.accounts import admin_navigation as navigation
from parishkit.stewardship.accounts.policy import role_level

from .access import sees
from .rendering import topic_url
from .topics import ARGUMENTS, PageRef, load_topics, page_topics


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


def page_help(principal, match):
    """The address the Help control of the page ``match`` opens, or None.

    It comes from the page registry and the topics, never from the page's
    template (UI-R-009, "Page help links"): the topic that names the page,
    at the page's own section if its ``pages`` entry names one and
    ``principal`` reads that section, else at its top. None when the page
    has no topic or ``principal`` does not read it (help is role-filtered).
    """
    found = page_topics().get(page_ref(match))
    if found is None:
        return None
    slug, anchor = found
    topic = load_topics()[slug]
    if not sees(principal, topic):
        return None
    if anchor and role_level(principal.roles) not in topic.anchors[anchor]:
        anchor = None
    return topic_url(slug, anchor)
