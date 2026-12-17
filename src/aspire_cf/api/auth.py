"""Bearer-token authentication for every API route except the probes.

A single static token for now; human sign-in (OIDC) arrives with Kubernetes
(docs/architecture.md). There is deliberately no switch to turn this off.
"""

import hmac
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from aspire_cf.settings import Settings

_bearer = HTTPBearer(auto_error=False)


def require_token(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> None:
    settings: Settings = request.app.state.settings
    expected = settings.api_token.get_secret_value().encode()
    supplied = credentials.credentials.encode() if credentials else b""
    if not hmac.compare_digest(supplied, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )
