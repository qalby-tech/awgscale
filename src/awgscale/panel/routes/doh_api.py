"""DoH codes for the owner's shop (a landing page, a Telegram bot): it presents an API key and
issues, lists, changes, closes, reopens, extends and removes codes, and reads their use by day.
It keeps its own book of customers and payments; the codes are the smart-DNS ones (dnsgate reads
them), the same the panel lists under /api/dns. Through this door only the codes made through it
are seen: the admin's own ones are not there for the shop. Traefik opens it to the world."""
from __future__ import annotations

from datetime import timedelta
from http import HTTPStatus
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException

from awgscale.agent.commands import Command
from awgscale.agent.dns.models import DeviceSource
from awgscale.agent.dns.service import NO_SUCH_DEVICE
from awgscale.core.clock import utc_now

from ..agent import AgentAnswer
from ..arguments import checked_name, packed
from ..deps import DOH_AUTHED, Agent, Body, PanelJSON, Settings, relay
from ..models import DohChangeRequest, DohExtendRequest, DohIssued, DohIssueRequest
from ..settings import PanelSettings

router = APIRouter(prefix="/api/doh")

ONLY_OURS = {"only": DeviceSource.API.value}
NO_SUCH_CODE = "нет такого кода"
NOT_FOR_THE_SHOP = frozenset({"ip"})          # a buyer's last address stays with the admin


def doh_url(settings: PanelSettings, token: str) -> str:
    base = f"https://{settings.domain}" if settings.domain else ""
    return f"{base}/dns-query/{token}"


def ours(answer: AgentAnswer, settings: PanelSettings) -> list[dict[str, Any]]:
    """The shop's codes out of dns-list, each with its DoH address."""
    devices = answer.get("devices", [])
    return [
        {**{key: value for key, value in device.items() if key not in NOT_FOR_THE_SHOP}, "doh_url": doh_url(settings, str(device.get("token", "")))}
        for device in devices
        if device.get("source") == DeviceSource.API
    ]


def answered(answer: AgentAnswer) -> PanelJSON:
    """The agent's answer; a name it does not know (or that is not the shop's) is 404."""
    if not answer.get("ok") and answer.get("error") == NO_SUCH_DEVICE:
        return PanelJSON({"ok": False, "error": NO_SUCH_CODE}, HTTPStatus.NOT_FOUND)
    return relay(answer)


async def changed(agent: Agent, name: str, changes: dict[str, Any]) -> PanelJSON:
    payload = {**changes, **ONLY_OURS}
    return answered(await agent.call(Command.DNS_UPDATE, checked_name(name), packed(payload), timeout=30))


@router.get("/codes", dependencies=DOH_AUTHED)
async def codes(agent: Agent, settings: Settings, customer: str | None = None) -> PanelJSON:
    """The shop's codes; `customer` narrows them to one buyer."""
    answer = await agent.call(Command.DNS_LIST, timeout=30)
    if not answer.get("ok"):
        return relay(answer, HTTPStatus.BAD_GATEWAY)
    devices = [device for device in ours(answer, settings) if customer is None or device.get("customer") == customer]
    return PanelJSON({"ok": True, "devices": devices})


@router.get("/codes/{name}", dependencies=DOH_AUTHED)
async def code(name: str, agent: Agent, settings: Settings) -> PanelJSON:
    checked_name(name)
    answer = await agent.call(Command.DNS_LIST, timeout=30)
    if not answer.get("ok"):
        return relay(answer, HTTPStatus.BAD_GATEWAY)
    for device in ours(answer, settings):
        if device.get("name") == name:
            return PanelJSON({"ok": True, **device})
    raise HTTPException(HTTPStatus.NOT_FOUND, NO_SUCH_CODE)


@router.get("/codes/{name}/usage", dependencies=DOH_AUTHED)
async def usage(name: str, agent: Agent) -> PanelJSON:
    """The code's use by day (UTC): requests, and the bytes the proxy carried (approximate)."""
    return answered(await agent.call(Command.DNS_USAGE, checked_name(name), packed(ONLY_OURS), timeout=30))


@router.post("/issue", dependencies=DOH_AUTHED)
async def issue(
    request: Annotated[DohIssueRequest, Depends(Body(DohIssueRequest, "имя: латиница, цифры, _ и -, до 32 символов; покупатель, days или expires, ip_limit — по формату"))],
    agent: Agent,
    settings: Settings,
) -> PanelJSON:
    expires = utc_now() + timedelta(days=request.days) if request.days is not None else request.expires
    options: dict[str, Any] = {"source": DeviceSource.API.value}
    if expires is not None:
        options["expires"] = expires.isoformat()
    if request.customer is not None:
        options["customer"] = request.customer
    if request.ip_limit is not None:
        options["ip_limit"] = request.ip_limit
    answer = await agent.call(Command.DNS_ADD, request.name, packed(options), timeout=30)
    if not answer.get("ok"):
        return relay(answer)
    token = str(answer.get("token", ""))
    issued = DohIssued(
        name=str(answer.get("name", request.name)),
        token=token,
        doh_url=doh_url(settings, token),
        expires=expires,
        customer=request.customer,
        ip_limit=request.ip_limit,
    )
    return PanelJSON(issued.model_dump(mode="json"))


@router.patch("/codes/{name}", dependencies=DOH_AUTHED)
async def change(
    name: str,
    request: Annotated[DohChangeRequest, Depends(Body(DohChangeRequest, "покупатель, expires или extend_days, ip_limit — по формату"))],
    agent: Agent,
) -> PanelJSON:
    return await changed(agent, name, request.model_dump(mode="json", include=request.model_fields_set))


@router.post("/codes/{name}/close", dependencies=DOH_AUTHED)
async def close(name: str, agent: Agent) -> PanelJSON:
    return await changed(agent, name, {"closed": True})


@router.post("/codes/{name}/open", dependencies=DOH_AUTHED)
async def reopen(name: str, agent: Agent) -> PanelJSON:
    return await changed(agent, name, {"closed": False})


@router.post("/codes/{name}/extend", dependencies=DOH_AUTHED)
async def extend(name: str, request: Annotated[DohExtendRequest, Depends(Body(DohExtendRequest, "days: от 1"))], agent: Agent) -> PanelJSON:
    return await changed(agent, name, {"extend_days": request.days})


@router.delete("/codes/{name}", dependencies=DOH_AUTHED)
async def revoke(name: str, agent: Agent) -> PanelJSON:
    return answered(await agent.call(Command.DNS_REMOVE, checked_name(name), packed(ONLY_OURS), timeout=30))
