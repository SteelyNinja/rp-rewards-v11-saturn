"""Execution-layer JSON-RPC client.

Thin wrapper over eth_* methods needed by the generator: eth_call (at a
historical block), eth_getBlockByNumber (timestamps + withdrawals), and
eth_getLogs (RewardSnapshot events). Read-only.
"""

from __future__ import annotations

import itertools
import time
from typing import Any

import requests


class ELClient:
    def __init__(self, url: str, session: requests.Session | None = None, retries: int = 4):
        self.url = url
        self._session = session or requests.Session()
        self._ids = itertools.count(1)
        self.retries = retries

    def _rpc(self, method: str, params: list[Any]) -> Any:
        # archive nodes occasionally drop a request or return a transient error under
        # load; retry with backoff so a single hiccup can't abort a long run.
        last = None
        for attempt in range(self.retries):
            try:
                payload = {"jsonrpc": "2.0", "id": next(self._ids), "method": method, "params": params}
                resp = self._session.post(self.url, json=payload, timeout=120)
                resp.raise_for_status()
                body = resp.json()
                if "error" in body and body["error"] is not None:
                    raise RuntimeError(f"{method} error: {body['error']}")
                return body["result"]
            except (requests.RequestException, RuntimeError, ValueError) as e:
                last = e
                if attempt < self.retries - 1:
                    time.sleep(0.5 * (attempt + 1))
        raise last

    @staticmethod
    def _blocktag(block: int | str) -> str:
        if isinstance(block, int):
            return hex(block)
        return block

    def block_number(self) -> int:
        return int(self._rpc("eth_blockNumber", []), 16)

    def call(self, to: str, data: str, block: int | str = "latest") -> str:
        # an empty result for a typed read against a contract-with-code is almost
        # always a transient node glitch (seen mid-run); retry a few times before
        # returning it (a genuine revert-without-data will still come back "0x").
        tag = self._blocktag(block)
        for attempt in range(self.retries):
            res = self._rpc("eth_call", [{"to": to, "data": data}, tag])
            if res and res != "0x":
                return res
            if attempt < self.retries - 1:
                time.sleep(0.5 * (attempt + 1))
        return res

    def get_block(self, block: int | str, full_tx: bool = False) -> dict:
        return self._rpc("eth_getBlockByNumber", [self._blocktag(block), full_tx])

    def get_block_by_hash(self, block_hash: str, full_tx: bool = False) -> dict:
        return self._rpc("eth_getBlockByHash", [block_hash, full_tx])

    def get_logs(
        self,
        address: str | list[str] | None,
        topics: list,
        from_block: int,
        to_block: int,
    ) -> list[dict]:
        flt: dict[str, Any] = {
            "fromBlock": hex(from_block),
            "toBlock": hex(to_block),
            "topics": topics,
        }
        if address is not None:
            flt["address"] = address
        return self._rpc("eth_getLogs", [flt])
