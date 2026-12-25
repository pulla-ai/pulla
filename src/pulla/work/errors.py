"""Storage-independent errors for the work-order engine."""


class Conflict(ValueError):
    """The requested transition is not allowed on this order."""


class NotDispatched(Conflict):
    """The handler stopped before invoking the external write."""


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


class StaleReceipt(Conflict):
    code = "stale_receipt_confirm_required"

    def __init__(self, step, ids, baseline):
        self.detail = {"slot": step, "reason": self.code, "code": self.code, "receipt_ids": ids,
                       "baseline_revision": baseline}
        super().__init__(f"上游资料已变更或本步已重做。回执 {', '.join(ids)} 来自修订 #{baseline} 之前，请优先重新查询。"
                         "如需沿用，请传 confirm_stale_receipt=true，建议用 stale_receipt_note 说明原因。")


class ModifiedReceipt(Conflict):
    code = "receipt_modified_confirm_required"

    def __init__(self, step, ids):
        self.detail = {"slot": step, "reason": self.code, "code": self.code, "receipt_ids": ids}
        super().__init__(f"当前步骤已有系统原始外部回执（receipt_ids={ids}）。提交的文件与原件不一致。"
                         "如需原样交付，请直接传 receipt_ids 引用原件。若确需修改，请再次提交并传 "
                         "confirm_modified_receipt=true，建议填写 modification_note。"
                         "系统将保留原件并标注「回执被修改过」。")
