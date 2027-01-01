"""Wrap in-process Pulla tools as an SDK MCP server.

Credentials and MCP secrets stay in the service process. The CLI only sees
the in-process MCP server handle, never stdio/http endpoint configuration.
"""

from __future__ import annotations

import asyncio
import base64
import inspect
import json
from pathlib import Path
from typing import Any

from pulla.execution import ToolFailure
from pulla.harness.runtime import InProcessTool
from pulla.sdkhost.env import redact
from pulla.harness.runtime import ModelCredential
from pulla.browser.session import BrowserRuntimeError


# Browser and web tools can take minutes; run them off the turn loop so the
# interrupt watcher and streaming stay live.
OFFLOAD_TOOLS = frozenset({"Browser", "BrowserExecute", "SearchWeb", "FetchWeb", "TestSealedHandler", "QueryWorkSource", "CaptureWorkSlot", "RefreshWorkSnapshot", "PrepareWorkAction", "ReconcileWorkEffect"})
IMAGE_MAX_BYTES = 5_000_000


def _image_block(value: Any, workspace) -> dict | None:
    # Browser screenshot results point at a file in the session folder.
    # DockerBrowser attaches internal _host_path so the host process can read
    # container-written screenshots without exposing host paths to the model.
    if not isinstance(value, dict) or not str(value.get("mime") or "").startswith("image/"):
        return None
    path = value.get("_host_path") or value.get("path")
    try:
        file = Path(str(path)).resolve()
        if not workspace or not file.is_relative_to(Path(workspace).absolute()):
            return None
        if path and file.is_file() and file.stat().st_size <= IMAGE_MAX_BYTES:
            return {"type": "image", "mimeType": value["mime"], "data": base64.b64encode(file.read_bytes()).decode()}
    except (OSError, RuntimeError, ValueError):
        return None
    return None


def _as_result(value: Any, credential: ModelCredential | None = None, *, workspace=None) -> dict:
    image = _image_block(value, workspace)
    public_value = {k: v for k, v in value.items() if k != "_host_path"} if workspace and isinstance(value, dict) and "_host_path" in value else value
    text = public_value if isinstance(public_value, str) else json.dumps(public_value, ensure_ascii=False, default=str, separators=(",", ":"))
    text = redact(text, credential)
    # Large work receipts have a byte-addressed reference in the agent view.
    # Other tool results must remain valid payloads for the SDK's result handling.
    content = [{"type": "text", "text": text}]
    if image:
        content.append(image)
    return {"content": content, **({"is_error": True} if isinstance(value, ToolFailure) else {})}


def build_mcp_servers(
    tools: list[InProcessTool],
    *,
    credential: ModelCredential | None = None,
    controller=None,
    workspace=None,
) -> dict:
    if not tools:
        return {}
    from claude_agent_sdk import create_sdk_mcp_server, tool as sdk_tool

    decorated = []
    for spec in tools:
        def make(spec=spec):
            async def handler(args):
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
                    return _as_result(result, credential, workspace=workspace if spec.name in {"Browser", "BrowserExecute"} else None)
                except (TimeoutError, InterruptedError) as exc:
                    return {**_as_result({"error": str(exc), "code": "tool_timeout" if isinstance(exc, TimeoutError) else "stopped"}, credential), "is_error": True}
                except BrowserRuntimeError as exc:
                    return _as_result(ToolFailure(error=str(exc), code="browser_error"), credential)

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
