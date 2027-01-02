"""How a job ends itself, and how it is stopped. A module's author imports
``StepFailed``, ``MailNotSent`` and ``MailUnsure`` from ``context``."""


class Stopped(BaseException):
    """TERM came (``worker.Term``). Not an ``Exception``, so a job that catches
    those to go on with its next record doesn't catch this."""


class StepFailed(BaseException):
    """The job can't go on. Its text is the reason the administrator reads:
    plain words, without personal data or secrets.

    Not an ``Exception``, so that a job which catches those to go on with its
    next record doesn't catch this.
    """

    def __init__(self, reason: str = ""):
        self.reason = str(reason) or "The job failed without a reason."
        super().__init__(self.reason)


class MailNotSent(Exception):
    """One email of ``ctx.mail`` was not sent. Its text is plain words without
    an address, for the log or a reason."""


class MailUnsure(Exception):
    """One email of ``ctx.mail`` was perhaps sent: no answer said so. Sending
    it again could deliver it twice. Its text is as ``MailNotSent``'s."""
