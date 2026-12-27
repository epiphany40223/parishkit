"""Home's Next steps (NAV-18) and Getting started card (#2757), for ``home.html``."""

from django import template

from parishkit.stewardship.accounts import home_steps

register = template.Library()


@register.simple_tag(takes_context=True)
def home_next_steps(context):
    """Return ``home_steps.home`` for this render, or None; see that function.

    A tag rather than a view value because the steps follow the viewer's
    menu, which the chrome's context processor builds at render time.
    """
    return home_steps.home(context)


@register.simple_tag(takes_context=True)
def home_not_live(context):
    """Return ``home_steps.not_live`` for this render, or None (#4019)."""
    return home_steps.not_live(context)


@register.simple_tag(takes_context=True)
def home_getting_started(context):
    """Return ``home_steps.getting_started`` for the dashboard's campaign."""
    dashboard = context.get("dashboard") or {}
    return home_steps.getting_started(dashboard.get("campaign"))
