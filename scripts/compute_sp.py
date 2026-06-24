"""M4 assembly: node-operator smoothing-pool attestation share (§5.5.4) and the
rETH residual, validated against the published tree.

Requires phase 1 (committees) + phase 2 (attestations) caches complete.
Interval 46 has no megapools/voter/pDAO, so this is the legacy attestation path
(plus bonuses, §5.7/M5, added later). Compares per-node smoothingPoolEth and the
nodeOperator/poolStaker totals.

Run: .venv/bin/python scripts/compute_sp.py [interval]
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from rp_rewards.clients.beacon import BeaconClient  # noqa: E402
from rp_rewards.clients.cache import Cache  # noqa: E402
from rp_rewards.clients.el import ELClient  # noqa: E402
from rp_rewards.clients.multicall import Multicall  # noqa: E402
from rp_rewards.config import load_config  # noqa: E402
from rp_rewards.contracts.storage import ContractResolver  # noqa: E402
from rp_rewards.rewards.boundaries import load_boundaries  # noqa: E402
from rp_rewards.rewards.invariants import epsilon  # noqa: E402
from rp_rewards.rewards.smoothing import (  # noqa: E402
    bonuses_apply,
    megapool_score,
    minipool_fee_with_bonus,
    minipool_score,
    pdao_score,
    pot_from_score,
    voter_pot,
    voter_score,
)
from scan_committees import MEGAPOOL_VALIDATOR_INFO, load_rp_validator_indices  # noqa: E402

ONE = 10**18
SPE = 32
STAKING = 2
FAR = 1 << 62


def compute_sp(interval: int, boundaries=None) -> dict:
    """Compute §5.5 attestation share + §5.7 bonuses. Returns per-node
    smoothingPoolEth and the totals — reused by the full-tree generator.

    Interval boundaries (§5.2) are derived from chain; pass `boundaries` to reuse
    a derivation the caller already made. Canonical JSON is loaded only as the
    diagnostics oracle in main()."""
    cfg = load_config()
    d = json.load(open(ROOT / "data" / "canonical" / cfg.canonical_filename(interval)))

    el = ELClient(cfg.el_url)
    bc = BeaconClient(cfg.beacon_url)
    if boundaries is None:
        boundaries = load_boundaries(cfg, el, bc, interval)
    block = boundaries.execution_end_block
    start_slot, end_slot = boundaries.consensus_start_block, boundaries.consensus_end_block
    start_epoch, end_epoch = start_slot // SPE, end_slot // SPE
    interval_end_epoch = end_slot // SPE

    cache = Cache(cfg.cache_dir / "el_calls.sqlite")
    attcache = Cache(cfg.cache_dir / f"attest_{interval}.sqlite")
    r = ContractResolver(el, cfg.rocket_storage, block)
    mc = Multicall(el, cfg.multicall3, block, cache)

    sp_balance = int(el._rpc("eth_getBalance", [r.get_address("rocketSmoothingPool"), hex(block)]), 16)
    rpl_price = r.call("rocketNetworkPrices", "getRPLPrice()", [], ["uint256"])
    # megapool revenue-split TWAs (§5.5, zero-arg getters at the snapshot block) and
    # pending voter ETH that left megapools into the rewards pool (Vpend, §5.5.5).
    f_node = r.call("rocketNetworkRevenues", "getCurrentNodeShare()", [], ["uint256"])
    f_voter = r.call("rocketNetworkRevenues", "getCurrentVoterShare()", [], ["uint256"])
    f_pdao = r.call("rocketNetworkRevenues", "getCurrentProtocolDAOShare()", [], ["uint256"])
    vpend = r.call("rocketRewardsPool", "getPendingVoterShare()", [], ["uint256"])
    nm = r.get_address("rocketNodeManager")
    ns = r.get_address("rocketNodeStaking")
    mm = r.get_address("rocketMinipoolManager")
    pen = r.get_address("rocketNetworkPenalties")
    br = r.get_address("rocketMinipoolBondReducer")

    node_count = r.call("rocketNodeManager", "getNodeCount()", [], ["uint256"])
    print(f"  [SP] {node_count} nodes; reading SP registration + staked RPL...", flush=True)
    addrs = [a.lower() for a in mc.call_many([(nm, "getNodeAt(uint256)", [i]) for i in range(node_count)], ["address"])]
    legacy_staked = dict(zip(addrs, mc.call_many([(ns, "getNodeLegacyStakedRPL(address)", [a]) for a in addrs], ["uint256"])))
    sp_state = dict(zip(addrs, mc.call_many([(nm, "getSmoothingPoolRegistrationState(address)", [a]) for a in addrs], ["bool"])))
    sp_changed = dict(zip(addrs, mc.call_many([(nm, "getSmoothingPoolRegistrationChanged(address)", [a]) for a in addrs], ["uint256"])))

    # enumerate validating minipools + per-minipool data
    print("  [SP] enumerating validating minipools + per-minipool data...", flush=True)
    vcounts = mc.call_many([(mm, "getNodeValidatingMinipoolCount(address)", [a]) for a in addrs], ["uint256"])
    mp_calls, owner = [], []
    for a, c in zip(addrs, vcounts):
        for i in range(c):
            mp_calls.append((mm, "getNodeValidatingMinipoolAt(address,uint256)", [a, i]))
            owner.append(a)
    minipools = [m.lower() for m in mc.call_many(mp_calls, ["address"])]
    status = mc.call_many([(m, "getStatus()", []) for m in minipools], ["uint8"])
    pubkey = mc.call_many([(mm, "getMinipoolPubkey(address)", [m]) for m in minipools], ["bytes"])
    bond = mc.call_many([(m, "getNodeDepositBalance()", []) for m in minipools], ["uint256"])
    fee = mc.call_many([(m, "getNodeFee()", []) for m in minipools], ["uint256"])
    user = mc.call_many([(m, "getUserDepositBalance()", []) for m in minipools], ["uint256"])
    penalties = mc.call_many([(pen, "getPenaltyCount(address)", [m]) for m in minipools], ["uint256"])
    bond_reduced = mc.call_many([(br, "getLastBondReductionTime(address)", [m]) for m in minipools], ["uint256"])
    # pre-reduction bond/fee, for time-resolving attestation scores (§5.5.2):
    # GetMinipoolBondAndNodeFee(blockTime) returns these for attestations before
    # the reduction, the current bond/fee for attestations at/after it.
    prev_bond = mc.call_many([(br, "getLastBondReductionPrevValue(address)", [m]) for m in minipools], ["uint256"])
    prev_fee = mc.call_many([(br, "getLastBondReductionPrevNodeFee(address)", [m]) for m in minipools], ["uint256"])

    pubkeys = ["0x" + (pk.hex() if isinstance(pk, (bytes, bytearray)) else pk) for pk in pubkey]

    # enumerate Beacon-present megapool validators + per-megapool normalized bond /
    # owner node (§5.5.1). WasActive/Staked gating is handled implicitly by the
    # attestation count: a validator still in the Beacon queue records no
    # attestations and so contributes nothing to any score total.
    print("  [SP] enumerating megapool validators...", flush=True)
    mgr = r.get_address("rocketMegapoolManager")
    mega_vcount = r.call("rocketMegapoolManager", "getValidatorCount()", [], ["uint256"])
    mega_info = mc.call_many([(mgr, "getValidatorInfo(uint256)", [i]) for i in range(mega_vcount)],
                             ["bytes", MEGAPOOL_VALIDATOR_INFO, "address", "uint32"])
    mega_val, mega_pools = [], set()  # (pubkey, megapool); set of megapools
    for rec in mega_info:
        if rec is None:
            continue
        pk_b, info, mp = rec[0], rec[1], rec[2].lower()
        if not (info[4] or info[5] or info[10]):  # staked | exited | exiting
            continue
        h = "0x" + (pk_b.hex() if isinstance(pk_b, (bytes, bytearray)) else pk_b)
        if len(h) == 98:
            mega_val.append((h, mp))
            mega_pools.add(mp)
    mega_pools = sorted(mega_pools)
    mega_node = {mp: (a.lower() if a else a) for mp, a in zip(mega_pools,
                 mc.call_many([(mp, "getNodeAddress()", []) for mp in mega_pools], ["address"]))}
    mega_nodebond = dict(zip(mega_pools, mc.call_many([(mp, "getNodeBond()", []) for mp in mega_pools], ["uint256"])))
    mega_activecount = dict(zip(mega_pools, mc.call_many([(mp, "getActiveValidatorCount()", []) for mp in mega_pools], ["uint32"])))

    def norm_bond(mp):  # §5.5.1: NodeBond / ActiveValidatorCount (0 if no active validators)
        avc = mega_activecount[mp]
        return mega_nodebond[mp] // avc if avc else 0

    # validator exit + withdrawable epochs (eligible borrowed + §5.7 32E principal gate)
    query = sorted({pk for st, pk in zip(status, pubkeys) if st == STAKING and len(pk) == 98})
    vdata = cache.get(f"validators:{end_slot}:minipools:v2")
    if vdata is None:
        recs = bc.validators_by_pubkeys(end_slot, query)
        vdata = {v["validator"]["pubkey"]: [int(v["validator"]["exit_epoch"]),
                                            int(v["validator"]["withdrawable_epoch"])]
                 for v in recs}
        cache.set(f"validators:{end_slot}:minipools:v2", vdata)
    # pubkey -> beacon index (minipools + megapools, §5.5.1); builds the cached
    # :v2 validator set if the committee scan has not produced it yet.
    idx_to_pubkey = load_rp_validator_indices(interval, cfg, el, mc, r, bc, cache, end_slot)
    idx_by_pubkey = {pk: idx for idx, pk in idx_to_pubkey.items()}

    # node-level minipool eligible borrowed ETH (for percentOfBorrowedEth)
    borrowed = {a: 0 for a in addrs}
    for o, u, st, pk in zip(owner, user, status, pubkeys):
        v = vdata.get(pk)
        if st == STAKING and v is not None and v[0] > interval_end_epoch:
            borrowed[o] += u

    def percent_of_borrowed(node):
        b = borrowed[node]
        if b == 0:
            return 0
        staked_eth = legacy_staked[node] * rpl_price // ONE
        return staked_eth * (100 * ONE) // b

    # cheater exclusion: any minipool with penaltyCount >= 3 -> node out
    cheater = set()
    for o, p in zip(owner, penalties):
        if (p or 0) >= 3:
            cheater.add(o)

    # opt-in window per node
    def opt_window(node):
        if sp_state[node]:
            return sp_changed[node], FAR * 12       # opted in at `changed`
        return 0, sp_changed[node]                  # opted out at `changed`

    # Per-validator attestation scoring (§5.5.2). Each beacon index carries a
    # current and a pre-reduction attestation score plus the reduction time; the
    # count loop picks per attestation by duty-slot time. Minipool bond+fee are
    # resolved per attestation block time (GetMinipoolBondAndNodeFee); megapools
    # use one end-snapshot normalized bond (red=0 -> always current).
    idx_node = {}
    idx_score_cur, idx_score_prev, idx_red = {}, {}, {}
    idx_voter_score, idx_pdao_score = {}, {}
    for o, m, st, pk, b, f, red, pb, pf in zip(
            owner, minipools, status, pubkeys, bond, fee, bond_reduced, prev_bond, prev_fee):
        if st != STAKING or o in cheater or len(pk) != 98:
            continue
        idx = idx_by_pubkey.get(pk)
        if idx is None:
            continue
        pct = percent_of_borrowed(o)
        idx_node[idx] = o
        idx_score_cur[idx] = minipool_score(b, minipool_fee_with_bonus(b, f, pct))
        idx_score_prev[idx] = (minipool_score(pb, minipool_fee_with_bonus(pb, pf, pct))
                               if red else idx_score_cur[idx])
        idx_red[idx] = red

    # megapool validator scores (§5.5.2): attestation score feeds the shared
    # node-op pot; voter/pdao scores feed the separate voter/pDAO pots.
    for pk, mp in mega_val:
        node = mega_node.get(mp)
        idx = idx_by_pubkey.get(pk)
        if node is None or node in cheater or idx is None:
            continue
        b = norm_bond(mp)
        s = megapool_score(b, f_node)
        idx_node[idx] = node
        idx_score_cur[idx] = s
        idx_score_prev[idx] = s
        idx_red[idx] = 0
        idx_voter_score[idx] = voter_score(b, f_voter)
        idx_pdao_score[idx] = pdao_score(b, f_pdao)

    # count successful attestations per validator (opt-in window at epoch's start time)
    print(f"  [SP] counting attestations across {end_epoch - start_epoch + 1} epochs...", flush=True)
    count = {idx: 0 for idx in idx_node}
    att_accum = {idx: 0 for idx in idx_node}  # time-resolved attestation score per validator
    windows = {a: opt_window(a) for a in addrs}
    missing = 0
    total_epochs = end_epoch - start_epoch + 1
    for n_done, e in enumerate(range(start_epoch, end_epoch + 1), 1):
        if n_done % 1000 == 0:
            print(f"      attestation epochs {n_done}/{total_epochs}", flush=True)
        a = attcache.get(f"a:{e}")
        if a is None:
            missing += 1
            continue
        for idx_str, duty_slot in a.items():
            idx = int(idx_str)
            node = idx_node.get(idx)
            if node is None:
                continue
            # The interval start (and end) slot need not be epoch-aligned; only
            # duties within [start_slot, end_slot] count, not the whole epoch.
            if duty_slot < start_slot or duty_slot > end_slot:
                continue
            lo, hi = windows[node]
            t = cfg.slot_time(duty_slot)  # opt-in gate at the actual duty-slot time
            if lo <= t <= hi:
                count[idx] += 1
                red = idx_red[idx]
                att_accum[idx] += idx_score_cur[idx] if (red == 0 or t >= red) else idx_score_prev[idx]
    if missing:
        print(f"WARNING: {missing} epochs missing from attestation cache; totals incomplete", flush=True)

    # score totals -> ETH
    total_att_score = sum(att_accum.values())
    total_voter_score = sum(s * count[idx] for idx, s in idx_voter_score.items())
    total_pdao_score = sum(s * count[idx] for idx, s in idx_pdao_score.items())
    n = sum(count.values())
    total_node_op = pot_from_score(sp_balance, total_att_score, n)
    node_eth = {a: 0 for a in addrs}
    for idx in idx_node:
        if att_accum[idx] and total_att_score:
            share = total_node_op * att_accum[idx] // total_att_score
            node_eth[idx_node[idx]] += share
    total_att_eth = sum(node_eth.values())  # node-op attestation ETH (minipools + megapool validators)
    total_minipools = total_att_eth  # back-compat alias for the diagnostics in main()
    node_att = dict(node_eth)  # attestation-only share (pre-bonus), for diagnostics

    # §5.5.4 sanity (checked before bonuses are added): the distributed node-op
    # attestation ETH must land within ε of the pot size.
    eps = epsilon(len(addrs), len(minipools), len(mega_val))
    if abs(total_att_eth - total_node_op) > eps:
        raise SystemExit(f"§5.5.4 node-op split off by {total_att_eth - total_node_op} > ε={eps}")

    # ---- §5.5.5 voter share (two stages) + §5.5.6 pDAO ETH ----
    voter_eth_from_sp, total_voter_eth = voter_pot(sp_balance, total_voter_score, n, vpend)
    pdao_eth = pot_from_score(sp_balance, total_pdao_score, n)

    # Stage B: distribute totalVoterEth across megapool nodes by vote-eligible RPL
    # (staked RPL capped at 150% of bonded-ETH RPL value), NOT by attestations.
    # §5.5.1 cheater exclusion is node-level and covers the voter share too: a node
    # with any minipool at PenaltyCount >= 3 is wholly ineligible, so it is dropped
    # here as well (not just from the attestation/voter score totals).
    node_voter = {a: 0 for a in addrs}
    true_voter_eth = 0
    mega_owner_nodes = sorted({nd for nd in mega_node.values()
                               if nd in node_voter and nd not in cheater})
    if total_voter_eth > 0 and mega_owner_nodes:
        staked_rpl = dict(zip(mega_owner_nodes, mc.call_many(
            [(ns, "getNodeMegapoolStakedRPL(address)", [a]) for a in mega_owner_nodes], ["uint256"])))
        bonded_eth = dict(zip(mega_owner_nodes, mc.call_many(
            [(ns, "getNodeMegapoolETHBonded(address)", [a]) for a in mega_owner_nodes], ["uint256"])))
        vote_eligible = {}
        for a in mega_owner_nodes:
            if staked_rpl[a] <= 0:
                continue
            cap = bonded_eth[a] * (15 * 10**17) // rpl_price  # 1.5E * bondedEth / rplPrice
            ve = min(staked_rpl[a], cap)
            if ve > 0:
                vote_eligible[a] = ve
        total_vote_rpl = sum(vote_eligible.values())
        if total_vote_rpl > 0:
            for a, ve in vote_eligible.items():
                v = ve * total_voter_eth // total_vote_rpl
                node_voter[a] = v
                true_voter_eth += v

    # ---- §5.7 consensus-income bonuses ----
    SIXTEEN_E = 16 * ONE
    THIRTY_TWO_E = 32 * ONE
    FOURTEEN_E = 14 * 10**16
    GWEI = 10**9

    # beacon idx <-> minipool, and withdrawable epoch (for the 32E principal gate)
    idx_to_mp, withdrawable = {}, {}
    mp_owner, mp_bond, mp_fee, mp_status, mp_reduced = {}, {}, {}, {}, {}
    for o, m, st, pk, b, f, red in zip(owner, minipools, status, pubkeys, bond, fee, bond_reduced):
        mp_owner[m], mp_bond[m], mp_fee[m], mp_status[m], mp_reduced[m] = o, b, f, st, red
        if len(pk) == 98:
            idx = idx_by_pubkey.get(pk)
            if idx is not None:
                idx_to_mp[idx] = m
                v = vdata.get(pk)
                if v is not None:
                    withdrawable[idx] = v[1]

    def mp_eligible_at(m, t):  # IsEligibleForBonuses(slotTime): time-varying part
        return mp_status[m] == STAKING and mp_bond[m] < SIXTEEN_E

    # §5.5.7: bonuses apply only in the RPIP-62 window [v11_interval, +3] and not
    # in the degenerate path (totalAttestationScore == 0 or N == 0), where node-op
    # ETH is 0 and everything but voter/pDAO goes to pool stakers.
    bonus_eligible = bonuses_apply(total_att_score, n, cfg.is_eligible_interval(interval))
    # withdrawal accumulation: minipoolWithdrawals[minipool] (wei), gated at slot time
    print(f"  [SP] accumulating withdrawals + computing bonuses (§5.7, "
          f"eligible={bonus_eligible})...", flush=True)
    mp_withdrawals = {}
    wcache = Cache(cfg.cache_dir / f"withdrawals_{interval}.sqlite")
    for e in (range(start_epoch, end_epoch + 1) if bonus_eligible else []):
        ws = wcache.get(f"w:{e}")
        if not ws:
            continue
        for idx, slot, gwei in ws:
            m = idx_to_mp.get(idx)
            if m is None or mp_owner[m] in cheater:
                continue
            t = cfg.slot_time(slot)
            lo, hi = windows[mp_owner[m]]
            if not (lo <= t <= hi) or not mp_eligible_at(m, t):
                continue
            amt = gwei * GWEI
            we = withdrawable.get(idx)
            if we is not None and slot >= we * SPE:  # principal returned, not income
                amt = max(0, amt - THIRTY_TWO_E)
            mp_withdrawals[m] = mp_withdrawals.get(m, 0) + amt

    # per-minipool bonus (calculateNodeBonuses); skipped entirely outside the window
    node_bonus = {a: 0 for a in addrs}
    total_consensus_bonus = 0
    for m in (minipools if bonus_eligible else []):
        node = mp_owner[m]
        if node in cheater or sp_changed[node] == 0:          # node bonus eligibility
            continue
        if mp_status[m] != STAKING or mp_bond[m] >= SIXTEEN_E:
            continue
        b, f = mp_bond[m], mp_fee[m]
        phi = minipool_fee_with_bonus(b, f, percent_of_borrowed(node))
        if phi <= f:
            continue
        assert phi <= FOURTEEN_E, f"phi {phi} > 14% for {m}"
        bonus_fee = phi - f
        consensus_income = mp_withdrawals.get(m, 0)
        bonus_share = bonus_fee * (THIRTY_TWO_E - b) // THIRTY_TWO_E
        minipool_bonus = max(0, consensus_income * bonus_share // ONE)
        node_bonus[node] += minipool_bonus
        total_consensus_bonus += minipool_bonus

    # affordability scaling (§5.5.7): bonuses are paid from the pool-staker residual
    remaining = sp_balance + vpend - total_att_eth - pdao_eth - true_voter_eth
    bonus_scalar = remaining * ONE // total_consensus_bonus if total_consensus_bonus > remaining else ONE
    total_eth_for_bonuses = 0
    for a in addrs:
        if node_bonus[a]:
            scaled = node_bonus[a] * bonus_scalar // ONE
            node_eth[a] += scaled
            total_eth_for_bonuses += scaled
    true_node_op = total_att_eth + total_eth_for_bonuses
    # §5.5.8 rETH residual absorbs all truncation; §5.5.9 conservation must hold exactly.
    true_pool_staker = (sp_balance + vpend) - true_node_op - pdao_eth - true_voter_eth
    assert true_pool_staker + true_node_op + true_voter_eth + pdao_eth == sp_balance + vpend, \
        "SP conservation (§5.5.9) violated"
    return {
        "addrs": addrs, "node_eth": node_eth, "node_att": node_att,
        "node_bonus": node_bonus, "node_voter": node_voter, "true_node_op": true_node_op,
        "true_voter_eth": true_voter_eth, "voter_eth_from_sp": voter_eth_from_sp,
        "pdao_eth": pdao_eth, "true_pool_staker": true_pool_staker,
        "total_minipools": total_minipools, "total_bonus": total_eth_for_bonuses,
        "bonus_scalar": bonus_scalar, "sp_balance": sp_balance, "n": n, "vpend": vpend,
        "canonical": d,
    }


def main():
    interval = int(sys.argv[1]) if len(sys.argv) > 1 else 46
    res = compute_sp(interval)
    node_eth, node_att, node_bonus = res["node_eth"], res["node_att"], res["node_bonus"]
    total_minipools, total_eth_for_bonuses = res["total_minipools"], res["total_bonus"]
    true_node_op, bonus_scalar = res["true_node_op"], res["bonus_scalar"]
    sp_balance, n, d = res["sp_balance"], res["n"], res["canonical"]
    total_consensus_bonus = sum(node_bonus.values())

    tr = d["totalRewards"]
    pub = d["nodeRewards"]
    print(f"interval {interval}: SP={sp_balance} N={n}")
    print(f"  attestation share (pre-bonus) = {total_minipools}")
    print(f"  totalConsensusBonus           = {total_consensus_bonus}  bonusScalar={bonus_scalar}")
    print(f"  trueNodeOperatorAmount        = {true_node_op}")
    print(f"  published nodeOperatorSmoothingPoolEth = {tr['nodeOperatorSmoothingPoolEth']}")
    print(f"  diff (published - ours)       = {int(tr['nodeOperatorSmoothingPoolEth']) - true_node_op}")
    over = exact = under = zero_match = 0
    worst = []
    for a, nr in pub.items():
        ours = node_eth.get(a, 0)
        p = int(nr["smoothingPoolEth"])
        if ours > p:
            over += 1
        elif ours == p:
            exact += 1
            if p == 0:
                zero_match += 1
        else:
            under += 1
        if ours != p:
            worst.append((abs(ours - p), a, ours, p, node_att.get(a, 0), node_bonus.get(a, 0)))
    print(f"  per-node smoothingPoolEth: ours==pub={exact}/{len(pub)} "
          f"(p==0: {zero_match})  over={over}  under={under}")
    worst.sort(reverse=True)
    for diff, a, ours, p, att, bon in worst[:8]:
        print(f"    MISMATCH {a} ours={ours} pub={p} diff={ours-p} (att={att} bonus={bon})")


if __name__ == "__main__":
    main()
