"""The exits service as the commands of this package ask it."""
from __future__ import annotations

from pydantic import SecretStr

from awgscale.core.nodes import ExitRole, NodeMode
from awgscale.exits.models import AgentsAnswer

from ..clients.exits import AddBody, ExitsClient, ModeBody, Registry, RemoveBody, RoleBody, UpdateBody
from ..clients.http import ServiceDown, ServiceRefused
from ..errors import Refused
from ..ports import Outcome

REGISTRY_TIMEOUT = 30.0
AGENTS_TIMEOUT = 15.0                  # the exits service asks control for at most 5 s of it
JOB_TIMEOUT = 40.0


def _away(error: ServiceDown) -> str:
    """What to say of a service that gave no answer one could use."""
    return "сервис выходов сейчас не может выполнить запрос" if error.status else "сервис выходов не отвечает"


class ExitsService:
    """The exits service behind its client."""

    def __init__(self, client: ExitsClient) -> None:
        self.__client = client

    async def registry(self) -> Registry:
        try:
            return await self.__client.registry(REGISTRY_TIMEOUT)
        except ServiceRefused as e:
            raise Refused(str(e)) from None
        except ServiceDown as e:
            raise Refused(_away(e)) from None

    async def add(self, index: int, name: str, weight: int, address: str, ssh_port: int, password: SecretStr | None) -> Outcome:
        body = AddBody(index=index, name=name, weight=weight, address=address, ssh_port=ssh_port, password=password)
        try:
            await self.__client.add(body, JOB_TIMEOUT)
        except ServiceRefused as e:
            return Outcome(False, str(e))
        except ServiceDown as e:
            return Outcome(False, _away(e))
        return Outcome(True)

    async def remove(self, index: int, iface: str, name: str) -> Outcome:
        try:
            await self.__client.remove(RemoveBody(index=index, iface=iface, name=name), JOB_TIMEOUT)
        except ServiceRefused as e:
            return Outcome(False, str(e))
        except ServiceDown as e:
            return Outcome(False, _away(e))
        return Outcome(True)

    async def update(self, index: int, reboot: bool, name: str) -> Outcome:
        try:
            await self.__client.update(UpdateBody(index=index, reboot=reboot, name=name), JOB_TIMEOUT)
        except ServiceRefused as e:
            return Outcome(False, str(e))
        except ServiceDown as e:
            return Outcome(False, _away(e))
        return Outcome(True)

    async def mode(self, index: int, mode: NodeMode, name: str) -> bool:
        try:
            moded = await self.__client.mode(ModeBody(index=index, mode=mode, name=name), JOB_TIMEOUT)
        except ServiceRefused as e:
            raise Refused(str(e)) from None
        except ServiceDown as e:
            raise Refused(_away(e)) from None
        return moded.started

    async def role(self, index: int, role: ExitRole, name: str) -> None:
        try:
            await self.__client.role(RoleBody(index=index, role=role, name=name), JOB_TIMEOUT)
        except ServiceRefused as e:
            raise Refused(str(e)) from None
        except ServiceDown as e:
            raise Refused(_away(e)) from None

    async def agents(self) -> AgentsAnswer:
        try:
            return await self.__client.agents(AGENTS_TIMEOUT)
        except ServiceRefused as e:
            raise Refused(str(e)) from None
        except ServiceDown as e:
            raise Refused(_away(e)) from None
