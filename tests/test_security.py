"""Security middleware and rate limiter, exercised directly at the ASGI level."""

from __future__ import annotations

import json
import logging
from typing import Any

import pytest

from app.config import Settings
from app.main import create_app
from app.security import (
    HIDE_QUERY_STRINGS,
    BodySizeLimitMiddleware,
    HideQueryStrings,
    RateLimitMiddleware,
    SecurityHeadersMiddleware,
    SlidingWindowRateLimiter,
)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


async def ok_app(scope: dict[str, Any], receive: Any, send: Any) -> None:
    if scope["type"] == "http":
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})


async def call(app: Any, scope: dict[str, Any]) -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    await app(scope, receive, send)
    return sent


def http_scope(
    path: str = "/api/air", headers: list[tuple[bytes, bytes]] | None = None, **extra: Any
) -> dict[str, Any]:
    return {
        "type": "http",
        "path": path,
        "headers": headers or [],
        "client": ("10.0.0.1", 1234),
        **extra,
    }


def test_rate_limiter_sliding_window() -> None:
    clock = Clock()
    limiter = SlidingWindowRateLimiter(2, 60, clock=clock)
    assert limiter.hit("a") is None
    clock.now += 10
    assert limiter.hit("a") is None
    assert limiter.hit("a") == pytest.approx(50)  # until the first hit leaves the window
    assert limiter.hit("b") is None  # other clients are unaffected
    clock.now += 50
    assert limiter.hit("a") is None


def test_rate_limiter_memory_is_bounded() -> None:
    limiter = SlidingWindowRateLimiter(1, 60, max_keys=3, clock=Clock())
    for key in "abcde":
        limiter.hit(key)
    assert list(limiter._hits) == ["c", "d", "e"]


@pytest.mark.parametrize(("limit", "window"), [(0, 60), (5, 0)])
def test_rate_limiter_rejects_invalid_configuration(limit: int, window: float) -> None:
    with pytest.raises(ValueError):
        SlidingWindowRateLimiter(limit, window)


async def test_rate_limit_scope_rules() -> None:
    clock = Clock()
    middleware = RateLimitMiddleware(
        ok_app,
        general=SlidingWindowRateLimiter(1, 60, clock=clock),
        expensive=SlidingWindowRateLimiter(1, 60, clock=clock),
    )
    for path in ("/", "/js/app.js", "/api/health", "/api/health"):
        assert (await call(middleware, http_scope(path)))[0]["status"] == 200
    assert (await call(middleware, http_scope("/api/air", client=None)))[0]["status"] == 200
    blocked = await call(middleware, http_scope("/api/air", client=None))
    assert blocked[0]["status"] == 429
    assert (b"retry-after", b"60") in blocked[0]["headers"]
    assert json.loads(blocked[1]["body"])["detail"].startswith("Too many requests")


async def test_body_limit_rejects_bad_content_length() -> None:
    middleware = BodySizeLimitMiddleware(ok_app, max_bytes=10)
    bogus = await call(middleware, http_scope(headers=[(b"content-length", b"-1")]))
    assert bogus[0]["status"] == 400
    huge = await call(middleware, http_scope(headers=[(b"content-length", b"11")]))
    assert huge[0]["status"] == 413
    fine = await call(middleware, http_scope(headers=[(b"content-length", b"10")]))
    assert fine[0]["status"] == 200


@pytest.mark.parametrize(
    "middleware",
    [
        SecurityHeadersMiddleware(ok_app),
        BodySizeLimitMiddleware(ok_app, max_bytes=1),
        RateLimitMiddleware(
            ok_app,
            general=SlidingWindowRateLimiter(1),
            expensive=SlidingWindowRateLimiter(1),
        ),
    ],
)
async def test_non_http_scopes_pass_through(middleware: Any) -> None:
    assert await call(middleware, {"type": "lifespan", "path": "/api/air"}) == []


def test_access_logs_leave_out_searches_and_coordinates() -> None:
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',  # uvicorn's access-log format
        ("203.0.113.9:5000", "GET", "/api/air?latitude=12.93&longitude=80.1", "1.1", 200),
        None,
    )
    assert HideQueryStrings().filter(record)
    assert record.getMessage() == '203.0.113.9:5000 - "GET /api/air HTTP/1.1" 200'
    plain = logging.LogRecord("x", logging.INFO, __file__, 1, "no arguments", None, None)
    assert HideQueryStrings().filter(plain)
    assert plain.getMessage() == "no arguments"


def test_the_app_keeps_urls_out_of_its_logs() -> None:
    settings = Settings(_env_file=None, llm_provider="none", environment="test")  # type: ignore[call-arg]
    create_app(settings)
    create_app(settings)
    assert logging.getLogger("uvicorn.access").filters.count(HIDE_QUERY_STRINGS) == 1
    # httpx logs every upstream URL at INFO, searches and coordinates included.
    assert logging.getLogger("httpx").getEffectiveLevel() == logging.WARNING
