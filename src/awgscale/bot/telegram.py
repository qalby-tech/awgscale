"""The Telegram Bot API, as much of it as the bot uses."""
from __future__ import annotations

import json
import logging
from enum import StrEnum
from typing import Any

import httpx
from pydantic import BaseModel, Field, ValidationError

from .models import Me, Update
from .settings import BotSettings

log = logging.getLogger("awgscale.bot")
# the HTTP client writes the address of every request into the log, and the token is part of the address
for chatty in ("httpx", "httpcore"):
    logging.getLogger(chatty).setLevel(logging.WARNING)

REQUEST_TIMEOUT = 30.0
POLL_MARGIN = 10.0                 # how much longer than Telegram holds a request for updates the bot waits for it
PARSE_MODE = "HTML"
STARS_CURRENCY = "XTR"
ALLOWED_UPDATES = ("message", "callback_query", "pre_checkout_query")


class TelegramError(Exception):
    """Telegram refused, or could not be reached. Its text never carries the request's address: the token is part of it."""


class Method(StrEnum):
    GET_ME = "getMe"
    SET_MY_COMMANDS = "setMyCommands"
    SET_MY_DESCRIPTION = "setMyDescription"
    SET_MY_SHORT_DESCRIPTION = "setMyShortDescription"
    GET_UPDATES = "getUpdates"
    SEND_MESSAGE = "sendMessage"
    SEND_PHOTO = "sendPhoto"
    SEND_DOCUMENT = "sendDocument"
    EDIT_MESSAGE_TEXT = "editMessageText"
    ANSWER_CALLBACK_QUERY = "answerCallbackQuery"
    SEND_INVOICE = "sendInvoice"
    SET_CHAT_MENU_BUTTON = "setChatMenuButton"
    GET_MY_NAME = "getMyName"
    SET_MY_NAME = "setMyName"
    ANSWER_PRE_CHECKOUT_QUERY = "answerPreCheckoutQuery"


class WebApp(BaseModel):
    url: str = Field(description="The page Telegram opens inside itself (https only)")


class Button(BaseModel):
    text: str = Field(description="What the button says")
    callback_data: str | None = Field(default=None, description="What a press brings back to the bot")
    url: str | None = Field(default=None, description="The link a press opens")
    web_app: WebApp | None = Field(default=None, description="The Mini App a press opens (private chats only)")


class Keyboard(BaseModel):
    """Buttons under a message."""

    inline_keyboard: list[list[Button]] = Field(description="The rows of buttons")

    def wire(self) -> dict[str, Any]:
        return self.model_dump(exclude_none=True)


class MenuCommand(BaseModel):
    command: str = Field(description="The command, without the slash")
    description: str = Field(description="What Telegram's menu says about it")


class Attachment(BaseModel):
    name: str = Field(description="The file's name")
    content: bytes = Field(description="The file itself", repr=False)


class Telegram:
    def __init__(self, settings: BotSettings, http: httpx.AsyncClient) -> None:
        self.__settings = settings
        self.__http = http

    def __address(self, method: Method) -> str:
        return f"{self.__settings.api_url}/bot{self.__settings.token().get_secret_value()}/{method.value}"

    async def __call(self, method: Method, timeout: float = REQUEST_TIMEOUT, **request: Any) -> Any:
        """One call. `request` is httpx's own: json=…, or data=… with files=…"""
        try:
            response = await self.__http.post(self.__address(method), timeout=timeout, **request)
            answer = response.json()
        except (httpx.HTTPError, OSError, ValueError) as e:
            raise TelegramError(f"{method.value}: {type(e).__name__}") from None
        if not isinstance(answer, dict) or not answer.get("ok"):
            description = answer.get("description") if isinstance(answer, dict) else None
            raise TelegramError(f"{method.value}: {description or response.status_code}")
        return answer.get("result")

    @staticmethod
    def __text_fields(keyboard: Keyboard | None) -> dict[str, Any]:
        """What every text the bot sends carries: HTML, no link previews, and the buttons when there are any."""
        fields: dict[str, Any] = {"parse_mode": PARSE_MODE, "link_preview_options": {"is_disabled": True}}
        if keyboard is not None:
            fields["reply_markup"] = keyboard.wire()
        return fields

    async def get_me(self) -> Me:
        return Me.model_validate(await self.__call(Method.GET_ME))

    async def set_my_commands(self, commands: list[MenuCommand], chat_id: int | None = None) -> None:
        """The menu of commands: for everybody, or (chat_id) for one chat only."""
        request: dict[str, Any] = {"commands": [command.model_dump() for command in commands]}
        if chat_id is not None:
            request["scope"] = {"type": "chat", "chat_id": chat_id}
        await self.__call(Method.SET_MY_COMMANDS, json=request)

    async def set_my_description(self, description: str, short_description: str) -> None:
        """What Telegram shows of the bot before anyone writes to it."""
        await self.__call(Method.SET_MY_DESCRIPTION, json={"description": description})
        await self.__call(Method.SET_MY_SHORT_DESCRIPTION, json={"short_description": short_description})

    async def set_menu_app(self, text: str, url: str, keep_commands_for: int) -> None:
        """The button by the message field opens this page as the bot's Mini App, for everybody but one chat
        (the admin's), which keeps its menu of commands."""
        await self.__call(Method.SET_CHAT_MENU_BUTTON, json={"menu_button": {"type": "web_app", "text": text, "web_app": {"url": url}}})
        await self.__call(Method.SET_CHAT_MENU_BUTTON, json={"chat_id": keep_commands_for, "menu_button": {"type": "commands"}})

    async def set_name(self, name: str) -> None:
        """The bot's name as Telegram shows it, only when it differs: the change is rate-limited."""
        now = await self.__call(Method.GET_MY_NAME)
        if isinstance(now, dict) and now.get("name") == name:
            return
        await self.__call(Method.SET_MY_NAME, json={"name": name})

    async def get_updates(self, offset: int | None) -> list[Update]:
        """Waits for what was written to the bot; Telegram holds the request open until there is something."""
        hold = self.__settings.poll_seconds
        request: dict[str, Any] = {"timeout": hold, "allowed_updates": list(ALLOWED_UPDATES)}
        if offset is not None:
            request["offset"] = offset
        result = await self.__call(Method.GET_UPDATES, timeout=hold + POLL_MARGIN, json=request)
        return [update for update in map(self.__update, result or []) if update is not None]

    @staticmethod
    def __update(raw: object) -> Update | None:
        """One update as Telegram sent it. An update the bot cannot read still has its
        number — it comes back empty, so it is passed over instead of being sent again for ever."""
        try:
            return Update.model_validate(raw)
        except ValidationError:
            number = raw.get("update_id") if isinstance(raw, dict) else None
            if not isinstance(number, int):
                return None
            log.warning("update %s is not one the bot can read", number)
            return Update(update_id=number)

    async def send_message(self, chat_id: int, text: str, keyboard: Keyboard | None = None) -> None:
        await self.__call(Method.SEND_MESSAGE, json={"chat_id": chat_id, "text": text, **self.__text_fields(keyboard)})

    async def edit_message_text(self, chat_id: int, message_id: int, text: str) -> None:
        await self.__call(Method.EDIT_MESSAGE_TEXT, json={"chat_id": chat_id, "message_id": message_id, "text": text, **self.__text_fields(None)})

    async def answer_callback_query(self, callback_id: str) -> None:
        await self.__call(Method.ANSWER_CALLBACK_QUERY, json={"callback_query_id": callback_id})

    async def __send_file(self, method: Method, field: str, chat_id: int, attachment: Attachment, caption: str, keyboard: Keyboard | None = None) -> None:
        data = {"chat_id": str(chat_id), "caption": caption, "parse_mode": PARSE_MODE}
        if keyboard is not None:
            data["reply_markup"] = json.dumps(keyboard.wire(), ensure_ascii=False)
        await self.__call(method, data=data, files={field: (attachment.name, attachment.content)})

    async def send_photo(self, chat_id: int, photo: Attachment, caption: str, keyboard: Keyboard | None = None) -> None:
        await self.__send_file(Method.SEND_PHOTO, "photo", chat_id, photo, caption, keyboard)

    async def send_invoice(self, chat_id: int, title: str, description: str, payload: str, label: str, stars: int) -> None:
        """An invoice in Telegram Stars (currency XTR: no payment provider)."""
        await self.__call(Method.SEND_INVOICE, json={
            "chat_id": chat_id, "title": title, "description": description, "payload": payload,
            "currency": STARS_CURRENCY, "prices": [{"label": label, "amount": stars}],
        })

    async def answer_pre_checkout_query(self, query_id: str, error: str | None = None) -> None:
        """Yes (no error), or no with the words the buyer sees."""
        request: dict[str, Any] = {"pre_checkout_query_id": query_id, "ok": error is None}
        if error is not None:
            request["error_message"] = error
        await self.__call(Method.ANSWER_PRE_CHECKOUT_QUERY, json=request)

    async def send_document(self, chat_id: int, document: Attachment, caption: str, keyboard: Keyboard | None = None) -> None:
        await self.__send_file(Method.SEND_DOCUMENT, "document", chat_id, document, caption, keyboard)


class Admin:
    """The admin's chat: where everything the bot says by itself goes."""

    def __init__(self, settings: BotSettings, telegram: Telegram) -> None:
        self.__settings = settings
        self.__telegram = telegram

    @property
    def id(self) -> int:
        return self.__settings.admin_id

    async def notify(self, text: str, keyboard: Keyboard | None = None) -> bool:
        """Says it to the admin. → False when it could not be delivered (said in the log, never raised)."""
        try:
            await self.__telegram.send_message(self.id, text, keyboard)
        except TelegramError as e:
            log.warning("cannot message the admin: %s", e)
            return False
        return True
