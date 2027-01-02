"""The module's manifest and its settings.

It isn't in ``SYNC_MODULES`` yet: that comes with a later slice
(docs/specs/sync/google-groups/tasks.md).
"""

from collections.abc import Callable
from functools import partial
from typing import Annotated, Any, Literal, Self

from pydantic import (
    AfterValidator,
    Field,
    ModelWrapValidatorHandler,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_core import InitErrorDetails

from parishkit.parishsoft import is_plain_email_address
from parishkit.sync.modules import domains
from parishkit.sync.modules.manifest import Job, Manifest
from parishkit.sync.modules.references import (
    GoogleGroupRef,
    PSMemberWorkgroupRef,
    PSMinistryRef,
)
from parishkit.sync.modules.schema import ConfigModel, Record
from parishkit.sync.secrets.slots import Slot


def address(value: str) -> str:
    """One email address, in lower case."""
    value = value.strip().lower()
    if not is_plain_email_address(value):
        raise ValueError("Enter a whole email address, such as name@example.org.")
    return value


def role(value: str) -> str:
    """One role, as ParishSoft writes it."""
    value = value.strip()
    if not value:
        raise ValueError("Enter a role.")
    return value


def comparable_role(value: str) -> str:
    """The form in which two roles are compared: in any case, and without spaces
    around them. Else "chairperson" would be a role that nobody has, and a group
    of leaders would be emptied."""
    return value.strip().casefold()


def no_twins(what: str, comparable: Callable = lambda value: value) -> AfterValidator:
    """Refuse a list that has something twice, in the form it is compared in."""

    def once(values: list) -> list:
        """The list as it is."""
        if len(values) != len(set(map(comparable, values))):
            raise ValueError(f"The same {what} is listed twice.")
        return values

    return AfterValidator(once)


def some_ministry(values: list[int]) -> list[int]:
    """Refuse a source that names none: it would bring nobody, unnoticed."""
    if not values:
        raise ValueError("Choose at least one ministry.")
    return values


def some_role(values: list[str]) -> list[str]:
    """Refuse a list without any: every owner would become a member."""
    if not values:
        raise ValueError("Enter at least one role, such as Chairperson.")
    return values


Addresses = Annotated[
    list[Annotated[str, AfterValidator(address)]], no_twins("address")
]
Roles = Annotated[
    list[Annotated[str, AfterValidator(role)]], no_twins("role", comparable_role)
]
Domains = Annotated[
    list[Annotated[str, AfterValidator(domains.domain)]], AfterValidator(domains.once)
]
Ministries = Annotated[
    list[PSMinistryRef], no_twins("ministry"), AfterValidator(some_ministry)
]


class MinistrySource(ConfigModel):
    """Everybody in some ministries."""

    model_config = {"title": "Ministries"}

    type: Literal["ministries"] = "ministries"
    ministries: Ministries = Field(
        title="Ministries",
        description="Everybody in any of them is a member. Anyone with a leader "
        "role there is an owner.",
    )


class WorkgroupSource(ConfigModel):
    """A member workgroup, and those that hold its leaders. ParishSoft's
    workgroups have no roles, so parishes keep the leaders in one of their own."""

    model_config = {"title": "Workgroup"}

    type: Literal["workgroup"] = "workgroup"
    workgroup: PSMemberWorkgroupRef | None = Field(
        None,
        title="Workgroup",
        description="Everybody in it is a member. Leave this empty only if the "
        "group is for leaders alone.",
    )
    leaders: Annotated[list[PSMemberWorkgroupRef], no_twins("workgroup")] = Field(
        default_factory=list,
        title="Leaders' workgroups",
        description="Everybody in any of them is an owner, even if they aren't in "
        "the workgroup above.",
    )

    @model_validator(mode="after")
    def names_one(self) -> Self:
        """One without either would bring nobody, unnoticed."""
        if self.workgroup is None and not self.leaders:
            raise ValueError("Choose a workgroup, a leaders' workgroup, or both.")
        return self


class LeaderSource(ConfigModel):
    """Those who lead some ministries, and nobody else of them."""

    model_config = {"title": "Ministry leaders"}

    type: Literal["leaders"] = "leaders"
    ministries: Ministries = Field(
        title="Ministries",
        description="Only people with a leader role in any of them.",
    )
    owners: Literal["everyone", "by_domain", "nobody"] = Field(
        "everyone",
        title="Who is an owner",
        description="By domain: each address at one of the domains below is an "
        "owner, and any other is a member.",
    )
    domains: Domains = Field(
        default_factory=list,
        title="Owners' domains",
        description="Only for By domain. The part after the @, such as example.org.",
    )

    @field_validator("domains")
    @classmethod
    def has_domains(cls, domains: list[str], info: ValidationInfo) -> list[str]:
        """By domain without one would make nobody an owner, and a domain that
        isn't used would look as if it were."""
        owners = info.data.get("owners")
        if owners == "by_domain" and not domains:
            raise ValueError("Enter a domain, or choose who is an owner another way.")
        if owners in ("everyone", "nobody") and domains:
            raise ValueError("Choose By domain above, or take the domains away.")
        return domains


class RoleSource(ConfigModel):
    """Those who have certain roles in some ministries."""

    model_config = {"title": "Ministry roles"}

    type: Literal["roles"] = "roles"
    ministries: Ministries = Field(
        title="Ministries",
        description="Only people with one of the roles below in any of them.",
    )
    member_roles: Roles = Field(
        default_factory=list,
        title="Members' roles",
        description="Anyone with one of these roles is a member, or an owner if it "
        "is also one of the module's leader roles. Write each as ParishSoft does.",
    )
    owner_roles: Roles = Field(
        default_factory=list,
        title="Owners' roles",
        description="Anyone with one of these roles is an owner.",
    )

    @model_validator(mode="after")
    def has_roles(self) -> Self:
        """One without any would bring nobody, unnoticed."""
        if not self.member_roles and not self.owner_roles:
            raise ValueError("Enter a role under Members' roles or Owners' roles.")
        return self


Source = Annotated[
    MinistrySource | WorkgroupSource | LeaderSource | RoleSource,
    Field(discriminator="type"),
]


class Rule(Record):
    """One Google Group and where its people come from. It goes by the group's
    name at Google."""

    model_config = {"title": "Rule"}

    group: GoogleGroupRef = Field(
        title="Google Group",
        description="Sync adds people to it, removes them, and sets who is an owner.",
        json_schema_extra={"unique": True},
    )
    enabled: bool = Field(
        False, title="On", description="If Off, Sync leaves the group as it is."
    )
    sources: list[Source] = Field(
        default_factory=list,
        title="Sources",
        description="Where the group's people come from. Anyone in the group who "
        "isn't in one of these sources, or listed below, is removed.",
        json_schema_extra={"item_title": "Source"},
    )
    members: Addresses = Field(
        default_factory=list,
        title="Always members",
        description="Addresses that are in the group whatever the sources say. "
        "Anyone added in Google by hand is removed again, so enter them here.",
    )
    owners: Addresses = Field(
        default_factory=list,
        title="Always owners",
        description="The same, for owners.",
    )
    notify: Addresses = Field(
        default_factory=list,
        title="Who is told of changes",
        description="Each of these addresses gets an email after Sync changes the "
        "group.",
    )
    note: str = Field(
        "",
        max_length=500,
        title="Note",
        description="What the group is for. It is in that email too.",
        json_schema_extra={"widget": "textarea"},
    )

    @model_validator(mode="wrap")
    @classmethod
    def has_people(cls, given: Any, handler: ModelWrapValidatorHandler[Self]) -> Self:
        """A rule that brings nobody would empty its group. It is said at Sources,
        and together with whatever else is wrong, such as a group that isn't
        chosen yet: a check after the fields would wait until they are right."""
        problems, found = [], None
        try:
            found = handler(given)
        except ValidationError as error:
            problems = [InitErrorDetails(**each) for each in error.errors()]
        known = given.get if isinstance(given, dict) else partial(getattr, given)
        nobody = not any(known(key, None) for key in ("sources", "members", "owners"))
        # Nothing at all is how Sync asks whether the defaults alone are right
        # (``schema.check_defaults``). It has no group either, so it is refused.
        if nobody and given != {}:
            words = "Add a source, or an address under Always members or Always owners."
            problems.append(
                InitErrorDetails(
                    type="value_error",
                    loc=("sources",),
                    input=None,
                    ctx={"error": ValueError(words)},
                )
            )
        if problems:
            raise ValidationError.from_exception_data(cls.__name__, problems)
        return found


class Config(ConfigModel):
    """The module's settings."""

    leader_roles: Annotated[Roles, AfterValidator(some_role)] = Field(
        default_factory=lambda: ["Chairperson", "Staff"],
        title="Leader roles",
        description="Anyone with one of these roles leads the ministry. Write each "
        "as ParishSoft does.",
    )
    mail_domains: Domains = Field(
        default_factory=lambda: ["gmail.com", "googlemail.com"],
        title="Google's mail domains",
        description="Domains whose mail is at Google. There, pat+choir@ is the same "
        "person as pat@, and Sync doesn't add them twice.",
    )
    rules: list[Rule] = Field(default_factory=list, title="Rules")


MANIFEST = Manifest(
    name="google-groups",
    title="Google Groups",
    version="1.0.0",
    description="Keeps the members and owners of Google Groups in step with "
    "ParishSoft's ministries and workgroups.",
    config_model=Config,
    jobs=(
        Job(
            "sync",
            "Google Groups sync",
            "daily 02:00",  # *Proposed*, as is the hour
            30 * 60,
            4 * 60,
            "parishkit.sync.google_groups.job.run",
        ),
    ),
    consumes=("parishsoft.core",),
    credentials={"google": Slot(("google_service_account",), "Google Workspace")},
    lookups={"google_group": "google"},
)
