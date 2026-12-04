"""The routes of the control service. On the links' door (mutual TLS) every caller is named by its certificate, a
node also by its address; the entry's own door (loopback, a token) is for the exits service and the deploy."""
from __future__ import annotations

from http import HTTPStatus
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response

from .errors import Forbidden
from .factory import get_service
from .identity import Caller, CallerKind
from .models import DIGEST_LENGTH, Accepted, DnsAnswer, Health, NodeReport, NodesAnswer, NodeState, Signed, SignRequest
from .service import ControlService

Service = Annotated[ControlService, Depends(get_service)]

router = APIRouter(prefix="/v1")
local_router = APIRouter(prefix="/v1")


def caller_of(request: Request) -> Caller:
    caller = Caller.of_scope(request.scope)
    if caller is None:
        raise Forbidden("сертификат не называет ни узел, ни панель")
    return caller


def node_index(request: Request, service: Service) -> int:
    """The number of the node asking: its certificate's name, asking from its own link's address."""
    caller = caller_of(request)
    if caller.kind is not CallerKind.NODE or caller.index is None:
        raise Forbidden("это может спросить только узел")
    expected = service.link_address(caller.index)
    source = request.client.host if request.client else None
    if expected is None or source != str(expected):
        raise Forbidden(f"узел {caller.index} спрашивает не со своего адреса в туннеле")
    return caller.index


def panel(request: Request) -> Caller:
    caller = caller_of(request)
    if caller.kind is not CallerKind.PANEL:
        raise Forbidden("список узлов — только для панели")
    return caller


NodeIndex = Annotated[int, Depends(node_index)]
Panel = Annotated[Caller, Depends(panel)]


@router.get("/state", response_model=NodeState, responses={HTTPStatus.NOT_MODIFIED.value: {"description": "The version is still `since`"}})
async def state(index: NodeIndex, service: Service, since: Annotated[str | None, Query(max_length=DIGEST_LENGTH)] = None) -> NodeState | Response:
    found = await service.state_since(index, since)
    if found is None:
        return Response(status_code=HTTPStatus.NOT_MODIFIED)
    return found


@router.post("/report")
async def report(body: NodeReport, index: NodeIndex, service: Service) -> Accepted:
    return await service.report(index, body)


@router.get("/nodes")
async def nodes(_: Panel, service: Service) -> NodesAnswer:
    return service.nodes()


# ── the entry's own door ─────────────────────────────────────────────────────

@local_router.get("/health")
async def health(service: Service) -> Health:
    return service.health()


@local_router.post("/sign")
async def sign(body: SignRequest, service: Service) -> Signed:
    return await service.sign(body)


@local_router.get("/nodes")
async def local_nodes(service: Service) -> NodesAnswer:
    return service.nodes()


@local_router.get("/dns")
async def local_dns(service: Service) -> DnsAnswer:
    return service.dns()
