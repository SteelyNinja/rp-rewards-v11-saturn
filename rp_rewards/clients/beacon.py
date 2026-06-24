"""Consensus-layer (beacon) REST client.

Wraps the Beacon Node API endpoints needed for the attestation scan and
validator metadata. Read-only. Heavy endpoints (block attestations, committees)
are cached by the caller via clients.cache.
"""

from __future__ import annotations

from typing import Any

import requests

SLOTS_PER_EPOCH = 32


class BeaconClient:
    def __init__(self, url: str, session: requests.Session | None = None):
        self.url = url.rstrip("/")
        self._session = session or requests.Session()

    def _get(self, path: str, params: dict | None = None) -> Any:
        resp = self._session.get(f"{self.url}{path}", params=params, timeout=120)
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        return resp.json()["data"]

    def node_version(self) -> dict:
        return self._get("/eth/v1/node/version")

    def genesis(self) -> dict:
        return self._get("/eth/v1/beacon/genesis")

    def finality_checkpoints(self, state: str = "head") -> dict:
        return self._get(f"/eth/v1/beacon/states/{state}/finality_checkpoints")

    def block(self, slot: int) -> dict | None:
        """Full signed beacon block at a slot, or None if the slot was missed."""
        return self._get(f"/eth/v2/beacon/blocks/{slot}")

    def block_attestations(self, slot: int) -> list[dict] | None:
        """Attestations included in the block at `slot` (None if missed)."""
        return self._get(f"/eth/v1/beacon/blocks/{slot}/attestations")

    def committees(self, state_id: int | str, epoch: int) -> list[dict]:
        """Beacon committees for `epoch`, read from state `state_id`.

        Each entry: {index, slot, validators:[validator_index,...]}.
        """
        return self._get(
            f"/eth/v1/beacon/states/{state_id}/committees", params={"epoch": epoch}
        )

    def validators(self, state_id: int | str, ids: list[str] | None = None) -> list[dict]:
        """Validator records (index, status, validator.pubkey, activation/exit/
        withdrawable epochs). `ids` may be pubkeys or indices."""
        params = {"id": ids} if ids else None
        return self._get(f"/eth/v1/beacon/states/{state_id}/validators", params=params)

    def header(self, block_id: int | str) -> dict | None:
        return self._get(f"/eth/v1/beacon/headers/{block_id}")

    def validators_by_pubkeys(
        self, state_id: int | str, pubkeys: list[str], batch: int = 4000
    ) -> list[dict]:
        """Validator records for the given pubkeys at `state_id`, via POST in
        batches. Pubkeys are 0x-prefixed hex. Missing pubkeys are simply absent."""
        out: list[dict] = []
        url = f"{self.url}/eth/v1/beacon/states/{state_id}/validators"
        for i in range(0, len(pubkeys), batch):
            chunk = pubkeys[i:i + batch]
            resp = self._session.post(url, json={"ids": chunk}, timeout=300)
            resp.raise_for_status()
            out.extend(resp.json()["data"])
        return out
