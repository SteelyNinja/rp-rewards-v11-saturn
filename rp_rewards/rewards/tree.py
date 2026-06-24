"""Merkle tree construction for the rewards file.

The consensus-critical value the oDAO submits is the Merkle root, computed over
one leaf per rewarded node. The spec only *references* the leaf encoding and tree
algorithm; both are reverse-engineered here from published trees (validated by
recomputing published proofs against the known root) per the agreed clean-room
boundary.

Confirmed scheme (see scripts/derive_merkle.py for the derivation):
- leaf  = keccak256( address(20) ‖ network(u256) ‖ totalRPL(u256)
                     ‖ smoothingPoolEth(u256) ‖ voterShareEth(u256) )
          where totalRPL = collateralRpl + oracleDaoRpl.
          NB: smoothingPoolEth and voterShareEth are SEPARATE 32-byte fields,
          not summed — the (here-zero) voter field still contributes its bytes.
- combine(a, b) = keccak256( sorted(a, b) )            # position-independent
- tree  = leaves sorted by LEAF HASH ascending, padded with zero(32) leaves up to
          the next power of two, then a perfect binary tree (sorted-pair hashing).
"""

from __future__ import annotations

from dataclasses import dataclass

from eth_utils import keccak

ZERO32 = b"\x00" * 32


def _addr_bytes(address: str) -> bytes:
    a = address.lower()
    if a.startswith("0x"):
        a = a[2:]
    b = bytes.fromhex(a)
    if len(b) != 20:
        raise ValueError(f"bad address length: {address}")
    return b


def encode_leaf(
    address: str,
    network: int,
    total_rpl: int,
    smoothing_pool_eth: int,
    voter_share_eth: int,
) -> bytes:
    """keccak256( address(20) ‖ network ‖ totalRPL ‖ smoothingPoolEth ‖ voterShareEth ),
    each integer as a 32-byte big-endian word."""
    packed = (
        _addr_bytes(address)
        + network.to_bytes(32, "big")
        + total_rpl.to_bytes(32, "big")
        + smoothing_pool_eth.to_bytes(32, "big")
        + voter_share_eth.to_bytes(32, "big")
    )
    return keccak(packed)


def combine(a: bytes, b: bytes) -> bytes:
    return keccak(a + b if a <= b else b + a)


def root_from_proof(leaf: bytes, proof: list[bytes]) -> bytes:
    node = leaf
    for sibling in proof:
        node = combine(node, sibling)
    return node


def verify(leaf: bytes, proof: list[bytes], root: bytes) -> bool:
    return root_from_proof(leaf, proof) == root


@dataclass
class MerkleTree:
    root: bytes
    leaves: list[bytes]          # padded, in tree order
    layers: list[list[bytes]]    # layers[0] == leaves; layers[-1] == [root]

    def proof(self, leaf_index: int) -> list[bytes]:
        proof: list[bytes] = []
        idx = leaf_index
        for layer in self.layers[:-1]:
            sib = idx ^ 1
            proof.append(layer[sib])
            idx //= 2
        return proof


def leaf_for_node(
    address: str,
    network: int,
    collateral_rpl: int,
    oracle_dao_rpl: int,
    smoothing_pool_eth: int,
    voter_share_eth: int,
) -> bytes:
    """Convenience: build a node's leaf from its raw reward components."""
    return encode_leaf(
        address, network, collateral_rpl + oracle_dao_rpl,
        smoothing_pool_eth, voter_share_eth,
    )


def build_rewards_tree(leaves: list[bytes]) -> MerkleTree:
    """Build the canonical rewards Merkle tree: sort leaves by hash ascending,
    pad with zero(32) to the next power of two, sorted-pair keccak."""
    return build_tree(sorted(leaves), pad_value=ZERO32)


def build_tree(leaves: list[bytes], pad_value: bytes = ZERO32) -> MerkleTree:
    """Perfect binary tree over `leaves` (already in desired order), padded with
    `pad_value` up to the next power of two."""
    if not leaves:
        raise ValueError("no leaves")
    size = 1
    while size < len(leaves):
        size *= 2
    padded = leaves + [pad_value] * (size - len(leaves))
    layers = [padded]
    while len(layers[-1]) > 1:
        cur = layers[-1]
        layers.append([combine(cur[i], cur[i + 1]) for i in range(0, len(cur), 2)])
    return MerkleTree(root=layers[-1][0], leaves=padded, layers=layers)
