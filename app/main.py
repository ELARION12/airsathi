"""FastAPI application: JSON API under ``/api`` plus the accessible single-page UI.

Run locally with ``uvicorn app.main:app --reload``. ``create_app`` accepts settings and
pre-built services so tests can run the full HTTP stack against mocked upstreams.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Annotated

import httpx
from fastapi import Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app import __version__
from app.config import Settings, get_settings
from app.domain.factors import ASSUMPTIONS
from app.domain.report import AirQualityError
from app.schemas import (
    AirReport,
    AskRequest,
    AskResponse,
    AssumptionOut,
    HealthResponse,
    Location,
    Place,
    PlanRequest,
    PlanResponse,
    Point,
    SpeechRequest,
)
from app.security import (
    HIDE_QUERY_STRINGS,
    BodySizeLimitMiddleware,
    RateLimitMiddleware,
    SecurityHeadersMiddleware,
    SlidingWindowRateLimiter,
)
from app.services.air_quality import AirQualityService
from app.services.geocoding import GeocodingError, GeocodingService
from app.services.llm import build_llm_client
from app.services.planner import PlannerService
from app.services.speech import SpeechError, SpeechService
from app.textutil import clean_text

logger = logging.getLogger("aircompass")

STATIC_DIR = Path(__file__).parent / "static"
ASSUMPTION_LIST = [AssumptionOut(**asdict(a)) for a in ASSUMPTIONS]


@dataclass(frozen=True, slots=True)
class Services:
    geocoder: GeocodingService
    planner: PlannerService
    speech: SpeechService


def get_services(request: Request) -> Services:
    services: Services = request.app.state.services
    return services


ServicesDep = Annotated[Services, Depends(get_services)]


def create_app(settings: Settings | None = None, *, services: Services | None = None) -> FastAPI:
    settings = settings or get_settings()
    logging.basicConfig(
        level=settings.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    # Keep searches and coordinates out of the logs: uvicorn logs the URL of every request and
    # httpx the URL of every upstream call, query string included.
    logging.getLogger("uvicorn.access").addFilter(HIDE_QUERY_STRINGS)  # added once, however often
    logging.getLogger("httpx").setLevel(logging.WARNING)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if services is not None:  # injected by tests
            app.state.services = services
            yield
            return
        async with httpx.AsyncClient(
            headers={"User-Agent": f"AirCompass/{__version__}"},
            timeout=settings.http_timeout_seconds,
            limits=httpx.Limits(max_connections=50, max_keepalive_connections=20),
        ) as client:
            llm = build_llm_client(settings)
            air = AirQualityService(
                client,
                cache_ttl=settings.air_cache_ttl_seconds,
                timeout=settings.http_timeout_seconds,
            )
            app.state.services = Services(
                geocoder=GeocodingService(
                    client,
                    cache_ttl=settings.geocode_cache_ttl_seconds,
                    timeout=settings.http_timeout_seconds,
                ),
                planner=PlannerService(air, llm, cache_ttl=settings.plan_cache_ttl_seconds),
                speech=SpeechService(
                    cache_ttl=settings.plan_cache_ttl_seconds,
                    client=client,
                    gemini_key=(
                        settings.gemini_api_key.get_secret_value()
                        if settings.gemini_api_key
                        else None
                    ),
                ),
            )
            try:
                yield
            finally:
                if llm is not None:
                    await llm.aclose()

    app = FastAPI(
        title="AirCompass - Urban Air Quality Assistant",
        version=__version__,
        description="GenAI-powered, impact-quantified guidance for families facing winter smog.",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )

    # Middleware: the last added runs first (outermost).
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=settings.max_body_bytes)
    app.add_middleware(
        RateLimitMiddleware,
        general=SlidingWindowRateLimiter(settings.rate_limit_per_minute),
        expensive=SlidingWindowRateLimiter(settings.genai_rate_limit_per_minute),
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_host_list)
    app.add_middleware(SecurityHeadersMiddleware, hsts=settings.is_production)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_: Request, exc: RequestValidationError) -> JSONResponse:
        # Report where and why, but never echo the submitted values back: they may be huge,
        # sensitive, or not JSON-serialisable at all (e.g. NaN).
        errors = [
            {
                "loc": [str(part) for part in error.get("loc", ())],
                "msg": str(error.get("msg", "Invalid value")),
                "type": str(error.get("type", "value_error")),
            }
            for error in exc.errors()
        ]
        return JSONResponse(status_code=422, content={"detail": errors})

    @app.exception_handler(AirQualityError)
    async def air_quality_unavailable(_: Request, exc: AirQualityError) -> JSONResponse:
        logger.warning("Air-quality error: %s", exc)
        return JSONResponse(
            status_code=502,
            content={"detail": "Live air-quality data is unavailable right now. Please try again."},
        )

    @app.exception_handler(GeocodingError)
    async def geocoding_unavailable(_: Request, exc: GeocodingError) -> JSONResponse:
        logger.warning("Geocoding error: %s", exc)
        return JSONResponse(
            status_code=502,
            content={"detail": "Place search is unavailable right now. Please try again."},
        )

    @app.exception_handler(SpeechError)
    async def speech_unavailable(_: Request, exc: SpeechError) -> JSONResponse:
        logger.warning("Speech error: %s", exc)
        return JSONResponse(
            status_code=503,
            content={"detail": "This server can't read the plan aloud right now."},
        )

    @app.get("/api/health", tags=["meta"])
    async def health(services: ServicesDep) -> HealthResponse:
        return HealthResponse(
            status="ok", version=__version__, llm_provider=services.planner.provider
        )

    @app.get("/api/geocode", tags=["air"])
    async def geocode(
        services: ServicesDep, q: Annotated[str, Query(min_length=2, max_length=100)]
    ) -> list[Place]:
        """Search places by name: states, districts, sub-districts, cities, towns and villages."""
        query = clean_text(q, max_length=100)
        if len(query) < 2:
            return []
        return await services.geocoder.search(query)

    @app.get("/api/reverse", tags=["air"])
    async def reverse(services: ServicesDep, point: Annotated[Point, Query()]) -> Place:
        """Name the neighbourhood, sub-district, district and state around a point.

        Used by "Use my current location". The point is rounded to about 100 m first.
        """
        return await services.geocoder.reverse(point.latitude, point.longitude)

    @app.get("/api/air", tags=["air"])
    async def air(services: ServicesDep, location: Annotated[Location, Query()]) -> AirReport:
        """Current air quality, 24-hour forecast, cleanest and smoggiest windows."""
        return await services.planner.air_report(location)

    @app.post("/api/plan", tags=["assistant"])
    async def plan(services: ServicesDep, body: PlanRequest) -> PlanResponse:
        """Personalised daily plan with the quantified impact of every recommendation."""
        return await services.planner.plan(body)

    @app.post("/api/ask", tags=["assistant"])
    async def ask(services: ServicesDep, body: AskRequest) -> AskResponse:
        """Free-form question answered with live local conditions as context."""
        return await services.planner.ask(body)

    @app.post(
        "/api/speech",
        tags=["assistant"],
        response_class=Response,
        responses={200: {"content": {"audio/wav": {}}, "description": "The text read aloud."}},
    )
    async def speech(services: ServicesDep, body: SpeechRequest) -> Response:
        """Read text aloud (WAV), for browsers with no voice for its language."""
        audio = await services.speech.speak(body.text, body.language)
        return Response(audio, media_type="audio/wav")

    @app.get("/api/assumptions", tags=["meta"])
    async def assumptions() -> list[AssumptionOut]:
        """Every constant behind the impact numbers, with its source."""
        return ASSUMPTION_LIST

    app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
    return app


app = create_app()
