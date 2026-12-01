"""The application of the control service."""
from __future__ import annotations

from http import HTTPStatus

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from awgscale.service.errors import Down
from awgscale.service.http import on_down, refusal

from .api import router
from .errors import Forbidden


async def on_forbidden(_: Request, error: Exception) -> JSONResponse:
    """The caller is not who may ask this: 403 and why."""
    return refusal(HTTPStatus.FORBIDDEN, str(error))


# no description of the API is served: only the nodes and the panel ask, each with its certificate
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)
app.add_exception_handler(Forbidden, on_forbidden)
app.add_exception_handler(Down, on_down)
app.include_router(router)
