"""The application of the control service."""
from __future__ import annotations

from http import HTTPStatus

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from awgscale.service.errors import Down, Refused
from awgscale.service.http import BearerTokenMiddleware, on_down, on_refused, refusal

from .api import local_router, router
from .errors import Forbidden
from .settings import get_settings


async def on_forbidden(_: Request, error: Exception) -> JSONResponse:
    """The caller is not who may ask this: 403 and why."""
    return refusal(HTTPStatus.FORBIDDEN, str(error))


# no description of the API is served: only the nodes and the panel ask, each with its certificate
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)
app.add_exception_handler(Forbidden, on_forbidden)
app.add_exception_handler(Down, on_down)
app.include_router(router)

# the entry's own door: loopback, behind the token the exits service and the deploy present
local_app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)
local_app.add_middleware(BearerTokenMiddleware, token_file=get_settings().token_file)
local_app.add_exception_handler(Refused, on_refused)
local_app.add_exception_handler(Down, on_down)
local_app.include_router(local_router)
