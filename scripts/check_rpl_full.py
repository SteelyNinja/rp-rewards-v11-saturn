"""M3 full RPL pot (§5.4): collateral + oDAO + pDAO residual, validated against
the published tree (per-node collateralRpl & oracleDaoRpl + all totals).

Reuses the cached EL calls from check_eligible_borrowed.

Run: .venv/bin/python scripts/check_rpl_full.py [interval]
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
from rp_rewards.rewards.rpl import collateral_rpl, node_weight, oracle_dao_rpl  # noqa: E402

ONE = 10**18
STAKING = 2


def eligible_borrowed(mc, mm, addrs, slot, interval_end_epoch, bc, cache):
    vcounts = mc.call_many(
        [(mm, "getNodeValidatingMinipoolCount(address)", [a]) for a in addrs], ["uint256"])
    calls, owner = [], []
    for a, c in zip(addrs, vcounts):
        for i in range(c):
            calls.append((mm, "getNodeValidatingMinipoolAt(address,uint256)", [a, i]))
            owner.append(a)
    minipools = [m.lower() for m in mc.call_many(calls, ["address"])]
    user = mc.call_many([(m, "getUserDepositBalance()", []) for m in minipools], ["uint256"])
    status = mc.call_many([(m, "getStatus()", []) for m in minipools], ["uint8"])
    pubkey = mc.call_many([(mm, "getMinipoolPubkey(address)", [m]) for m in minipools], ["bytes"])
    pubkeys = ["0x" + (pk.hex() if isinstance(pk, (bytes, bytearray)) else pk) for pk in pubkey]
    query = sorted({pk for st, pk in zip(status, pubkeys) if st == STAKING and len(pk) == 98})
    ck = f"validators:{slot}:minipools"
    vdata = cache.get(ck)
    if vdata is None:
        print(f"  [RPL] fetching {len(query)} validators from beacon (exit epochs)...", flush=True)
        recs = bc.validators_by_pubkeys(slot, query)
        vdata = {v["validator"]["pubkey"]: int(v["validator"]["exit_epoch"]) for v in recs}
        cache.set(ck, vdata)
    borrowed = {a: 0 for a in addrs}
    for o, u, st, pk in zip(owner, user, status, pubkeys):
        ee = vdata.get(pk)
        if st == STAKING and ee is not None and ee > interval_end_epoch:
            borrowed[o] += u
    return borrowed, len(minipools)


def compute_rpl(interval: int, boundaries=None) -> dict:
    """Compute the §5.4 RPL pot. Returns per-node collateral/oDAO dicts, the node
    ordering, and the totals — reused by the full-tree generator.

    Interval boundaries (§5.2) are derived from chain; pass `boundaries` to reuse
    a derivation the caller already made. Canonical JSON is loaded only as the
    diagnostics oracle in main()."""
    cfg = load_config()
    d = json.load(open(ROOT / "data" / "canonical" / cfg.canonical_filename(interval)))

    el = ELClient(cfg.el_url)
    bc = BeaconClient(cfg.beacon_url)
    if boundaries is None:
        boundaries = load_boundaries(cfg, el, bc, interval)
    block, slot = boundaries.execution_end_block, boundaries.consensus_end_block
    slot_time = cfg.slot_time(slot)
    interval_end_epoch = slot // 32

    cache = Cache(cfg.cache_dir / "el_calls.sqlite")
    r = ContractResolver(el, cfg.rocket_storage, block)
    mc = Multicall(el, cfg.multicall3, block, cache)

    P = r.call("rocketRewardsPool", "getPendingRPLRewards()", [], ["uint256"])
    if P == 0:  # §5.4: a zero pending pot cannot be used for a submission
        raise SystemExit(f"interval {interval}: PendingRPLRewards == 0 (§5.4)")
    p_node = r.call("rocketDAOProtocolSettingsRewards", "getRewardsClaimerPerc(string)", ["rocketClaimNode"], ["uint256"])
    p_odao = r.call("rocketDAOProtocolSettingsRewards", "getRewardsClaimerPerc(string)", ["rocketClaimTrustedNode"], ["uint256"])
    rpl_price = r.call("rocketNetworkPrices", "getRPLPrice()", [], ["uint256"])
    interval_duration = r.call("rocketRewardsPool", "getClaimIntervalTime()", [], ["uint256"])
    snapshot_block_time = int(el.get_block(block)["timestamp"], 16)

    node_count = r.call("rocketNodeManager", "getNodeCount()", [], ["uint256"])
    print(f"  [RPL] {node_count} nodes; reading staked RPL + registration...", flush=True)
    nm, ns, mm = (r.get_address(x) for x in ("rocketNodeManager", "rocketNodeStaking", "rocketMinipoolManager"))
    addrs = [a.lower() for a in mc.call_many([(nm, "getNodeAt(uint256)", [i]) for i in range(node_count)], ["address"])]
    staked = dict(zip(addrs, mc.call_many([(ns, "getNodeStakedRPL(address)", [a]) for a in addrs], ["uint256"])))
    reg = dict(zip(addrs, mc.call_many([(nm, "getNodeRegistrationTime(address)", [a]) for a in addrs], ["uint256"])))
    print("  [RPL] computing minipool eligible-borrowed ETH (beacon exit filter)...", flush=True)
    borrowed, minipool_count = eligible_borrowed(mc, mm, addrs, slot, interval_end_epoch, bc, cache)
    # megapool eligible borrowed ETH (§5.4.3): per megapool, getUserCapital() minus
    # the user ETH of in-prestake validators (mEthToWei = x1e15).
    print("  [RPL] reading megapool validators...", flush=True)
    mgr = r.get_address("rocketMegapoolManager")
    vcount = r.call("rocketMegapoolManager", "getValidatorCount()", [], ["uint256"])
    TUPLE = "(uint32,uint32,uint32,uint32,bool,bool,bool,bool,bool,bool,bool,bool,uint64,uint64)"
    vinfo = mc.call_many(
        [(mgr, "getValidatorInfo(uint256)", [i]) for i in range(vcount)],
        ["bytes", TUPLE, "address", "uint32"])
    pools, prestake = set(), {}
    for rec in vinfo:
        if rec is None:
            continue
        _pk, info, mp_addr, _id = rec
        mp = mp_addr.lower()
        pools.add(mp)
        if info[7]:  # inPrestake
            prestake[mp] = prestake.get(mp, 0) + (info[1] - info[2]) * 10**15
    pools = sorted(pools)
    user_capital = dict(zip(pools, mc.call_many([(p, "getUserCapital()", []) for p in pools], ["uint256"])))
    pool_node = dict(zip(pools, mc.call_many([(p, "getNodeAddress()", []) for p in pools], ["address"])))
    for mp in pools:
        owner = (pool_node[mp] or "").lower()
        if owner in borrowed:
            borrowed[owner] += max(0, (user_capital[mp] or 0) - prestake.get(mp, 0))

    # collateral
    print("  [RPL] computing node weights + collateral/oDAO split...", flush=True)
    node_pool = P * p_node // ONE
    weights = {a: node_weight(staked[a], borrowed[a], rpl_price, reg[a], slot_time, interval_duration) for a in addrs}
    total_weight = sum(weights.values())
    collat = {a: collateral_rpl(node_pool, w, total_weight) for a, w in weights.items()}
    total_collat = sum(collat.values())

    # oDAO
    odao_pool = P * p_odao // ONE
    mcount = r.call("rocketDAONodeTrusted", "getMemberCount()", [], ["uint256"])
    members = [m.lower() for m in mc.call_many([(r.get_address("rocketDAONodeTrusted"), "getMemberAt(uint256)", [i]) for i in range(mcount)], ["address"])]
    joined = mc.call_many([(r.get_address("rocketDAONodeTrusted"), "getMemberJoinedTime(address)", [m]) for m in members], ["uint256"])
    ptime = {m: min(interval_duration, snapshot_block_time - j) for m, j in zip(members, joined)}
    odao = oracle_dao_rpl(odao_pool, ptime)
    total_odao = sum(odao.values())

    # §5.4.1/§5.4.4 sanity: each distribution must land within ε of its pool size.
    eps = epsilon(node_count, minipool_count, vcount)
    if total_weight > 0 and abs(node_pool - total_collat) > eps:
        raise SystemExit(f"§5.4.1 collateral split off by {node_pool - total_collat} > ε={eps}")
    if abs(odao_pool - total_odao) > eps:
        raise SystemExit(f"§5.4.4 oDAO split off by {odao_pool - total_odao} > ε={eps}")

    pdao = P - total_collat - total_odao
    return {
        "addrs": addrs, "collat": collat, "odao": odao,
        "total_collat": total_collat, "total_odao": total_odao, "pdao": pdao,
        "total_weight": total_weight, "P": P, "canonical": d,
    }


def main():
    interval = int(sys.argv[1]) if len(sys.argv) > 1 else 46
    res = compute_rpl(interval)
    collat, odao = res["collat"], res["odao"]
    total_collat, total_odao, pdao = res["total_collat"], res["total_odao"], res["pdao"]
    total_weight, P, d = res["total_weight"], res["P"], res["canonical"]

    # compare
    pub = d["nodeRewards"]
    cm = sum(1 for a, nr in pub.items() if collat.get(a, 0) != int(nr["collateralRpl"]))
    om = sum(1 for a, nr in pub.items() if odao.get(a, 0) != int(nr["oracleDaoRpl"]))
    tr = d["totalRewards"]
    print(f"interval {interval}")
    print(f"  collateral mismatches: {cm}/{len(pub)}   total {total_collat} vs {tr['totalCollateralRpl']} ({total_collat-int(tr['totalCollateralRpl'])})")
    print(f"  oDAO       mismatches: {om}/{len(pub)}   total {total_odao} vs {tr['totalOracleDaoRpl']} ({total_odao-int(tr['totalOracleDaoRpl'])})")
    print(f"  pDAO residual: {pdao} vs {tr['protocolDaoRpl']} ({pdao-int(tr['protocolDaoRpl'])})")
    print(f"  totalNodeWeight: {total_weight} vs {tr['totalNodeWeight']} ({total_weight-int(tr['totalNodeWeight'])})")
    print(f"  conservation P = {P}; sum = {total_collat+total_odao+pdao}")


if __name__ == "__main__":
    main()
