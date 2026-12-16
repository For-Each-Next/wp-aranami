"""Serve bounded HTTP requests and read-only status over ASGI."""

from __future__ import annotations

import asyncio
import json
from contextlib import nullcontext, suppress
from enum import Enum, auto
from http import HTTPStatus
from typing import TYPE_CHECKING

from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from fastapi import FastAPI
    from starlette.responses import Response
    from starlette.types import Message, Receive, Scope, Send


_MAX_BUFFERED_REQUESTS = 4
_MAX_BODY_BYTES = 4096
_RESPONSE_CHUNK_BYTES = 64 * 1024


class SocketDisconnectError(Exception):
    """Signal that a read-only WebSocket is no longer connected."""


class LiveSocket:
    """Adapt saved-status messages to native ASGI WebSocket events."""

    def __init__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Retain the connection scope and its transport callbacks."""
        self.scope = scope
        self._receive = receive
        self._send = send
        self.connected = False

    def headers(self, name: str) -> list[str]:
        """Return raw header values, preserving duplicate origins."""
        return [
            value.decode("latin-1")
            for key, value in self.scope["headers"]
            if key.lower() == name.encode("ascii")
        ]

    async def accept(self) -> None:
        """Accept a validated opening handshake.

        Raises:
            SocketDisconnectError: The client left before connecting.
        """
        message = await self._receive()
        if message["type"] != "websocket.connect":
            raise SocketDisconnectError
        await self._send({"type": "websocket.accept"})
        self.connected = True

    async def receive(self) -> dict:
        """Read a message and remember an observed disconnection.

        Returns:
            The complete incoming ASGI message.
        """
        message = await self._receive()
        if message["type"] == "websocket.disconnect":
            self.connected = False
        return message

    async def send_json(self, value: dict) -> None:
        """Send one complete saved-status or heartbeat envelope.

        Raises:
            SocketDisconnectError: The connection is already closed.
        """
        if not self.connected:
            raise SocketDisconnectError
        await self._send({
            "type": "websocket.send",
            "text": json.dumps(value, ensure_ascii=False, allow_nan=False),
        })

    async def close(self, code: int = 1000) -> None:
        """Close a connection or reject its opening handshake."""
        await self._send({"type": "websocket.close", "code": code})
        self.connected = False


class Buffering(Enum):
    """Classify requests before reading any saved content."""

    NONE = auto()
    PREPARED = auto()
    CUSTOM = auto()


class Website:
    """Serve saved pages with isolated routing and explicit startup."""

    def __init__(
        self,
        http: FastAPI,
        *,
        buffering: Callable[[Request], Buffering],
        validate: Callable[[Request], Response | None],
        policy: Callable[[Request, Response], Response],
        socket: Callable[[LiveSocket], Awaitable[None]],
    ) -> None:
        """Bind views, transport policy and service observers."""
        self.http = http
        self.state = http.state
        self._buffering = buffering
        self._buffered_slots = asyncio.BoundedSemaphore(_MAX_BUFFERED_REQUESTS)
        self._custom_slots = asyncio.BoundedSemaphore(
            _MAX_BUFFERED_REQUESTS - 1
        )
        self._validate = validate
        self._policy = policy
        self._socket = socket

    async def __call__(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        """Dispatch HTTP, subscriptions and service lifecycle events."""
        if scope["type"] == "lifespan":
            await self.http(scope, receive, send)
        elif scope["type"] == "websocket":
            await self._socket(LiveSocket(scope, receive, send))
        elif scope["type"] == "http":
            with suppress(OSError, ClientDisconnect):
                await self._bounded_http(scope, receive, send)

    async def _bounded_http(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        """Validate read-only input and send bounded responses."""
        request = Request(scope, receive)
        rejection = self._validate(request)
        if rejection is not None:
            await self._policy(request, rejection)(scope, receive, send)
            return

        size = 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            size += len(message.get("body", b""))
            if size > _MAX_BODY_BYTES:
                response = self._policy(
                    request,
                    JSONResponse(
                        {"error": HTTPStatus.REQUEST_ENTITY_TOO_LARGE.phrase},
                        status_code=HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                    ),
                )
                await response(scope, receive, send)
                return
            if not message.get("more_body", False):
                break

        async def send_chunks(message: Message) -> None:
            """Send large response bodies in bounded chunks."""
            body = message.get("body", b"")
            if len(body) <= _RESPONSE_CHUNK_BYTES:
                await send(message)
                return
            for start in range(0, len(body), _RESPONSE_CHUNK_BYTES):
                end = start + _RESPONSE_CHUNK_BYTES
                await send({
                    **message,
                    "body": body[start:end],
                    "more_body": end < len(body)
                    or message.get("more_body", False),
                })

        await self._dispatch(request, receive, send_chunks)

    async def _dispatch(
        self, request: Request, receive: Receive, send: Send
    ) -> None:
        """Keep one delivery slot available for prepared views."""
        mode = self._buffering(request)
        if mode is Buffering.NONE:
            await self.http(request.scope, receive, send)
            return

        # Wait for custom capacity before taking a shared delivery slot.
        admission = (
            self._custom_slots if mode is Buffering.CUSTOM else nullcontext()
        )
        async with admission, self._buffered_slots:
            if not await request.is_disconnected():
                await self.http(request.scope, receive, send)
