"""Explicit evidence selection in tests that need a completed external step."""


def current_reply(view):
    row = next(s for s in view["steps"] if s["state"] == "todo")
    reply = view.get("receipt") or row["receipts"][-1]
    assert not reply["adopted"]
    return row["id"], {"receipt_ids": [reply["receipt_id"]], "revision": view["revision"]}


def adopt(work, actor, view, *, keep_open=False):
    step, selection = current_reply(view)
    args = actor, view["kind"], view["order_id"], step
    if keep_open:
        return work.put(*args, **selection, keep_open=True)
    return work.complete_step(*args, **selection)


def adopt_web(client, view):
    step, selection = current_reply(view)
    response = client.post(f"/api/work/{view['kind']}/{view['order_id']}/steps/{step}/complete", json=selection)
    assert response.is_success, response.text
    return response.json()
