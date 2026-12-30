"""Hands events in through the MCP server, like an outside client. Runs inside the api container."""

import json
import sys

import anyio
import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from shipdesk_core.settings import Settings

from app.mcp_server.auth import open_issuer


async def hand_in(events: list[dict[str, object]]) -> list[object]:
    settings = Settings()
    # note: the plain client role, it can only read and hand in
    headers = {"Authorization": f"Bearer {open_issuer(settings).token('client')}"}
    async with httpx2.AsyncClient(headers=headers, timeout=30) as http:
        transport = streamable_http_client(settings.mcp_http_url, http_client=http)
        async with Client(transport) as client:
            answers: list[object] = []
            for event in events:
                answer = await client.call_tool("ingest_exception_event", {"event": event})
                answers.append({"refused": answer.is_error, "receipt": answer.structured_content})
            return answers


if __name__ == "__main__":
    print(json.dumps(anyio.run(hand_in, json.loads(sys.argv[1]))))
