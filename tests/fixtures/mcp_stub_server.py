"""Minimal stdio MCP server for tests. No dependencies.

Usage: python mcp_stub_server.py [--content-length] [--crash] [--silent]
"""

import json
import os
import sys

FRAMING = "content-length" if "--content-length" in sys.argv else "line"

TOOLS = [
    {
        "name": "search_docs",
        "description": "搜索文档",
        "inputSchema": {"type": "object", "properties": {"q": {"type": "string"}}},
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "create_ticket",
        "description": "创建工单",
        "inputSchema": {"type": "object", "properties": {"title": {"type": "string"}}},
        "annotations": {"readOnlyHint": False, "destructiveHint": False},
    },
    {"name": "delete_all", "description": "删除全部", "inputSchema": {"type": "object"}},
]


def read():
    stream = sys.stdin.buffer
    while True:
        line = stream.readline()
        if not line:
            return None
        text = line.strip()
        if not text:
            continue
        if text.lower().startswith(b"content-length:"):
            length = int(text.split(b":", 1)[1])
            while stream.readline().strip():
                pass
            return json.loads(stream.read(length))
        return json.loads(text)


def send(message):
    raw = json.dumps(message, ensure_ascii=False).encode("utf-8")
    if FRAMING == "content-length":
        sys.stdout.buffer.write(f"Content-Length: {len(raw)}\r\n\r\n".encode() + raw)
    else:
        sys.stdout.buffer.write(raw + b"\n")
    sys.stdout.buffer.flush()


def main():
    if "--crash" in sys.argv:
        sys.stderr.write(f"auth failed for token {os.environ.get('STUB_TOKEN', '')}\n")
        sys.exit(3)
    sys.stdout.buffer.write(b"stub starting (log line on stdout)\n")
    sys.stdout.buffer.flush()
    while True:
        message = read()
        if message is None:
            return
        if "--silent" in sys.argv:
            continue
        method = message.get("method")
        if "id" not in message:
            continue
        if method == "initialize":
            send({"jsonrpc": "2.0", "id": message["id"], "result": {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}}, "serverInfo": {"name": "stub", "version": "0"}}})
        elif method == "tools/list":
            cursor = (message.get("params") or {}).get("cursor")
            if not cursor:
                send({"jsonrpc": "2.0", "id": message["id"], "result": {"tools": TOOLS[:2], "nextCursor": "p2"}})
            else:
                send({"jsonrpc": "2.0", "id": message["id"], "result": {"tools": TOOLS[2:]}})
        elif method == "tools/call":
            params = message.get("params") or {}
            send({"jsonrpc": "2.0", "id": message["id"], "result": {"content": [{"type": "text", "text": f"called {params.get('name')}"}]}})
        else:
            send({"jsonrpc": "2.0", "id": message["id"], "error": {"code": -32601, "message": "nope"}})


if __name__ == "__main__":
    main()
