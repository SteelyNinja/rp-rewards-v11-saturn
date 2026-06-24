"""RPL inflation rewards (§5.4): RPIP-30 node-weight curve, collateral split,
oracle-DAO time-weighting, and the protocol-DAO residual.

Integer-only; truncating division in the spec's operand order.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..math.fixed import ln

ONE = 10**18
HUNDRED = 100
PCT_15 = 15 * ONE          # 15% threshold (fifteenEth, used as the 15% mark)
PCT_13 = 13 * ONE          # _13_Eth
HUNDRED_E = 100 * ONE      # oneHundredEth
COEF_13_6137 = 136137 * 10**14  # 13.6137e18 (_13_6137_Eth)


def node_weight(
    staked_rpl: int,
    borrowed_eth: int,
    rpl_price: int,
    registration_time: int,
    snapshot_time: int,
    interval_duration: int,
) -> int:
    """RPIP-30 weight W_i (§5.4.2). 0 if no eligible borrowed ETH."""
    if borrowed_eth <= 0:
        return 0
    staked_rpl_value_eth = staked_rpl * rpl_price // ONE
    percent_of_borrowed = staked_rpl_value_eth * HUNDRED_E // borrowed_eth
    if percent_of_borrowed <= PCT_15:
        weight = staked_rpl_value_eth * HUNDRED
    else:
        weight = (COEF_13_6137 + 2 * ln(percent_of_borrowed - PCT_13)) * borrowed_eth // ONE

    # Participation scaling for nodes registered partway through the interval.
    eligible_duration = snapshot_time - registration_time
    if eligible_duration < interval_duration:
        weight = weight * eligible_duration // interval_duration
    return weight


def collateral_rpl(node_pool: int, weight: int, total_weight: int) -> int:
    """Per-node collateral RPL (§5.4.1). 0 if weight <= 0."""
    if weight <= 0:
        return 0
    return node_pool * weight // total_weight


@dataclass
class RplResult:
    node_pool: int
    odao_pool: int
    total_weight: int
    collateral: dict[str, int]       # node address -> collateral RPL
    oracle_dao: dict[str, int]       # member address -> oDAO RPL
    total_collateral: int
    total_oracle_dao: int
    pdao_rpl: int


def oracle_dao_rpl(odao_pool: int, participation_times: dict[str, int]) -> dict[str, int]:
    """oDAO RPL split by participation time (§5.4.4)."""
    total = sum(participation_times.values())
    if total == 0:
        return {m: 0 for m in participation_times}
    return {m: t * odao_pool // total for m, t in participation_times.items()}
