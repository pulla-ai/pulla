"""Wrap in-process Pulla tools as an SDK MCP server.

Credentials and MCP secrets stay in the service process. The CLI only sees
the in-process MCP server handle, never stdio/http endpoint configuration.
"""

from __future__ import annotations

import asyncio
import base64
import inspect
import json
import os
from pathlib import Path
from typing import Any

from pulla.harness.runtime import InProcessTool
from pulla.sdkhost.env import redact
from pulla.harness.runtime import ModelCredential
from pulla.browser.session import BrowserRuntimeError


# Browser and web tools can take minutes; run them off the turn loop so the
# interrupt watcher and streaming stay live.
OFFLOAD_TOOLS = frozenset({"Browser", "BrowserExecute", "SearchWeb", "FetchWeb", "TestSealedHandler", "CaptureWorkSlot", "PrepareWorkAction", "ReconcileWorkEffect"})
# Core work-order delivery/state tools must stay callable even after heavy research
# output so an agent can always finish submitting already-prepared files.
BUDGET_EXEMPT_TOOLS = frozenset({
    "ReadWork",
    "PutWorkSlot",
    "PutWorkArtifact",
    "PrepareWorkAction",
    "CaptureWorkSlot",
    "ConfirmWorkEvidence",
    "ReconcileWorkEffect",
    "SkipWorkStep",
    "CloseWorkStep",
    "RestoreWorkStep",
    "RedoWorkStep",
})
IMAGE_MAX_BYTES = 5_000_000
TURN_RESULT_BUDGET_BYTES = int(os.environ.get("PULLA_TURN_RESULT_BUDGET_BYTES") or 16 * 1024 * 1024)


def _image_block(value: Any) -> dict | None:
    # Browser screenshot results point at a file in the session folder.
    # DockerBrowser attaches internal _host_path so the host process can read
    # container-written screenshots without exposing host paths to the model.
    if not isinstance(value, dict) or not str(value.get("mime") or "").startswith("image/"):
        return None
    path = value.get("_host_path") or value.get("path")
    try:
        file = Path(str(path))
        if path and file.is_file() and file.stat().st_size <= IMAGE_MAX_BYTES:
            return {"type": "image", "mimeType": value["mime"], "data": base64.b64encode(file.read_bytes()).decode()}
    except OSError:
        return None
    return None


def _as_result(value: Any, credential: ModelCredential | None = None) -> dict:
    image = _image_block(value)
    public_value = {k: v for k, v in value.items() if k != "_host_path"} if isinstance(value, dict) and "_host_path" in value else value
    if isinstance(public_value, (dict, list, tuple)):
        text = json.dumps(public_value, ensure_ascii=False, default=str)
    else:
        text = "" if public_value is None else str(public_value)
    text = redact(text, credential)
    encoded = text.encode("utf-8")
    if len(encoded) > 96 * 1024:
        text = encoded[:96 * 1024].decode("utf-8", "ignore") + "\n[工具结果过长，已截断。请按文件或分页读取剩余内容。]"
    content = [{"type": "text", "text": text}]
    if image:
        content.append(image)
    return {"content": content, **({"is_error": True} if isinstance(public_value, dict) and public_value.get("error") else {})}


def build_mcp_servers(
    tools: list[InProcessTool],
    *,
    credential: ModelCredential | None = None,
    controller=None,
) -> dict:
    if not tools:
        return {}
    from claude_agent_sdk import create_sdk_mcp_server, tool as sdk_tool

    decorated = []
    result_bytes = 0
    for spec in tools:
        def make(spec=spec):
            async def handler(args):
                nonlocal result_bytes
                from pulla.execution import run_tool
                timeout = 120
                if spec.name in {"Browser", "BrowserExecute"}:
                    default = 600 if (args or {}).get("action") == "handoff" else 120
                    timeout = min(900, max(1, float((args or {}).get("timeout_s") or default))) + 2
                try:
                    result = await run_tool(spec.handler, dict(args or {}),
                                            stopped=controller.stopped if controller else lambda: False,
                                            timeout=timeout)
                    if inspect.isawaitable(result):
                        result = await asyncio.wait_for(result, timeout)
                    formatted = _as_result(result, credential)
                    size = sum(
                        len(c.get("text", "").encode("utf-8"))
                        + (min(len(str(c.get("data") or "")), 256 * 1024) if c.get("type") == "image" else 0)
                        for c in formatted["content"]
                    )
                    if spec.name not in BUDGET_EXEMPT_TOOLS:
                        result_bytes += size
                        if result_bytes > TURN_RESULT_BUDGET_BYTES:
                            mb = max(1, round(TURN_RESULT_BUDGET_BYTES / (1024 * 1024)))
                            return {"content": [{"type": "text", "text": f"本轮工具输出达到 {mb} MiB 预算。请整理当前成果（若在办理工单仍可直接提交交付文件）后结束本轮，在下一轮继续读取。"}], "is_error": True}
                    return formatted
                except (TimeoutError, InterruptedError) as exc:
                    return {**_as_result({"error": str(exc), "code": "tool_timeout" if isinstance(exc, TimeoutError) else "stopped"}, credential), "is_error": True}
                except BrowserRuntimeError as exc:
                    return _as_result({"error": str(exc), "code": "browser_error"}, credential)

            # Different SDK versions accept slightly different signatures.
            try:
                return sdk_tool(spec.name, spec.description, spec.input_schema)(handler)
            except TypeError:
                try:
                    return sdk_tool(name=spec.name, description=spec.description, input_schema=spec.input_schema)(handler)
                except TypeError:
                    return sdk_tool(spec.name, spec.description)(handler)

        decorated.append(make())
    return {
        "pulla": create_sdk_mcp_server(name="pulla", version="1.0.0", tools=decorated),
    }
