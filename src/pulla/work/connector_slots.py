"""Named secrets used by sealed connectors. Actor identity comes from the work record or login."""

from hashlib import sha256

from pulla.work.parameters import NAME


def slot_key(environment, slot, *, actor=None):
    if environment not in ("test", "prod") or not isinstance(slot, str) or not NAME.fullmatch(slot) or "--actor--" in slot:
        raise ValueError("凭证槽名称或环境无效")
    base = f"work-{environment}-{slot}"
    if actor is None:
        return base
    if not actor:
        raise ValueError("需要当前办理人身份")
    return base + "--actor--" + sha256(actor.encode()).hexdigest()[:16]


def checked_values(values, fields):
    if not isinstance(values, dict) or any(k not in fields or not isinstance(v, str) for k, v in values.items()):
        raise ValueError("凭证仅接受已声明字段的字符串值")
    return values


def update_values(secrets, key, values):
    previous = secrets.get_json(key)
    merged = {k: v for k, v in {**previous, **values}.items() if v}
    if merged == previous:
        return False
    secrets.put_json(key, merged)
    return True
