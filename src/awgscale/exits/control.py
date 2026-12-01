"""Control's own door on the entry (loopback, a token), as the exits service asks it: it signs the certificate of a
node this service installs, and says what each node last reported. The CA's key stays in control's volume."""
from __future__ import annotations

from datetime import datetime
from http import HTTPStatus

import httpx
from pydantic import ValidationError

from awgscale.control.models import NodesAnswer, Signed, SignRequest

from .errors import Failed
from .settings import ExitsSettings

SIGN_PATH = "/v1/sign"
NODES_PATH = "/v1/nodes"
BEARER = "Bearer "
CONTROL_TIMEOUT = 30.0
ERROR_LENGTH = 200


class ControlDoor:
    def __init__(self, settings: ExitsSettings) -> None:
        self.__settings = settings

    async def __ask(self, method: str, path: str, body: str | None = None, timeout: float = CONTROL_TIMEOUT) -> httpx.Response:
        """One request with the token. Raises Failed when control is not there or turns it down."""
        settings = self.__settings
        try:
            token = settings.control_token_file.read_text().strip()
        except OSError:
            raise Failed("токена для control на входе нет — выложите стек с control (stack/deploy.sh control)") from None
        headers = {"Authorization": BEARER + token, "content-type": "application/json"}
        try:
            async with httpx.AsyncClient(base_url=settings.control_url, timeout=timeout) as client:
                answer = await client.request(method, path, content=body, headers=headers)
        except httpx.HTTPError as e:
            raise Failed(f"control на входе не отвечает ({type(e).__name__}) — он запущен? (stack/deploy.sh control)") from None
        if answer.status_code == HTTPStatus.UNAUTHORIZED:
            raise Failed("control на входе не принял токен — выложите стек с control заново (stack/deploy.sh control)")
        if answer.status_code != HTTPStatus.OK:
            try:
                said = str(answer.json().get("error", ""))
            except ValueError:
                said = answer.text
            raise Failed(f"control ответил {answer.status_code}: {said[:ERROR_LENGTH]}")
        return answer

    async def sign(self, index: int, request: str) -> Signed:
        """The certificate of node `index` for its request, and control's CA. Raises Failed."""
        answer = await self.__ask("POST", SIGN_PATH, SignRequest(index=index, request=request).model_dump_json())
        try:
            return Signed.model_validate_json(answer.content)
        except ValidationError:
            raise Failed("ответ control на подпись сертификата не по форме") from None

    async def nodes(self, timeout: float = CONTROL_TIMEOUT) -> NodesAnswer:
        """Every node as control knows it: the version compiled for it and its last report. Raises Failed."""
        answer = await self.__ask("GET", NODES_PATH, timeout=timeout)
        try:
            return NodesAnswer.model_validate_json(answer.content)
        except ValidationError:
            raise Failed("ответ control со списком узлов не по форме") from None

    async def reported(self, index: int) -> datetime | None:
        """When node `index` last reported to control; None before its first report. Raises Failed."""
        nodes = await self.nodes()
        return next((node.reported for node in nodes.nodes if node.index == index), None)
