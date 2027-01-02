"""Two rooms at a made-up Google, and the calendar reservations module set up
for them (#2223), for every test that runs the module as a whole.

``Rooms`` stands on the small server of ``test_calendar_google``, with a list
of events for each calendar. It takes over the answers that it gets, as Google
does.
"""

import json

from parishkit.sync.core.models import CoreSettings
from parishkit.sync.modules import names
from parishkit.sync.modules.models import ModuleState
from parishkit.sync.modules.names import Found
from parishkit.sync.modules.references import Use
from parishkit.sync.secrets import credentials, slots

from .test_calendar_decide import ROOM
from .test_calendar_google import NOW, event
from .test_google_calendar import error

NAME = "calendar-reservations"
ACTOR = "admin@example.org"
HALL, LIBRARY = ROOM, "library@example.org"
CALLED = {HALL: "Parish Hall", LIBRARY: "Library"}


class Rooms:
    """What Google holds, by calendar, and what it was asked to change."""

    def __init__(self, server):
        self.server, self.held = server, {HALL: [], LIBRARY: []}
        self.before = server.reply
        server.reply = self.reply

    def reply(self, method, name, query, headers, body):
        """What Google says of one calendar. An answer changes its event."""
        if name == "token":
            return self.before(method, name, query, headers, body)
        if name == "users/me/calendarList":
            return 200, {"items": [{"id": i, "summary": CALLED[i]} for i in self.held]}
        calendar = name.split("/")[1]
        if calendar not in self.held:
            return error(404, "notFound")
        self.server.items = self.held[calendar]
        found = self.before(method, name, query, headers, body)
        if method == "PATCH" and found[0] == 200:
            (told,) = body["attendees"]
            one = next(e for e in self.held[calendar] if name.endswith(f"/{e['id']}"))
            own = next(a for a in one["attendees"] if a["email"] == calendar)
            own["responseStatus"] = told["responseStatus"]
            one["etag"] = one["etag"][:-1] + '+"'
        return found

    def book(self, calendar, name, clock="19:00-20:00", day="2027-03-04", **more):
        """Somebody invites a calendar to an event of theirs."""
        begins, ends = clock.split("-")
        begins, ends = (f"{day}T{at}:00-05:00" for at in (begins, ends))
        one = event(name, start=begins, end=ends, **more)
        for guest in one["attendees"]:
            guest["email"] = guest["email"].replace(ROOM, calendar)
        self.held[calendar].append(one)
        return one

    @property
    def answers(self):
        """Each answer that Google was sent, in order."""
        return [
            (
                name.split("/")[1],
                name.split("/")[3],
                body["attendees"][0]["responseStatus"],
            )
            for name, _, _, body in self.server.changes
        ]


def connected(server, credential):
    """Turn the module on, with this credential and what ``server`` holds."""
    CoreSettings.objects.update_or_create(
        pk=1, defaults={"timezone": "America/New_York"}
    )
    stored = json.loads(credential)
    fields = {"key_json": json.dumps(stored["key"]), "subject": stored["subject"]}
    name, wrong = credentials.save(
        "google_service_account", fields, label="Google", actor=ACTOR
    )
    assert wrong == {}
    ModuleState.objects.update_or_create(module=NAME, defaults={"enabled": True})
    slots.bind(NAME, "google", name, actor=ACTOR)
    names.register({Use("calendar", calendar) for calendar in CALLED})
    names.saw(
        "calendar",
        {calendar: Found(title) for calendar, title in CALLED.items()},
        asked=NOW.replace(year=2026),
        complete=False,
    )
    return Rooms(server)


def settings_of(*calendars, domains=("example.org",), most=25):
    """The module's settings, with these calendars, or both."""
    calendars = calendars or (HALL, LIBRARY)
    return {
        "domains": list(domains),
        "most_declines": most,
        "calendars": [
            {"id": one.split("@")[0], "calendar": one, "conflicts": True}
            if isinstance(one, str)
            else one
            for one in calendars
        ],
    }
