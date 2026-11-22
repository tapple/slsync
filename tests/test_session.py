"""Tests for ViewerSession against a fake in-process viewer WebSocket server."""

from __future__ import annotations

import json
import os
import re
import tempfile
import uuid
from contextlib import asynccontextmanager

import anyio
import pytest
from websockets.asyncio.server import serve

from slsync.session import (
    CLIENT_FEATURES,
    CLIENT_VERSION,
    Direction,
    ViewerRPCError,
    ViewerSession,
    format_raw_frame,
)


class FakeViewer:
    """Speaks just enough of the editor protocol to exercise ViewerSession."""

    def __init__(self) -> None:
        self.received: list[dict] = []
        self.challenge_file: str | None = None
        self.challenge_uuid = str(uuid.uuid4())
        self.handshake_result: dict | None = None  # our response to session.handshake
        self.client_call_responses: dict[int, dict] = {}
        self.results: dict[str, object] = {}  # method -> result override
        self.errors: dict[str, dict] = {}  # method -> error override
        self.hang: set[str] = set()  # methods to never answer (timeout tests)
        self.notifications_after_ok: list[tuple[str, dict | None]] = []
        self.call_client_after_ok: tuple[str, dict] | None = None
        self.garbage_frames: list[str] = []  # sent before the handshake request

    async def handler(self, ws) -> None:
        fd, path = tempfile.mkstemp(prefix="sl_script_challenge_test_")
        with os.fdopen(fd, "w") as f:
            f.write(self.challenge_uuid)
        self.challenge_file = path
        try:
            for garbage in self.garbage_frames:
                await ws.send(garbage)
            await ws.send(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "session.handshake",
                        "params": {
                            "server_version": "1.0.0",
                            "protocol_version": "1.0",
                            "viewer_name": "FakeViewer",
                            "viewer_version": "9.9.9",
                            "agent_id": str(uuid.uuid4()),
                            "agent_name": "Testy McTestface",
                            "challenge": path,
                            "languages": ["lsl", "luau"],
                            "syntax_id": str(uuid.uuid4()),
                            "features": {"commands": True, "live_sync": True},
                        },
                    }
                )
            )
            async for raw in ws:
                msg = json.loads(raw)
                self.received.append(msg)
                await self._handle(ws, msg)
        finally:
            if self.challenge_file and os.path.exists(self.challenge_file):
                os.unlink(self.challenge_file)

    async def _handle(self, ws, msg: dict) -> None:
        mid = msg.get("id")
        method = msg.get("method")

        if "result" in msg or "error" in msg:
            # A response to one of our calls.
            if mid == 1 and "result" in msg:
                self.handshake_result = msg["result"]
                await ws.send(json.dumps({"jsonrpc": "2.0", "method": "session.ok"}))
                for m, p in self.notifications_after_ok:
                    payload = {"jsonrpc": "2.0", "method": m}
                    if p is not None:
                        payload["params"] = p
                    await ws.send(json.dumps(payload))
                if self.call_client_after_ok:
                    cm, cp = self.call_client_after_ok
                    await ws.send(
                        json.dumps(
                            {"jsonrpc": "2.0", "id": 999, "method": cm, "params": cp}
                        )
                    )
            elif mid == 999 and "result" in msg:
                self.client_call_responses[999] = msg
            return

        if method is None or method in ("session.disconnect",):
            return  # notification; nothing to do
        if method in self.hang:
            return  # deliberately never answer

        error = self.errors.get(method)
        if error is not None:
            await ws.send(json.dumps({"jsonrpc": "2.0", "id": mid, "error": error}))
            return

        if method == "system.ping":
            payload = {
                "pong": "pong",
                "timestamp": (msg.get("params") or {}).get("timestamp"),
                "server_time": 123,
            }
        elif method == "object.list":
            payload = {"objects": []}
        elif method in self.results:
            payload = self.results[method]
        else:
            await ws.send(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": mid,
                        "error": {"code": -32601, "message": f"Method not found: {method}"},
                    }
                )
            )
            return
        await ws.send(json.dumps({"jsonrpc": "2.0", "id": mid, "result": payload}))


@asynccontextmanager
async def fake_viewer():
    fake = FakeViewer()
    server = await serve(fake.handler, "127.0.0.1", 0)
    try:
        yield fake, f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.anyio
async def test_handshake_and_challenge():
    async with fake_viewer() as (fake, url):
        async with ViewerSession(url) as s:
            info = s.handshake
            assert info is not None
            assert info.viewer_name == "FakeViewer"
            assert info.viewer_version == "9.9.9"
            assert info.agent_name == "Testy McTestface"
            assert info.features["commands"] is True

    assert fake.handshake_result is not None
    assert fake.handshake_result["client_name"] == "slsync"
    assert fake.handshake_result["protocol_version"] == "1.0"
    assert fake.handshake_result["challenge_response"] == fake.challenge_uuid


@pytest.mark.anyio
async def test_call_roundtrip():
    async with fake_viewer() as (fake, url):
        async with ViewerSession(url) as s:
            ping = await s.call("system.ping", {"timestamp": 42})
            assert ping["pong"] == "pong"
            assert ping["timestamp"] == 42
            listing = await s.call("object.list")
            assert listing == {"objects": []}


@pytest.mark.anyio
async def test_error_mapping():
    async with fake_viewer() as (fake, url):
        fake.errors["object.request"] = {
            "code": -32602,
            "message": "Invalid params: No object_id specified",
        }
        async with ViewerSession(url) as s:
            with pytest.raises(ViewerRPCError) as ei:
                await s.call("object.request", {"object_id": ""})
            assert ei.value.code == -32602
            assert "No object_id" in ei.value.message


@pytest.mark.anyio
async def test_method_not_found():
    async with fake_viewer() as (fake, url):
        async with ViewerSession(url) as s:
            with pytest.raises(ViewerRPCError) as ei:
                await s.call("nope.nope")
            assert ei.value.code == -32601


@pytest.mark.anyio
async def test_call_timeout():
    async with fake_viewer() as (fake, url):
        fake.hang.add("system.status")
        async with ViewerSession(url) as s:
            with pytest.raises(ViewerRPCError) as ei:
                await s.call("system.status", timeout=0.5)
            assert ei.value.code == -32001


@pytest.mark.anyio
async def test_notifications_recorded_and_callback():
    async with fake_viewer() as (fake, url):
        fake.notifications_after_ok = [
            ("runtime.debug", {"object_id": "x" * 36, "message": "hello"}),
        ]
        seen: list[tuple[str, dict | None]] = []

        def on_frame(direction: Direction, frame_raw: str, frame_parsed: dict | None) -> None:
            # Inbound JSON-RPC notifications only (method present, no id).
            if direction is not Direction.IN or frame_parsed is None or "id" in frame_parsed:
                return
            seen.append((frame_parsed["method"], frame_parsed.get("params")))

        s = ViewerSession(url)
        s.on_frame = on_frame
        await s.connect()  # hook registered before the read loop starts
        try:
            await anyio.sleep(0.1)  # let the read loop drain post-ok traffic
            methods = [m for _, m, _ in s.notifications]
            assert "session.ok" in methods
            assert "runtime.debug" in methods
        finally:
            await s.close()
        assert ("runtime.debug", {"object_id": "x" * 36, "message": "hello"}) in seen


@pytest.mark.anyio
async def test_unparseable_frame_reaches_hook_with_none_parsed():
    async with fake_viewer() as (fake, url):
        fake.garbage_frames = ["not json at all"]
        seen: list[tuple[Direction, str, dict | None]] = []
        s = ViewerSession(url)
        s.on_frame = lambda d, r, p: seen.append((d, r, p))
        await s.connect()  # garbage must not break the handshake
        await s.close()
    assert (Direction.IN, "not json at all", None) in seen


@pytest.mark.anyio
async def test_viewer_request_handler():
    async with fake_viewer() as (fake, url):
        fake.call_client_after_ok = (
            "command.execute",
            {"command": "editor.show_message", "params": {"message": "hi"}},
        )
        s = ViewerSession(url)
        s.on_request("command.execute", lambda params: {"success": True})
        await s.connect()  # handler registered before the read loop starts
        try:
            await anyio.sleep(0.1)
        finally:
            await s.close()
    assert 999 in fake.client_call_responses
    assert fake.client_call_responses[999]["result"] == {"success": True}


@pytest.mark.anyio
async def test_close_sends_disconnect():
    async with fake_viewer() as (fake, url):
        async with ViewerSession(url) as s:
            pass
    methods = [m.get("method") for m in fake.received]
    assert "session.disconnect" in methods


def test_format_raw_frame():
    # Fixed ts: asserts millisecond precision and the <3 direction padding
    # without depending on the local timezone (HH:MM:SS via regex).
    ts = 1721145600.456
    assert re.fullmatch(
        r'\[\d{2}:\d{2}:\d{2}\.456 in \] \{"a": 1\}',
        format_raw_frame(Direction.IN, '{"a": 1}', ts=ts),
    )
    assert re.fullmatch(
        r'\[\d{2}:\d{2}:\d{2}\.456 out\] \{"b": 2\}',
        format_raw_frame(Direction.OUT, '{"b": 2}', ts=ts),
    )
    # No ts: the clock supplies the stamp (still well-formed).
    assert re.fullmatch(
        r'\[\d{2}:\d{2}:\d{2}\.\d{3} in \] \{"a": 1\}',
        format_raw_frame(Direction.IN, '{"a": 1}'),
    )


@pytest.mark.anyio
async def test_raw_frame_hook_captures_all_frames_raw():
    raw: list[tuple[Direction, str]] = []
    async with fake_viewer() as (fake, url):
        s = ViewerSession(url)
        s.on_frame = lambda d, r, _p: raw.append((d, r))
        await s.connect()
        ping = await s.call("system.ping", {"timestamp": 7})
        await s.close()
        assert ping["pong"] == "pong"

    ins = [json.loads(t) for d, t in raw if d is Direction.IN]
    outs = [json.loads(t) for d, t in raw if d is Direction.OUT]
    assert ins, "expected inbound frames"
    assert outs, "expected outbound frames"

    # Inbound: viewer's handshake request, session.ok, the ping response.
    assert any(m.get("method") == "session.handshake" and m.get("id") == 1 for m in ins)
    assert any(m.get("method") == "session.ok" for m in ins)
    assert any("result" in m and m["result"].get("pong") == "pong" for m in ins)
    # Outbound: our handshake response, the ping call, the disconnect notification.
    assert any(m.get("method") == "system.ping" and m.get("id") is not None for m in outs)
    assert any(m.get("method") == "session.disconnect" for m in outs)

    # Rawness: the outbound handshake response is byte-identical to what
    # session.py serialized (the hook must not re-serialize).
    expected_response = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "result": {
                "client_name": "slsync",
                "client_version": CLIENT_VERSION,
                "protocol_version": "1.0",
                "languages": ["lsl", "luau"],
                "features": CLIENT_FEATURES,
                "challenge_response": fake.challenge_uuid,
            },
        }
    )
    assert expected_response in [t for d, t in raw if d is Direction.OUT]
