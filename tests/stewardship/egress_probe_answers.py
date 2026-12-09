"""Reading the egress probe's answers in its tests (#2879).

Shared by the probe's unit tests and its container tests, so the unit
tests need not import the container module (which reads fixtures at
import time).
"""

from parishkit.stewardship.egress_probe import PUBLIC_RESOLVERS


def answer(result, target):
    """The probe's answer for the one target that starts with ``target``."""
    (found,) = [
        item["answer"]
        for item in result["answers"]
        if item["target"].startswith(target)
    ]
    return found


def public_dns_reached(result, rerun):
    """Whether a direct query to any public resolver answered, retrying once.

    The positive control for the probe's direct DNS check. A shared CI
    runner can drop or rate-limit outbound DNS to one address (#2879), so
    one public resolver answering proves the check can say ``reached``.
    When none answered in ``result``, ``rerun()`` runs the probe once more
    (one retry for each resolver) and its answers decide. The control
    does not prove every entry in ``PUBLIC_RESOLVERS`` is a real resolver:
    a dead entry would always go unanswered while another one answers.
    That is the accepted price of not failing on one dropped resolver.
    """

    def reached(answers):
        """Whether any public resolver answered in one probe result."""
        return any(
            answer(answers, f"{resolver}:53") == "reached"
            for resolver in PUBLIC_RESOLVERS
        )

    return reached(result) or reached(rerun())
