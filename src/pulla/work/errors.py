"""Storage-independent errors for the work-order engine."""


class Conflict(ValueError):
    """The requested transition is not allowed on this order."""


class MissingPersonalCredentials(Conflict):
    """The order owner needs to configure credentials for this environment."""


class Blocked(Conflict):
    """The step cannot be used yet. The message says what to hand in first."""

    def __init__(self, step, missing, message):
        self.detail = dict(slot=step, reason="blocked", message=message, missing=list(missing))
        super().__init__(message)


class Frozen(Blocked):
    """An outside action has no answer. Close it before anything else."""

    def __init__(self, step, missing, message):
        super().__init__(step, missing, message)
        self.detail["reason"] = "frozen"


class Missing(LookupError):
    """The order, revision or artifact does not exist (or was deleted)."""


class OpeningConfirmationRequired(Conflict):
    """Opening an order is a human decision. The person must confirm the goal."""

    def __init__(self):
        super().__init__("请在会话发起开单卡，由本人确认办理步骤")
