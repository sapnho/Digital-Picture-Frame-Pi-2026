#!/usr/bin/env python3
"""Connect a desktop AI assistant to a picframe3 frame on the home network.

The Claude desktop app (and most other MCP clients) start local MCP servers as
a program they talk to over stdin/stdout.  The frame speaks MCP over HTTP at
``http://<frame>:9000/mcp``.  This script sits between the two: it reads one
JSON-RPC message per line, posts it to the frame, and writes the answer back.

Standard library only, so it runs with the ``python3`` every Mac and Linux
machine already has -- nothing to install.  Usage::

    python3 mcp_bridge.py http://picture-frame.local:9000/mcp

If the frame asks for a login (``http.auth_user``), put it in the address:
``http://user:password@picture-frame.local:9000/mcp``.

In the Claude desktop app, add to ``claude_desktop_config.json``::

    {"mcpServers": {"picframe3": {
        "command": "/usr/bin/python3",
        "args": ["/path/to/mcp_bridge.py", "http://picture-frame.local:9000/mcp"]}}}

Messages to the frame go out one at a time, in order.  Anything printed for a
person goes to stderr, which the desktop app keeps as the server's log: stdout
belongs to the protocol.
"""

from __future__ import annotations

import base64
import json
import sys
import urllib.error
import urllib.parse
import urllib.request

TIMEOUT = 60


def log(text: str) -> None:
    print(f"picframe3 bridge: {text}", file=sys.stderr, flush=True)


def endpoint(url: str) -> tuple[str, dict[str, str]]:
    """The address without any login in it, and the headers that carry it."""
    parts = urllib.parse.urlsplit(url)
    headers = {"Content-Type": "application/json",
               "Accept": "application/json, text/event-stream"}
    if parts.username:
        user = urllib.parse.unquote(parts.username)
        password = urllib.parse.unquote(parts.password or "")
        token = base64.b64encode(f"{user}:{password}".encode()).decode("ascii")
        headers["Authorization"] = f"Basic {token}"
        host = parts.hostname or ""
        if parts.port:
            host = f"{host}:{parts.port}"
        parts = parts._replace(netloc=host)
    return urllib.parse.urlunsplit(parts), headers


def error_for(message: dict, text: str) -> dict | None:
    """A JSON-RPC error answering ``message``, or None for a notification."""
    if "id" not in message:
        return None
    return {"jsonrpc": "2.0", "id": message.get("id"),
            "error": {"code": -32603, "message": text}}


def forward(url: str, headers: dict[str, str], message: dict) -> dict | list | None:
    data = json.dumps(message).encode("utf-8")
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            body = response.read()
            if response.status == 202 or not body:
                return None
            return json.loads(body)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace").strip()
        if exc.code == 404:
            text = ("the frame answered 404: MCP is probably switched off. Turn on "
                    "'Let an assistant connect' in the frame's settings "
                    "(AI assistants (MCP)).")
        elif exc.code == 401:
            text = "the frame wants a login: put user:password@ in the address"
        else:
            text = f"the frame answered {exc.code}: {detail[:300]}"
        try:
            answer = json.loads(detail)              # a JSON-RPC error of its own
            if isinstance(answer, dict) and "error" in answer:
                return answer
        except ValueError:
            pass
        log(text)
        return error_for(message, text)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        text = (f"cannot reach the frame at {url} ({reason}). Is it on, and is "
                "this computer on the same network?")
        log(text)
        return error_for(message, text)


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[1] in ("-h", "--help"):
        print(__doc__, file=sys.stderr)
        return 2
    url, headers = endpoint(argv[1])
    log(f"forwarding to {url}")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            log(f"ignoring a line that is not JSON: {line[:80]}")
            continue
        answer = forward(url, headers, message)
        if answer is not None:
            sys.stdout.write(json.dumps(answer, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
