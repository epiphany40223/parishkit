"""A Django test client that submits setup wizard steps as a browser does."""

import re

from django.test import Client

# A setup step's own address, as the wizard routes it.
STEP = re.compile(r"^/setup/(provider|administrator|escrow|timezone|finish)/$")
REVISION = re.compile(r'name="revision" value="([^"]*)"')


def revision_on(response) -> str | None:
    """The step revision a rendered step page carries, if it is one."""
    found = REVISION.search(response.content.decode())
    return found.group(1) if found else None


class WizardClient(Client):
    """A test client whose step POSTs carry the step's revision.

    A browser posts a step from the page it loaded, so its form carries
    that page's revision (UI-R-004). Unless a test sends its own
    ``revision``, this opens the step first and sends the one it shows, as
    a browser would. A step that cannot open (no claim, or an earlier step
    not done) shows none, and the POST goes without one, to be redirected.
    """

    def post(self, path, data=None, *args, **kwargs):
        """POST ``data``, adding the step's current revision when missing."""
        if STEP.match(path) and "revision" not in (data or {}):
            page = self.get(path)
            found = revision_on(page) if page.status_code == 200 else None
            if found is not None:
                data = {**(data or {}), "revision": found}
        return super().post(path, data, *args, **kwargs)
