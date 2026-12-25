"""Source-backed Family sessions for the real baseline/response owner tests."""

from contextlib import contextmanager
from dataclasses import dataclass, replace
from uuid import UUID, uuid4

import pytest
from django.test import Client

from parishkit.stewardship.accounts.family_authentication import FamilyRuntime
from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.responses.models import Submission
from parishkit.stewardship.source.models import SourceCurrent, SourceMutationLease

from ..campaign_factory import campaign as campaign_record
from ..census_factory import address
from ..source_samples import source
from .campaign_builders import add_draft, campaign_clock, change
from .campaign_builders import change as change_configuration
from .credential_builders import family_code, keys, rehearse
from .role_grants import web_login
from .source_builders import prepare, promote


@dataclass
class ResponseHarness:
    """A real source promotion and authenticated request; no operational credentials."""

    campaign: object
    rings: object
    service: FamilyRuntime
    snapshot: object
    client: object
    request: object
    code: str


def response_source():
    """A valid no-change census fixture, without the corpus test's bad email."""
    data = source()
    data.members[3]["emailAddress"] = "valid@example.org"
    data.members[3].update(sex="Unspecified", language="English")
    return data


@pytest.fixture
def live_response_service(response_service):
    """Activate through real rehearsal cleanup and token/lifecycle services."""
    return activate_response_service(response_service)


def schedule_production(campaign):
    """Activate the draft before its start, so Production waits for the date."""
    from parishkit.stewardship.campaigns.lifecycle import Action
    from parishkit.stewardship.campaigns.rehearsals import (
        cleanup_rehearsal,
        invalidate_rehearsal,
    )

    from .campaign_builders import command

    epoch = invalidate_rehearsal(campaign_id=campaign.pk, admit=lambda *args: True)
    while cleanup_rehearsal(epoch):
        pass
    command(campaign, uuid4(), Action.ACTIVATE)
    campaign.refresh_from_db()
    assert campaign.state == "scheduled"


def activate_response_service(harness):
    """Activate a prepared synthetic campaign through its actual lifecycle owner."""
    from parishkit.stewardship.campaigns.lifecycle import Action
    from parishkit.stewardship.campaigns.rehearsals import (
        cleanup_rehearsal,
        invalidate_rehearsal,
    )
    from parishkit.stewardship.responses.models import SubmissionReceiptOccurrence

    from .campaign_builders import command
    from .cleanup_builders import queued, run

    if SubmissionReceiptOccurrence.objects.filter(
        submission__campaign=harness.campaign, outbox__isnull=False
    ).exists():
        from parishkit.stewardship.campaigns.cleanup_requests import (
            request_cancellation,
        )
        from parishkit.stewardship.campaigns.production_models import (
            ProductionTransitionRequest,
        )

        cleanup = queued(harness)
        assert run(cleanup)
        completed = ProductionTransitionRequest.objects.get(pk=cleanup.request_id)
        # This fixture owns only cleanup plus the separate lifecycle seam, not
        # the later Admin go-live workflow. Close the completed request through
        # its real cancellation owner before requesting independent activation.
        assert (
            request_cancellation(
                request_id=completed.pk,
                command_id=uuid4(),
                expected_version=completed.version,
                actor_id=uuid4(),
                correlation_id=uuid4(),
                admit=lambda *args: True,
            ).state
            == "cancelled"
        )
    else:
        epoch = invalidate_rehearsal(
            campaign_id=harness.campaign.pk, admit=lambda *args: True
        )
        while cleanup_rehearsal(epoch):
            pass
    command(harness.campaign, uuid4(), Action.ACTIVATE)
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    code = family_code(harness.rings, family)
    client, response = login(code)
    assert response.status_code == 302
    harness.campaign.refresh_from_db()
    return replace(harness, code=code, client=client, request=response.wsgi_request)


@pytest.fixture
def response_service(auth_service, settings, request):
    """Promote coherent eligibility before opening the rehearsal.

    A test may parametrize this fixture indirectly with a campaign Families
    rule (#1393): the campaign is created with it and its source is loaded
    under it. Without one, the campaign has the legacy rule, as always.
    """
    rule = getattr(request, "param", None)
    SourceMutationLease.objects.get_or_create(singleton=True)
    SourceCurrent.objects.get_or_create(singleton=True)
    _, row, _ = add_draft(
        auth_service.store,
        auth_service.store.active(),
        uuid4(),
        None if rule is None else campaign_record(campaign_families=rule),
    )
    campaign = Campaign.objects.get(pk=UUID(row["id"]))
    if not any(
        item["values"]["kind"] == "email"
        for item in auth_service.store.active().document()["sections"]["integrations"]
    ):
        result = change(
            auth_service.store,
            auth_service.store.active(),
            uuid4(),
            [
                {
                    "operation": "add",
                    "section": "integrations",
                    "id": str(uuid4()),
                    "values": {
                        "kind": "email",
                        "settings": {
                            "sender": "sender@example.org",
                            "reply_to": "reply@example.org",
                        },
                        "credential_fingerprint": None,
                    },
                }
            ],
        )
        assert result.state == "applied"
        campaign.refresh_from_db()
    rings = keys()
    snapshot, claim = prepare(response_source(), families=rule)
    snapshot = promote(snapshot, claim, campaign, rings)
    service = FamilyRuntime(
        auth_service.store, auth_service.limiter, rings.general, rings.mac, rings.public
    )
    settings.STEWARDSHIP_FAMILY_RUNTIME = service
    settings.STEWARDSHIP_PUBLIC_ORIGIN = "https://parish.example.org"
    with campaign_clock(campaign.active_configuration.starts_at):
        rehearse(campaign)
        # The fixture's session is DUID 1's; a test may add other Families.
        code = family_code(
            rings, FamilyCampaign.objects.get(campaign=campaign, family_duid=1)
        )
        client, response = login(code)
        assert response.status_code == 302
        yield ResponseHarness(
            campaign, rings, service, snapshot, client, response.wsgi_request, code
        )


@pytest.fixture
def earlier_submits(monkeypatch):
    """Accept the submit of a form drawn before the reviewed form (#1705).

    Since #3307 such a submit gets a fresh form instead. The census still has the
    rule those forms were judged by, for the responses stored by it, and its
    tests use this.
    """
    from parishkit.stewardship.responses import validation

    monkeypatch.setattr(validation, "outdated", lambda baseline: False)


@pytest.fixture
def earlier_rule(monkeypatch, earlier_submits):
    """Issue every form as one drawn before the reviewed Family form (#1705).

    A form open across the deploy of #1705's last slice, and a Testing form
    drawn before #3151's, records ``reviewed_view`` false and is judged by
    the census rule before the reviewed form (review pipeline spec, "Resubmission
    before the reviewed form"). Tests of that rule use this so their forms
    are drawn that way; everything else about issue and submit is the
    production path.
    """
    from parishkit.stewardship.responses import baselines

    monkeypatch.setattr(baselines, "_shown", lambda *args: (False, None))


@contextmanager
def form_asking_for_mailing():
    """Submits inside store the mailing address their answers post (#3274).

    The Family form once asked for one, and those answers and their changes
    are still kept and worked. Only where the stored mailing answer comes
    from differs inside: everything else about submit, and every database
    guard, is the production path. Answers that post none are unchanged.
    """
    from parishkit.stewardship.responses import submission
    from parishkit.stewardship.responses.census import validate_address

    validate, carried = submission.validate_answers, submission.carried_mailing
    posted = {}

    def validated(payload, *args, **rest):
        """Note the mailing answer posted, which today's form has not (#3285),
        and validate the others as ever."""
        family = dict(payload["family"])
        posted.clear()
        for name in ("mailing_address", "mailing_same_as_home"):
            if name in family:
                posted[name] = family.pop(name)
        return validate(payload | {"family": family}, *args, **rest)

    def given(validation, home):
        """The posted mailing address and "same as home"."""
        if "mailing_address" not in posted:
            return carried(validation, home)
        return {
            "mailing_address": validate_address(posted["mailing_address"]),
            "mailing_same_as_home": posted.get("mailing_same_as_home", False),
        }

    submission.validate_answers, submission.carried_mailing = validated, given
    try:
        yield
    finally:
        submission.validate_answers, submission.carried_mailing = validate, carried


@pytest.fixture
def mailing_asked():
    """A test whose answers were given while the form asked for a mailing
    address (``form_asking_for_mailing``)."""
    with form_asking_for_mailing():
        yield


def follow_up(store, actor, item, *, needed=True, done=False, note=""):
    """Bring an Additional information request to the follow-up flags given,
    as the worklist's decisions do (``decide_information``).

    From To review: Accept for follow-up needed, then Handled for done, or
    Ignore for neither; from To handle, Handled alone. The caller holds the
    web login. ``note`` goes on the last decision; returns its revision (None
    when nothing was left to decide).
    """
    from parishkit.stewardship.pipeline import Action, Stage
    from parishkit.stewardship.responses.information import (
        decide_information,
        information_stage,
        latest_revision,
    )

    item.refresh_from_db()
    stage = information_stage(item, latest_revision(item.pk)).stage
    steps = []
    if stage is Stage.TO_REVIEW:
        steps.append(Action.ACCEPT if needed else Action.IGNORE)
    if done:
        steps.append(Action.HANDLED)
    campaign = item.submission.campaign_id
    revision = None
    for number, action in enumerate(steps, 1):
        [revision] = decide_information(
            store,
            actor,
            campaign,
            action,
            {item.pk: item.version},
            note=note if number == len(steps) else "",
            request_key=uuid4(),
        )
        item.refresh_from_db()
    return revision


def login(code, client=None):
    """Exercise the rendered CSRF form and actual cookie namespace."""
    client = client or Client(enforce_csrf_checks=True)
    assert client.get("/").status_code == 200
    response = client.post(
        "/",
        {"code": code, "csrfmiddlewaretoken": client.cookies["pk_family_csrf"].value},
    )
    return client, response


def post(client, path, payload):
    """Use the real disjoint cookie and CSRF token, not a bypassed request."""
    return client.post(
        path,
        payload,
        content_type="application/json",
        HTTP_X_CSRFTOKEN=client.cookies["pk_family_csrf"].value,
    )


def load_form(harness):
    """The baseline request contains only entry consent, never response fields."""
    response = post(harness.client, "/family/form", {})
    assert response.status_code == 200, response.content
    return response.json()["form"]


def revisit(harness):
    """Use the still-valid campaign credential for a new authenticated session."""
    harness.client, result = login(harness.code)
    assert result.status_code == 302
    harness.request = result.wsgi_request
    return load_form(harness)


def answers_for(form):
    """Construct the complete declared aggregate exactly as the in-memory UI does."""
    return {
        "family": {
            field["name"]: field["value"] for field in form["household"]["fields"]
        }
        if form["household"]
        else {},
        "members": {
            member["id"]: member["request"]
            or {field["name"]: field["value"] for field in member["fields"]}
            for member in form["members"]
        },
        "proposed_members": {
            member["id"]: {field["name"]: field["value"] for field in member["fields"]}
            for member in form["proposed_members"]
        },
        "additional_information": form["additional_information"],
        "ministries": {
            group: {
                key: {
                    action: value
                    for action, value in entry.items()
                    if action != "current"
                }
                for key, entry in form["ministries"][group].items()
                if group == "proposed_members"
                or not next(
                    member["request"]
                    for member in form["members"]
                    if member["id"] == key
                )
            }
            for group in ("members", "proposed_members")
        }
        if form["ministries"] is not None
        else {},
        **(
            {"financial": form["financial"]["answers"]} if form.get("financial") else {}
        ),
    }


def ministry_source():
    """One current Ministry and one offered join, with deterministic labels."""
    data = response_source()
    data.ministry_types[9] = {"id": 9, "name": "Food pantry"}
    data.ministry_type_memberships[9] = {"membership": []}
    return data


def configure(harness, *, census=True, selected=(4, 9), patches=()):
    """Use actual journaled configuration application, never direct projections."""
    store = harness.service.store
    result = change_configuration(
        store,
        store.active(),
        uuid4(),
        [
            {
                "operation": "update",
                "section": "campaigns",
                "id": str(harness.campaign.pk),
                "values": {
                    "modules": ["census", "ministry"] if census else ["ministry"],
                    "ministry_duids": list(selected),
                },
            },
            *patches,
        ],
    )
    assert result.state == "applied"
    harness.campaign.refresh_from_db()


def start(harness, *, census=True):
    """Promote complete Ministry inputs, then admit a newly issued exact form."""
    snapshot, claim = prepare(ministry_source())
    harness.snapshot = promote(snapshot, claim, harness.campaign, harness.rings)
    configure(harness, census=census)
    return load_form(harness)


def respond(harness, form, answers):
    """A real CSRF-protected definitive submission ends its Family session."""
    result = post(
        harness.client,
        "/family/submit",
        {"baseline": form["baseline"], "answers": answers},
    )
    assert result.status_code == 200, result.content
    assert result.json()["accepted"]
    return Submission.objects.order_by("-family_version").first()


def submit_live(harness):
    """One response that renames Member 3, an automatic change, and gives the
    Family a new home address, a By-hand change (no verified address read)."""
    with web_login():
        form = load_form(harness)
        answers = answers_for(form)
        answers["members"]["3"]["first_name"] = "Requested"
        answers["family"]["home_address"] = address(line1="9 Census Way")
        return respond(harness, form, answers)
