"""BNB Smart Chain, asked over JSON-RPC: the latest block, the token's decimals, and the token's
transfers to the shop's address. Nothing here holds a key or sends anything to the chain."""
from __future__ import annotations

import logging
from typing import Any

import httpx
from pydantic import BaseModel, Field

from .settings import BotSettings

log = logging.getLogger("awgscale.bot")

REQUEST_TIMEOUT = 20.0
# keccak("Transfer(address,address,uint256)"): the event every token transfer writes
TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
DECIMALS_CALL = "0x313ce567"         # decimals()
ADDRESS_TOPIC_PAD = "0x" + "0" * 24
HEX = 16


class ChainError(Exception):
    """The node refused, or could not be reached."""


class Transfer(BaseModel):
    """The token moved to the shop's address."""

    tx: str = Field(description="The transaction's hash, lower case")
    log_index: int = Field(description="The transfer's place in the block")
    block: int = Field(description="The block it is in")
    amount: int = Field(description="How much, in the token's smallest units")


class Chain:
    def __init__(self, settings: BotSettings, http: httpx.AsyncClient) -> None:
        self.__settings = settings
        self.__http = http
        self.__decimals: int | None = None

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

    async def transfers(self, first: int, last: int) -> list[Transfer]:
        """The token's transfers to the shop's address in blocks first … last."""
        logs = await self.__call("eth_getLogs", [{
            "fromBlock": hex(first),
            "toBlock": hex(last),
            "address": self.__settings.shop_token,
            "topics": [TRANSFER_TOPIC, None, ADDRESS_TOPIC_PAD + self.__settings.shop_wallet[2:].lower()],
        }])
        found: list[Transfer] = []
        for entry in logs if isinstance(logs, list) else []:
            try:
                if entry.get("removed"):
                    continue
                found.append(Transfer(tx=str(entry["transactionHash"]).lower(), log_index=int(entry["logIndex"], HEX),
                                      block=int(entry["blockNumber"], HEX), amount=int(entry["data"], HEX)))
            except (KeyError, TypeError, ValueError, AttributeError):
                log.warning("a transfer the node returned cannot be read")
        return found

    async def receipt(self, tx: str, url: str | None = None) -> list[Transfer]:
        """The token's transfers to the shop's address in one transaction (the admin's /paid; the second node's check)."""
        receipt = await self.__call("eth_getTransactionReceipt", [tx], url)
        wallet = ADDRESS_TOPIC_PAD + self.__settings.shop_wallet[2:].lower()
        found: list[Transfer] = []
        for entry in (receipt or {}).get("logs", []) if isinstance(receipt, dict) else []:
            try:
                topics = [str(topic).lower() for topic in entry.get("topics", [])]
                if str(entry.get("address", "")).lower() != self.__settings.shop_token.lower() or topics[:1] != [TRANSFER_TOPIC] or topics[2:3] != [wallet]:
                    continue
                found.append(Transfer(tx=tx.lower(), log_index=int(entry["logIndex"], HEX), block=int(entry["blockNumber"], HEX), amount=int(entry["data"], HEX)))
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
        seen = await self.receipt(transfer.tx, url)
        return any(other.log_index == transfer.log_index and other.amount == transfer.amount and other.block == transfer.block for other in seen)
