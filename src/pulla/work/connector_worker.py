"""Standalone protocol worker passed to the selected isolated Python interpreter."""

import json
import sys
import traceback
import types

LOG_LIMIT = 32 * 1024


class LogBuffer:
    def __init__(self, limit):
        self.buffer = bytearray()
        self.limit = limit

    def write(self, text):
        remaining = self.limit - len(self.buffer)
        if remaining:
            self.buffer.extend(text[:remaining].encode("utf-8", "replace")[:remaining])
        return len(text)

    def flush(self):
        pass

    def text(self):
        return self.buffer.decode("utf-8", "ignore")


def run():
    rpc_out = sys.stdout
    logs = LogBuffer(LOG_LIMIT)
    sys.stdout = sys.stderr = logs

    def send(msg):
        rpc_out.write(json.dumps(msg, ensure_ascii=False) + "\n")
        rpc_out.flush()

    def rpc(name, **args):
        send({"__pulla_rpc__": name, **args})
        resp = json.loads(sys.stdin.readline())
        if not resp.get("ok"):
            raise RuntimeError(resp.get("error") or "RPC failed")
        return resp["data"]

    class Ctx:
        def __init__(self, callback_url=""):
            self._callback_url = str(callback_url or "")

        @property
        def callback_url(self):
            return self._callback_url

        def http(self, method, url, *, headers=None, params=None, json=None, body=None, files=None, data=None, raw=False, use_credentials=True):
            return rpc("http", method=method, url=url, headers=headers, params=params, json=json,
                       body=body, files=files, data=data, raw=raw, use_credentials=use_credentials)

        def hmac_sha256(self, field, message):
            return rpc("hmac_sha256", field=field, message=message)

        def sign(self, field, message, *, algo="hmac-sha256", encoding="hex"):
            return rpc("sign", field=field, message=message, algo=algo, encoding=encoding)

        def cache_get(self, key):
            return rpc("cache_get", key=key)

        def cache_set(self, key, value, ttl=600):
            return rpc("cache_set", key=key, value=value, ttl=ttl)

        def cache_delete(self, key):
            return rpc("cache_delete", key=key)

        def call_mcp(self, service, tool, arguments=None):
            return rpc("call_mcp", service=service, tool=tool, arguments=arguments or {})

        def slot_data(self, slot, handler=None, receipt_id=None):
            return rpc("slot_data", slot=slot, handler=handler, receipt_id=receipt_id)

        def slot_files(self, slot):
            return rpc("slot_files", slot=slot)["files"]

        def read_slot_file(self, slot, filename, handler=None, receipt_id=None):
            return rpc("read_slot_file", slot=slot, filename=filename, handler=handler, receipt_id=receipt_id)

    init = json.loads(sys.stdin.readline())
    try:
        common = types.ModuleType("common")
        sys.modules["common"] = common
        namespace = {}
        for filename, source, scope in (("common_source", init["common_source"], vars(common)),
                                        ("source", init["source"], namespace)):
            if not source:
                continue
            exec(compile(source, filename, "exec"), scope)
        args = [init["payload"], Ctx(init.get("callback_url", ""))] if init["uses_ctx"] else [init["payload"]]
        result = namespace[init["phase"]](*args)
        send({"__pulla_result__": result, "debug_logs": logs.text()})
    except Exception as exc:
        frames = [f for f in traceback.extract_tb(exc.__traceback__) if f.filename in ("source", "common_source")]
        detail = "".join(traceback.format_list(frames)) + "".join(traceback.format_exception_only(type(exc), exc))
        send({"error": type(exc).__name__, "traceback": detail[:LOG_LIMIT], "debug_logs": logs.text()})


if __name__ == "__main__":
    run()
