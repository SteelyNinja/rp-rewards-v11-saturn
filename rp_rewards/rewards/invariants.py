"""Reward-total sanity bound ε (§5.1) used by the §5.4/§5.5 invariant checks.

ε is the permitted rounding slack from integer truncation when a pool is split
across many claimers. The reward totals are residual-balanced so they reconcile
exactly, but the spec still requires the per-pool distributions to land within ε
of their nominal pool size, else the generator aborts.
"""

from __future__ import annotations


def epsilon(node_count: int, minipool_count: int, megapool_validator_count: int) -> int:
    """§5.1 ε: `nodeCount` when it exceeds the minipool count, else
    `2 · (minipoolCount + Σ megapool validators)`."""
    if node_count > minipool_count:
        return node_count
    return 2 * (minipool_count + megapool_validator_count)
