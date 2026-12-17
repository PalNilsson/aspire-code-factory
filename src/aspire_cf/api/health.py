"""Liveness and readiness probes. The only routes without authentication.

``/healthz`` answers while the process can serve requests. ``/readyz`` answers
200 only when every registered readiness check passes; components (the
database, later) register their own checks. Responses carry no version or
configuration details.
"""

import logging
from collections.abc import Callable

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

log = logging.getLogger(__name__)

ReadinessCheck = Callable[[], bool]


class Readiness:
    """Named checks that must all pass before the service takes traffic."""

    def __init__(self) -> None:
        self._checks: dict[str, ReadinessCheck] = {}

    def register(self, name: str, check: ReadinessCheck) -> None:
        if name in self._checks:
            raise ValueError(f"readiness check {name!r} already registered")
        self._checks[name] = check

    def evaluate(self) -> dict[str, bool]:
        results: dict[str, bool] = {}
        for name, check in self._checks.items():
            try:
                results[name] = bool(check())
            except Exception:
                log.warning("readiness check %s raised", name, exc_info=True)
                results[name] = False
        return results


router = APIRouter(include_in_schema=False)


@router.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/readyz")
def readyz(request: Request) -> JSONResponse:
    readiness: Readiness = request.app.state.readiness
    results = readiness.evaluate()
    ready = bool(results) and all(results.values())
    return JSONResponse(
        status_code=200 if ready else 503,
        content={
            "status": "ready" if ready else "not_ready",
            "checks": {name: "ok" if ok else "failed" for name, ok in results.items()},
        },
    )
