"""BNB Smart Chain, asked over JSON-RPC: the latest block, the token's decimals, a buyer's address
from the till contract, and the token's transfers to such addresses. Nothing here holds a key or sends anything to the chain."""
from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from typing import Any

import httpx
from pydantic import BaseModel, Field

from .settings import BotSettings

log = logging.getLogger("awgscale.bot")

REQUEST_TIMEOUT = 20.0
# keccak("Transfer(address,address,uint256)"): the event every token transfer writes
TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
DECIMALS_CALL = "0x313ce567"         # decimals()
BALANCE_CALL = "0x70a08231"          # balanceOf(address)
ADDRESS_OF_CALL = "0xbb34534c"       # addressOf(bytes32), of the till
WALLET_CALL = "0x521eb273"           # wallet(), of the till
ADDRESSES_ASKED = 200                # addresses in one eth_getLogs
ADDRESS_TOPIC_PAD = "0x" + "0" * 24
HEX = 16
ADDRESS_DIGITS = 40
ADDRESS_WORD_RE = re.compile(
    r"""
    ^0x0{24}(?P<address>[0-9a-f]{40})\Z     # 0x000…0 and the address: how a contract returns one
    """,
    re.VERBOSE,
)


class ChainError(Exception):
    """The node refused, or could not be reached."""


class Transfer(BaseModel):
    """The token moved to an address the shop looks at."""

    tx: str = Field(description="The transaction's hash, lower case")
    log_index: int = Field(description="The transfer's place in the block")
    block: int = Field(description="The block it is in")
    amount: int = Field(description="How much, in the token's smallest units")
    to: str = Field(description="The address it came to, lower case")


class Chain:
    def __init__(self, settings: BotSettings, http: httpx.AsyncClient) -> None:
        self.__settings = settings
        self.__http = http
        self.__decimals: int | None = None
        self.__till_checked = False

    async def __call(self, method: str, params: list[Any], url: str | None = None) -> Any:
        try:
            response = await self.__http.post(url or self.__settings.shop_rpc_url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, timeout=REQUEST_TIMEOUT)
            answer = response.json()
        except (httpx.HTTPError, OSError, ValueError) as e:
            raise ChainError(f"{method}: {type(e).__name__}") from None
        if not isinstance(answer, dict) or "result" not in answer:
            error = answer.get("error") if isinstance(answer, dict) else None
            raise ChainError(f"{method}: {error or response.status_code}")
        return answer["result"]

    async def head(self) -> int:
        """The latest block's number."""
        return int(await self.__call("eth_blockNumber", []), HEX)

    async def decimals(self) -> int:
        """The token's decimals, as the contract says: read once."""
        if self.__decimals is None:
            self.__decimals = int(await self.__call("eth_call", [{"to": self.__settings.shop_token, "data": DECIMALS_CALL}, "latest"]), HEX)
        return self.__decimals

    async def __ask_till(self, data: str) -> str:
        """An address the till answers. Two nodes of two operators must say the same: one that lies
        cannot send a buyer's money elsewhere."""
        asked = [{"to": self.__settings.shop_till, "data": data}, "latest"]
        answers = [str(await self.__call("eth_call", asked, url)).lower() for url in (self.__settings.shop_rpc_url, self.__settings.shop_verify_rpc_url)]
        if answers[0] != answers[1] or not ADDRESS_WORD_RE.match(answers[0]):
            raise ChainError("the nodes do not agree on what the till says")
        return "0x" + answers[0][-ADDRESS_DIGITS:]

    async def address_of(self, salt: str) -> str:
        """The address of the buyer with this salt."""
        if not self.__till_checked:
            if await self.__ask_till(WALLET_CALL) != self.__settings.shop_wallet.lower():
                raise ChainError("the till pays another wallet")
            self.__till_checked = True
        return await self.__ask_till(ADDRESS_OF_CALL + salt[2:])

    async def balance(self, address: str) -> int:
        """How much of the token the address holds."""
        return int(await self.__call("eth_call", [{"to": self.__settings.shop_token, "data": BALANCE_CALL + "0" * 24 + address[2:]}, "latest"]), HEX)

    async def transfers(self, first: int, last: int, addresses: Sequence[str]) -> list[Transfer]:
        """The token's transfers to these addresses in blocks first … last, in the chain's order."""
        found: list[Transfer] = []
        for start in range(0, len(addresses), ADDRESSES_ASKED):
            found += await self.__transfers(first, last, addresses[start:start + ADDRESSES_ASKED])
        return sorted(found, key=lambda transfer: (transfer.block, transfer.log_index))

    async def __transfers(self, first: int, last: int, addresses: Sequence[str]) -> list[Transfer]:
        logs = await self.__call("eth_getLogs", [{
            "fromBlock": hex(first),
            "toBlock": hex(last),
            "address": self.__settings.shop_token,
            "topics": [TRANSFER_TOPIC, None, [ADDRESS_TOPIC_PAD + address[2:] for address in addresses]],
        }])
        found: list[Transfer] = []
        for entry in logs if isinstance(logs, list) else []:
            try:
                if entry.get("removed"):
                    continue
                found.append(Transfer(tx=str(entry["transactionHash"]).lower(), log_index=int(entry["logIndex"], HEX),
                                      block=int(entry["blockNumber"], HEX), amount=int(entry["data"], HEX),
                                      to="0x" + str(entry["topics"][2]).lower()[-ADDRESS_DIGITS:]))
            except (KeyError, IndexError, TypeError, ValueError, AttributeError):
                log.warning("a transfer the node returned cannot be read")
        return found

    async def receipt(self, tx: str, addresses: Sequence[str], url: str | None = None) -> list[Transfer]:
        """The token's transfers to these addresses in one transaction (the admin's /paid; the second node's check)."""
        receipt = await self.__call("eth_getTransactionReceipt", [tx], url)
        wanted = {ADDRESS_TOPIC_PAD + address[2:].lower() for address in addresses}
        found: list[Transfer] = []
        for entry in (receipt or {}).get("logs", []) if isinstance(receipt, dict) else []:
            try:
                topics = [str(topic).lower() for topic in entry.get("topics", [])]
                if str(entry.get("address", "")).lower() != self.__settings.shop_token.lower() or topics[0] != TRANSFER_TOPIC or topics[2] not in wanted:
                    continue
                found.append(Transfer(tx=tx.lower(), log_index=int(entry["logIndex"], HEX), block=int(entry["blockNumber"], HEX), amount=int(entry["data"], HEX),
                                      to="0x" + topics[2][-ADDRESS_DIGITS:]))
            except (KeyError, TypeError, ValueError, AttributeError, IndexError):
                continue
        return found

    async def confirmed(self, transfer: Transfer) -> bool:
        """Does a second node, of another operator, see this very transfer, deep enough in the chain?
        A node that lies or is wrong cannot pay an order alone. Raises ChainError when it cannot be asked."""
        url = self.__settings.shop_verify_rpc_url
        head = int(await self.__call("eth_blockNumber", [], url), HEX)
        if transfer.block > head - self.__settings.shop_confirmations:
            return False
        seen = await self.receipt(transfer.tx, [transfer.to], url)
        return any(other.log_index == transfer.log_index and other.amount == transfer.amount and other.block == transfer.block for other in seen)
