"""How a job ends itself. A module's author imports this from ``context``."""


class StepFailed(BaseException):
    """The job can't go on. Its text is the reason the administrator reads:
    plain words, without personal data or secrets.

    Not an ``Exception``, so that a job which catches those to go on with its
    next record doesn't catch this.
    """

    def __init__(self, reason: str = ""):
        self.reason = str(reason) or "The job failed without a reason."
        super().__init__(self.reason)
