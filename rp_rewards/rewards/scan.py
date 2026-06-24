"""Beacon attestation scan (§5.2.3, §5.5.2) — Electra (EIP-7549) aware.

Determines, for each Rocket Pool validator, in which interval epochs its
attestation duty was *included on-chain* (participation-only, §5.5.2.1). The
heavy committee + block-attestation fetches are cached to disk.

Electra attestation layout: each attestation aggregates the committees flagged in
`committee_bits` (a Bitvector[64]); `aggregation_bits` is a Bitlist over the
concatenation of those committees' validators in ascending committee-index order.
A validator in committee C (present) at position P attested iff
`aggregation_bits[ (sum of sizes of present committees < C) + P ]` is set.
"""

from __future__ import annotations

SLOTS_PER_EPOCH = 32
MAX_COMMITTEES_PER_SLOT = 64


def bit(bs: bytes, i: int) -> int:
    return (bs[i >> 3] >> (i & 7)) & 1


def bitlist_length(bs: bytes) -> int:
    """SSZ Bitlist length: position of the highest set (delimiter) bit."""
    for byte_i in range(len(bs) - 1, -1, -1):
        if bs[byte_i]:
            for b in range(7, -1, -1):
                if bs[byte_i] >> b & 1:
                    return byte_i * 8 + b
    return 0


def present_committees(committee_bits_hex: str) -> list[int]:
    cb = bytes.fromhex(committee_bits_hex[2:])
    return [c for c in range(MAX_COMMITTEES_PER_SLOT) if bit(cb, c)]


def attested_positions(att: dict, sizes_for_slot: dict[int, int]) -> dict[int, set[int]]:
    """For one attestation, return {committee_index: set(positions attested)} for
    the committees present, using committee sizes at the duty slot."""
    agg = bytes.fromhex(att["aggregation_bits"][2:])
    out: dict[int, set[int]] = {}
    offset = 0
    for c in present_committees(att["committee_bits"]):
        size = sizes_for_slot[c]
        positions = {p for p in range(size) if bit(agg, offset + p)}
        if positions:
            out[c] = positions
        offset += size
    return out


def interval_bounds(consensus_start_block: int, consensus_end_block: int):
    """Returns (start_slot, end_slot, start_epoch, end_epoch). The scan covers
    duty epochs [start_epoch, end_epoch]; inclusions are scanned through
    end_slot + SLOTS_PER_EPOCH (the extra epoch, §5.2.3)."""
    return (
        consensus_start_block,
        consensus_end_block,
        consensus_start_block // SLOTS_PER_EPOCH,
        consensus_end_block // SLOTS_PER_EPOCH,
    )
