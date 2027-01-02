"""What Sync calls the address on the allowlist, for each provider.

With Google it is the person's email address. With Microsoft Entra it is their user
principal name (``identity``), which often is another name than their email address.
(Nor is it always what they type: a tenant can let people sign in with the email
address.) Whoever enters the email address there locks that person out, and after setup
everybody. So Sync asks for the name itself, and says where to find it. Each text is
whole, so that it can be translated.
"""

from dataclasses import dataclass

from .models import IdentityProvider
from .providers import ENTRA, GOOGLE


@dataclass(frozen=True)
class AddressWords:
    """The texts that name the address."""

    used: str  # Before the address, on the page of a refused sign-in.
    column: str  # The heading of Settings' table.
    intro: str  # What that table is.
    add_help: str
    add_needed: str  # Why Add is unavailable while the field is empty.
    add_invalid: str
    setup_label: str
    setup_help: str
    setup_invalid: str
    review: str  # Under the address on setup's last page; Google's needs none.
    review_list: str  # There after recovery, which has no step for the list.
    switching: str  # Before Settings changes to this provider.
    recover_added: str  # What host recovery answers, with the address as ``{}``.
    recover_invalid: str


WHERE = (
    "It may differ from their email address, even if they can sign in with that. Check "
    "it in the Microsoft Entra admin center: it is the User principal name on the "
    "person's page under Users, in Properties."
)
WORDS = {
    GOOGLE: AddressWords(
        used="You used the email address",
        column="Email address",
        intro="Only these email addresses can sign in to Sync. Each address is linked "
        "to the account that first signs in with it.",
        add_help="Their own parish staff email address, exactly as they sign in with "
        "it.",
        add_needed="Enter an email address to add.",
        add_invalid="Enter a full email address, such as name@parish.org.",
        setup_label="First administrator's email address",
        setup_help="Their own parish staff account, the one they sign in with. Only "
        "exact addresses on Sync's list can sign in.",
        setup_invalid="Enter the email address the first administrator signs in with, "
        "such as name@yourparish.org.",
        review="",
        review_list="Each must be on Sync's list with their email address.",
        switching="Before you save, check the list under Administrators. With Google, "
        "each person must be there with their email address, which may differ from "
        "their Microsoft 365 sign-in name. Add what is missing.",
        recover_added="Added {} to the administrator allowlist.",
        recover_invalid="Not an email address",
    ),
    ENTRA: AddressWords(
        used="You used the Microsoft 365 sign-in name",
        column="Microsoft 365 sign-in name",
        intro="Only these Microsoft 365 sign-in names can sign in to Sync. Each name "
        "is linked to the account that first signs in with it.",
        add_help=f"Their own Microsoft 365 sign-in name. {WHERE}",
        add_needed="Enter a Microsoft 365 sign-in name to add.",
        add_invalid="Enter a full Microsoft 365 sign-in name, such as name@parish.org.",
        setup_label="First administrator's Microsoft 365 sign-in name",
        setup_help="Only exact names on Sync's list can sign in. " + WHERE,
        setup_invalid="Enter the Microsoft 365 sign-in name of the first "
        "administrator, such as name@yourparish.org.",
        review="Microsoft 365 sign-in name",
        review_list="Each must be on Sync's list with their Microsoft 365 sign-in "
        "name.",
        switching="Before you save, check the list under Administrators. With "
        "Microsoft, each person must be there with their Microsoft 365 sign-in name, "
        "which may differ from their email address. Add what is missing.",
        recover_added="Added {} to the administrator allowlist. It must be the "
        "person's Microsoft 365 sign-in name (the User principal name in the Microsoft "
        "Entra admin center), not another email address.",
        recover_invalid="Not a Microsoft 365 sign-in name",
    ),
}


def saved_kind() -> str:
    """The saved provider's kind; Google while there is none."""
    provider = IdentityProvider.current()
    return provider.kind if provider else GOOGLE


def address_words() -> AddressWords:
    """The texts for the saved provider; Google's while there is none."""
    return WORDS[saved_kind()]
