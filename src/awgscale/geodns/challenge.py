"""The door Traefik hands its ACME DNS-01 values in at (lego's "httpreq" provider, its default mode):
POST /present and POST /cleanup with {"fqdn": "_acme-challenge.<zone>.", "value": "…"}. Loopback only,
and only for the challenge name of the zone this entry answers alone."""
from __future__ import annotations

from functools import lru_cache
from http import HTTPStatus
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from .own import CHALLENGE_LABEL, Challenges
from .settings import get_settings

VALUE_MAX = 128


class Challenge(BaseModel):
    fqdn: str = Field(max_length=260, description="The challenge's name, with or without the final dot")
    value: str = Field(min_length=1, max_length=VALUE_MAX, pattern=r"^[A-Za-z0-9_-]+$", description="The TXT value (base64url of a digest)")


class Done(BaseModel):
    ok: bool = Field(default=True, description="Always true: a refusal has another shape")


@lru_cache
def get_challenges() -> Challenges:
    """The values the own zone's challenge name carries: one store, shared with the responder."""
    return Challenges()


Store = Annotated[Challenges, Depends(get_challenges)]


def checked(challenge: Challenge) -> str:
    expected = f"{CHALLENGE_LABEL}.{get_settings().own_zone.lower().strip('.')}"
    if not get_settings().own_zone or challenge.fqdn.lower().rstrip(".") != expected:
        raise HTTPException(HTTPStatus.FORBIDDEN, "not this zone's challenge")
    return challenge.value


router = APIRouter()


@router.post("/present")
async def present(challenge: Challenge, challenges: Store) -> Done:
    challenges.present(checked(challenge))
    return Done()


@router.post("/cleanup")
async def cleanup(challenge: Challenge, challenges: Store) -> Done:
    challenges.cleanup(checked(challenge))
    return Done()


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(router)
