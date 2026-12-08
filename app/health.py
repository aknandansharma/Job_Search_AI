"""GET /health (Phase 6): a small FastAPI app served by uvicorn inside the bot's own event loop.

Docker and uptime monitors call it. It answers 200 when Telegram polling and MongoDB are fine, else 503.
No secrets, chat IDs or mail details are ever included.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable, Iterator
from typing import Any

import uvicorn
from fastapi import FastAPI
from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)

HealthCheck = Callable[[], Awaitable[dict[str, Any]]]


def create_app(check: HealthCheck) -> FastAPI:
    app = FastAPI(title="Job Search AI", docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/health")
    async def health() -> JSONResponse:
        body = await check()
        return JSONResponse(body, status_code=200 if body.get("status") == "ok" else 503)

    return app


class _EmbeddedServer(uvicorn.Server):
    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        # The bot owns Ctrl+C and SIGTERM; it stops this server itself on shutdown.
        yield


class HealthServer:
    def __init__(self, app: FastAPI, host: str, port: int) -> None:
        self.host, self.port = host, port
        config = uvicorn.Config(app, host=host, port=port, log_config=None, log_level="warning",
                                access_log=False, lifespan="off")
        self._server = _EmbeddedServer(config)
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        self._task = asyncio.get_running_loop().create_task(self._run(), name="health-server")

    async def _run(self) -> None:
        try:
            await self._server.serve()
        except (SystemExit, OSError) as exc:  # uvicorn exits if the port is taken; the bot must keep running
            logger.warning("Health check could not start on %s:%s (%s); the bot keeps running without it",
                           self.host, self.port, exc)

    @property
    def running(self) -> bool:
        return self._server.started and self._task is not None and not self._task.done()

    async def stop(self) -> None:
        if self._task is None:
            return
        self._server.should_exit = True
        try:
            await asyncio.wait_for(self._task, timeout=5)
        except (TimeoutError, asyncio.CancelledError):
            self._task.cancel()
