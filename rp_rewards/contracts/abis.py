"""Minimal ABI helpers — function-selector encoding and return decoding.

We hand-write only the exact signatures we call (selectors are public). Encoding
and decoding use eth-abi. Keeps the tool free of generated bindings.
"""

from __future__ import annotations

from eth_abi import decode as abi_decode
from eth_abi import encode as abi_encode
from eth_utils import function_signature_to_4byte_selector


def _split_sig(sig: str) -> tuple[str, list[str]]:
    name, rest = sig.split("(", 1)
    args = rest.rsplit(")", 1)[0]
    return name, _split_top_level(args)


def _split_top_level(args: str) -> list[str]:
    """Split a comma-separated type list on top-level commas only, so tuple
    types like '(address,bool,bytes)[]' stay intact."""
    if not args.strip():
        return []
    types, depth, cur = [], 0, ""
    for ch in args:
        if ch == "(":
            depth += 1
            cur += ch
        elif ch == ")":
            depth -= 1
            cur += ch
        elif ch == "," and depth == 0:
            types.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        types.append(cur.strip())
    return types


def encode_call(sig: str, args: list | tuple = ()) -> str:
    """sig like 'getAddress(bytes32)'. Returns 0x-prefixed calldata."""
    selector = function_signature_to_4byte_selector(sig)
    _, types = _split_sig(sig)
    data = selector + (abi_encode(types, list(args)) if types else b"")
    return "0x" + data.hex()


def decode_result(return_types: list[str], hexdata: str):
    raw = bytes.fromhex(hexdata[2:] if hexdata.startswith("0x") else hexdata)
    if not raw:
        return None
    return abi_decode(return_types, raw)
