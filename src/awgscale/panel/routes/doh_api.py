"""DoH issuance for the owner's landing app: it presents an API key and asks for
codes, and keeps its own book of customers. The codes are the smart-DNS ones
(dnsgate reads them), the same the panel lists under /api/dns — only this door
is an API key instead of the admin's session, and Traefik opens it to the world."""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from awgscale.agent.commands import Command

from ..agent import AgentAnswer
from ..arguments import checked_name
from ..deps import DOH_AUTHED, Agent, Body, PanelJSON, Settings, relay
from ..models import DeviceRequest, DohIssued

router = APIRouter(prefix="/api/doh")


@router.get("/codes", dependencies=DOH_AUTHED)
async def codes(agent: Agent) -> AgentAnswer:
    return await agent.call(Command.DNS_LIST, timeout=30)


@router.post("/issue", dependencies=DOH_AUTHED)
async def issue(
    request: Annotated[DeviceRequest, Depends(Body(DeviceRequest, "имя: латиница, цифры, _ и -, до 32 символов"))],
    agent: Agent,
    settings: Settings,
) -> PanelJSON:
    answer = await agent.call(Command.DNS_ADD, request.name, timeout=30)
    if not answer.get("ok"):
        return relay(answer)
    token = str(answer.get("token", ""))
    base = f"https://{settings.domain}" if settings.domain else ""
    issued = DohIssued(name=str(answer.get("name", request.name)), token=token, doh_url=f"{base}/dns-query/{token}")
    return PanelJSON(issued.model_dump(mode="json"))


@router.delete("/codes/{name}", dependencies=DOH_AUTHED)
async def revoke(name: str, agent: Agent) -> PanelJSON:
    return relay(await agent.call(Command.DNS_REMOVE, checked_name(name), timeout=30))
