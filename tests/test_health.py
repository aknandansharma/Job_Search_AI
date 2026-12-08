"""Phase 6: /health, the embedded server, JSON logs and the AI usage warning."""

from __future__ import annotations

import asyncio
import json
import logging
import socket
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
from fastapi.testclient import TestClient

from app.config import get_settings
from app.health import HealthServer, create_app
from app.logging_setup import JsonFormatter
from app.main import MONGO_CLIENT_KEY, make_health_check
from app.services.ai_client import AIClient
from app.services.container import SERVICES_KEY
from tests.fakes import FakeDB, make_services


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def ok_check():
    return {"status": "ok"}


def test_health_endpoint_status_codes():
    assert TestClient(create_app(ok_check)).get("/health").status_code == 200

    async def degraded():
        return {"status": "degraded", "mongo": "unreachable"}

    response = TestClient(create_app(degraded)).get("/health")
    assert response.status_code == 503 and response.json()["mongo"] == "unreachable"
    assert TestClient(create_app(ok_check)).get("/docs").status_code == 404  # no API docs exposed


async def test_embedded_server_serves_and_stops():
    port = free_port()
    server = HealthServer(create_app(ok_check), "127.0.0.1", port)
    server.start()
    async with httpx.AsyncClient() as client:
        for _ in range(50):
            try:
                response = await client.get(f"http://127.0.0.1:{port}/health")
                break
            except httpx.ConnectError:
                await asyncio.sleep(0.05)
    assert response.status_code == 200 and server.running
    await server.stop()
    assert not server.running


async def test_port_in_use_does_not_stop_the_bot(caplog):
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        server = HealthServer(create_app(ok_check), "127.0.0.1", port)
        server.start()
        await server._task  # finishes with a warning instead of raising SystemExit
    assert "could not start" in caplog.text
    await server.stop()


async def test_health_check_reports_parts():
    services = make_services(FakeDB())
    mongo = SimpleNamespace(admin=SimpleNamespace(command=AsyncMock(return_value={"ok": 1})))
    application = SimpleNamespace(bot_data={MONGO_CLIENT_KEY: mongo, SERVICES_KEY: services},
                                  updater=SimpleNamespace(running=True))
    body = await make_health_check(application)()
    assert body["status"] == "ok" and body["gmail"] == "off" and body["last_job_search"] is None

    mongo.admin.command = AsyncMock(side_effect=OSError("down"))
    application.updater.running = False
    body = await make_health_check(application)()
    assert body == {"status": "degraded", "telegram": "stopped", "mongo": "unreachable",
                    "uptime_seconds": body["uptime_seconds"]}


def test_json_logs_mask_secrets():
    formatter = JsonFormatter(["sup3r-secret"])
    record = logging.LogRecord("app", logging.INFO, __file__, 1, "token is %s", ("sup3r-secret",), None)
    entry = json.loads(formatter.format(record))
    assert entry["message"] == "token is ***" and entry["level"] == "INFO" and entry["logger"] == "app"


async def test_ai_usage_warning_at_80_and_100_percent_only():
    services = make_services(FakeDB())
    client = AIClient(get_settings().model_copy(update={"ai_daily_limit": 5}), services.state)
    notify = AsyncMock()
    client.set_limit_alert(notify)
    for _ in range(7):
        await client._count_call()
    texts = [c.args[0] for c in notify.await_args_list]
    assert len(texts) == 2
    assert "AI calls today: 4, at 80% of" in texts[0] and "AI calls today: 5, reached" in texts[1]
