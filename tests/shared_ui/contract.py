"""The shared shell's markup contract (#2627, UI-R-007; the UI conventions'
"The shell"), checked as text. The shared shell's own tests check its pages
and the spec's example with it, and each product checks its rendered pages,
so there is one checker and the copies cannot drift apart."""

from html.parser import HTMLParser


class Elements(HTMLParser):
    """Every start tag of a page, in order, with its attributes."""

    def __init__(self, html):
        super().__init__()
        self.found = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.found.append((tag, dict(attrs)))


def contract_problems(html):
    """List what in a page breaks the shell's markup contract (the spec's
    "The shell")."""
    elements = Elements(html).found
    problems = []
    ids = {attrs.get("id") for _, attrs in elements}
    for tag, attrs in elements:
        for name in attrs:
            if name == "style" or name.startswith("on"):
                problems.append(f"{tag}: {name} attribute (UI-S-001)")
    shells = [i for i, (_, attrs) in enumerate(elements) if "data-shell" in attrs]
    toggles = [attrs for _, attrs in elements if "data-nav-toggle" in attrs]
    skips = [i for i, (_, attrs) in enumerate(elements) if "data-skip-link" in attrs]
    if len(shells) != 1:
        return [*problems, "not one data-shell"]
    for attrs in toggles:
        if attrs.get("type") != "button" or attrs.get("aria-expanded") != "false":
            problems.append("the menu button is not a button with aria-expanded=false")
        if attrs.get("aria-controls") not in ids:
            problems.append("the menu button's aria-controls names nothing")
    if len(toggles) > 1:
        problems.append("more than one menu button")
    for at in skips:
        attrs = elements[at][1]
        if at > shells[0]:
            problems.append("the skip link is not before the shell")
        if "pk-skip-link" not in (attrs.get("class") or "").split():
            problems.append("the skip link has no pk-skip-link class")
        if (attrs.get("href") or "").removeprefix("#") not in ids:
            problems.append("the skip link leads nowhere")
    return problems
