"""RocketStorage-based contract address resolution + a thin call wrapper.

All Rocket Pool contracts are looked up from RocketStorage by
`getAddress(keccak256("contract.address" ‖ name))`, read at a fixed snapshot
block so historical intervals resolve to the contracts live at that time.
"""

from __future__ import annotations

from eth_utils import keccak, to_checksum_address

from ..clients.el import ELClient
from .abis import decode_result, encode_call

GET_ADDRESS_SIG = "getAddress(bytes32)"


def contract_name_key(name: str) -> str:
    return "0x" + keccak(b"contract.address" + name.encode()).hex()


class ContractResolver:
    def __init__(self, el: ELClient, rocket_storage: str, block: int):
        self.el = el
        self.rocket_storage = rocket_storage
        self.block = block
        self._addr_cache: dict[str, str] = {}

    def get_address(self, name: str) -> str:
        if name not in self._addr_cache:
            data = encode_call(GET_ADDRESS_SIG, [bytes.fromhex(contract_name_key(name)[2:])])
            result = self.el.call(self.rocket_storage, data, self.block)
            (addr,) = decode_result(["address"], result)
            self._addr_cache[name] = to_checksum_address(addr)
        return self._addr_cache[name]

    def call(self, contract_name: str, sig: str, args=(), returns: list[str] | None = None):
        """Resolve `contract_name` and call `sig`, decoding to `returns` types."""
        to = self.get_address(contract_name)
        return self.call_address(to, sig, args, returns)

    def call_address(self, to: str, sig: str, args=(), returns: list[str] | None = None):
        result = self.el.call(to, encode_call(sig, args), self.block)
        if returns is None:
            return result
        decoded = decode_result(returns, result)
        return decoded[0] if len(returns) == 1 else decoded
