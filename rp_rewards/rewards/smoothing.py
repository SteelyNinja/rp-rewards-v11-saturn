"""Smoothing-pool ETH scoring (§5.5).

Pure integer arithmetic in the spec's truncating-division order. The per-
attestation pseudo-scores (§5.5.2), effective commission with the consensus-bonus
floor (§5.5.3), and the score->ETH conversions (§5.5.4-5.5.6) live here; the
beacon scan that accumulates the score totals lives in the scan module.
"""

from __future__ import annotations

ONE = 10**18
THIRTY_TWO_E = 32 * ONE
SIXTEEN_E = 16 * ONE
TEN_E = 10 * ONE
POINT_ONE_E = 10**17          # 0.10e18
POINT_OH_FOUR_E = 4 * 10**16  # 0.04e18
FOURTEEN_PERCENT_E = 14 * 10**16  # 0.14e18


# --- §5.5.3 effective minipool commission (consensus-bonus floor, ruleset >= 10) ---
def minipool_fee_with_bonus(bond: int, fee: int, percent_of_borrowed: int) -> int:
    if bond >= SIXTEEN_E:
        return fee
    floor = POINT_ONE_E + POINT_OH_FOUR_E * min(TEN_E, percent_of_borrowed) // TEN_E
    return max(fee, floor)


# --- §5.5.2 per-attestation pseudo-scores ---
def minipool_score(bond: int, phi: int) -> int:
    """((1E - phi) * b / 32E) + phi."""
    return (ONE - phi) * bond // THIRTY_TWO_E + phi


def megapool_score(bond: int, f_node: int) -> int:
    """(b*1E + 32E*f_node - f_node*b) / 32E."""
    return (bond * ONE + THIRTY_TWO_E * f_node - f_node * bond) // THIRTY_TWO_E


def voter_score(bond: int, f_voter: int) -> int:
    """(32E*f_voter - f_voter*b) / 32E."""
    return (THIRTY_TWO_E * f_voter - f_voter * bond) // THIRTY_TWO_E


def pdao_score(bond: int, f_pdao: int) -> int:
    """(32E*f_pdao - f_pdao*b) / 32E."""
    return (THIRTY_TWO_E * f_pdao - f_pdao * bond) // THIRTY_TWO_E


# --- §5.5.4-5.5.6 score totals -> ETH pots ---
def pot_from_score(sp_balance: int, score_total: int, n: int) -> int:
    """SP * scoreTotal / N / 1E  (truncating, in that order). 0 if N == 0."""
    if n == 0:
        return 0
    return sp_balance * score_total // n // ONE


def voter_pot(sp_balance: int, total_voter_score: int, n: int, vpend: int) -> tuple[int, int]:
    """§5.5.5 Stage A: returns (voterEthFromSP, totalVoterEth). When
    totalVoterScore == 0 the pot is empty AND pending voter ETH (Vpend) is not
    distributed — both values are 0."""
    if total_voter_score <= 0:
        return 0, 0
    voter_eth_from_sp = pot_from_score(sp_balance, total_voter_score, n)
    return voter_eth_from_sp, voter_eth_from_sp + vpend


def bonuses_apply(total_att_score: int, n: int, eligible_interval: bool) -> bool:
    """§5.5.7: consensus-income bonuses are computed only in an RPIP-62-eligible
    interval and outside the degenerate path (totalAttestationScore == 0 or
    N == 0), where node-op ETH is 0 and no bonuses are paid."""
    return eligible_interval and total_att_score > 0 and n > 0
