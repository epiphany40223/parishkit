"""What the Thank You page says of a Submit put onto the current form (#3371)."""

from decimal import Decimal

from .stale import GROUPS


def recap(answers, form, notes):
    """What the Thank You page says was stored, for a Submit put onto ``form``.

    The page that was submitted is not what was stored, and may not even have
    the names: the pledge's amount and frequency (None for no pledge above zero),
    each person's Ministries to join, and the ``notes``.
    """
    pledge = answers.get("financial")
    names = {
        person["id"]: person.get("display_name", "")
        for group in GROUPS
        for person in form[group]
    }
    for group in GROUPS:
        for key, values in answers[group].items():
            given = [values.get("first_name"), values.get("last_name")]
            names[key] = " ".join(filter(None, given)) or names.get(key, "")
    ministries = answers["ministries"] or dict.fromkeys(GROUPS, {})
    order = [person["id"] for group in GROUPS for person in form[group]]
    joins = [
        {
            "member": names[key] or "Household member",
            "names": [
                option["name"]
                for option in form["ministries"]["options"]
                if option["id"] in entry["join"]
            ],
        }
        for group in GROUPS
        for key, entry in sorted(
            ministries[group].items(),
            key=lambda pair: order.index(pair[0]) if pair[0] in order else len(order),
        )
        if entry["join"]
    ]
    return {
        "pledge": {name: pledge[name] for name in ("annual_pledge", "frequency")}
        if pledge and Decimal(pledge["annual_pledge"]) > 0
        else None,
        "joins": joins,
        "notes": list(notes),
    }
