"""One-shot clean-room rewards-tree builder for a single interval.

Runs the full pipeline for interval N and writes a canonical
`rp-rewards-mainnet-N.json` (per-node amounts + merkleProof[], networkRewards,
totalRewards, merkleRoot) computed entirely from the spec + chain/beacon data.

Stages (each cached on disk; auto-run only when its cache is absent):
  1. scan_committees.py   N   beacon committees + RP duties   (~1.5-2 hr cold)
  2. scan_attestations.py N   attestation inclusion           (~7 min)
  3. scan_withdrawals.py  N   EL withdrawals (bonus input)    (~3 min)
then assembles RPL (§5.4) + smoothing-pool ETH (§5.5/§5.7), builds the Merkle
tree, and (unless --no-verify) diffs the result against the published tree.

Interval boundaries (§5.2) are derived from chain (the previous/own interval
`RewardSnapshot` events); the published canonical JSON is downloaded if absent and
used only as the verification oracle and for non-boundary metadata (file/ruleset
version, intervalsPassed).

Run: .venv/bin/python scripts/build_interval.py N [--out PATH] [--no-verify]
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import requests  # noqa: E402

from check_rpl_full import compute_rpl  # noqa: E402
from compute_sp import compute_sp  # noqa: E402

from rp_rewards.clients.cache import Cache  # noqa: E402
from rp_rewards.clients.el import ELClient  # noqa: E402
from rp_rewards.clients.multicall import Multicall  # noqa: E402
from rp_rewards.clients.beacon import BeaconClient  # noqa: E402
from rp_rewards.config import load_config  # noqa: E402
from rp_rewards.contracts.storage import ContractResolver  # noqa: E402
from rp_rewards.rewards.boundaries import load_boundaries  # noqa: E402
from rp_rewards.rewards.tree import build_rewards_tree, leaf_for_node  # noqa: E402

SPE = 32


def iso(ts: int) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def check_boundaries(bnd, pub: dict) -> None:
    """Assert the chain-derived §5.2 boundaries (blocks and start/end times) match
    the published metadata (the canonical JSON is only an oracle here)."""
    expected = {
        "consensusStartBlock": bnd.consensus_start_block,
        "consensusEndBlock": bnd.consensus_end_block,
        "executionStartBlock": bnd.execution_start_block,
        "executionEndBlock": bnd.execution_end_block,
        "startTime": iso(bnd.start_time),
        "endTime": iso(bnd.end_time),
    }
    for k, v in expected.items():
        if pub[k] != v:
            raise SystemExit(f"derived {k}={v} != canonical {pub[k]} (§5.2 boundary derivation)")
    print(f"  [bounds] §5.2 boundaries derived from chain match canonical: "
          f"CL {bnd.consensus_start_block}-{bnd.consensus_end_block} "
          f"EL {bnd.execution_start_block}-{bnd.execution_end_block} "
          f"endSlot {bnd.snapshot_end_slot}", flush=True)


def enabled_networks(r: ContractResolver, networks: set[int]) -> set[int]:
    """§5.6.2 set of enabled reward networks. Historically queried via
    `rocketNetworkManager.getNetworkEnabled(network)`; that contract is not
    deployed on the current Saturn mainnet (only the primary network 0 exists),
    so any elected non-zero network is invalid and remapped to 0. Network 0 is
    always valid."""
    valid = {0}
    try:
        mgr = r.get_address("rocketNetworkManager")
    except Exception:
        mgr = None
    if mgr and int(mgr, 16) != 0:
        for net in sorted(n for n in networks if n != 0):
            try:
                if r.call_address(mgr, "getNetworkEnabled(uint256)", [net], ["bool"]):
                    valid.add(net)
            except Exception:
                pass
    return valid


def ensure_canonical(interval: int, cfg) -> dict:
    path = ROOT / "data" / "canonical" / cfg.canonical_filename(interval)
    if not path.exists():
        print(f"downloading canonical interval {interval}...", flush=True)
        r = requests.get(f"{cfg.canonical_base_url}/{cfg.canonical_filename(interval)}", timeout=60)
        r.raise_for_status()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(r.content)
    return json.loads(path.read_text())


def cache_complete(cache_file: Path, key: str) -> bool:
    if not cache_file.exists():
        return False
    return Cache(cache_file).get(key) is not None


def run_stage(script: str, interval: int):
    print(f"\n=== running {script} {interval} ===", flush=True)
    subprocess.run([sys.executable, str(ROOT / "scripts" / script), str(interval)], check=True)


def ensure_scans(interval: int, cfg, end_epoch: int):
    cd = cfg.cache_dir
    if not cache_complete(cd / f"committees_{interval}.sqlite", f"c:{end_epoch}"):
        run_stage("scan_committees.py", interval)
    if not cache_complete(cd / f"attest_{interval}.sqlite", f"a:{end_epoch}"):
        run_stage("scan_attestations.py", interval)
    if not cache_complete(cd / f"withdrawals_{interval}.sqlite", f"w:{end_epoch}"):
        run_stage("scan_withdrawals.py", interval)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("interval", type=int)
    ap.add_argument("--out", type=str, default=None)
    ap.add_argument("--no-verify", action="store_true")
    args = ap.parse_args()
    interval = args.interval

    cfg = load_config()
    d = ensure_canonical(interval, cfg)

    # Derive interval boundaries from chain (§5.2) and check them against the
    # published canonical metadata (the canonical JSON is only an oracle here).
    el = ELClient(cfg.el_url)
    bnd = load_boundaries(cfg, el, BeaconClient(cfg.beacon_url), interval)
    check_boundaries(bnd, d)
    end_epoch = bnd.consensus_end_block // SPE

    ensure_scans(interval, cfg, end_epoch)

    print(f"\n=== assembling interval {interval} ===", flush=True)
    rpl = compute_rpl(interval, boundaries=bnd)
    sp = compute_sp(interval, boundaries=bnd)
    addrs = rpl["addrs"]
    collat, odao = rpl["collat"], rpl["odao"]
    node_eth = sp["node_eth"]
    node_voter = sp["node_voter"]

    # per-node rewardNetwork from chain (read at the derived snapshot block)
    block = bnd.execution_end_block
    cache = Cache(cfg.cache_dir / "el_calls.sqlite")
    r = ContractResolver(el, cfg.rocket_storage, block)
    mc = Multicall(el, cfg.multicall3, block, cache)
    nm = r.get_address("rocketNodeManager")
    print("  [tree] reading per-node reward networks...", flush=True)
    network = dict(zip(addrs, mc.call_many(
        [(nm, "getRewardNetwork(address)", [a]) for a in addrs], ["uint256"])))

    # §5.6.2: validate each elected reward network on-chain; remap invalid ones
    # to network 0 and record them in invalidNetworkNodes.
    valid_networks = enabled_networks(r, set(network.values()))

    # per-node leaves (every node with any nonzero reward) and network sub-totals
    nodes, leaves = [], []
    net_totals: dict[int, dict[str, int]] = {}
    invalid_network_nodes: dict[str, int] = {}
    for a in addrs:
        c, o = collat.get(a, 0), odao.get(a, 0)
        s, v = node_eth.get(a, 0), node_voter.get(a, 0)
        if c == 0 and o == 0 and s == 0 and v == 0:
            continue
        net = network[a]
        if net not in valid_networks:
            invalid_network_nodes[a] = net
            net = 0
        nodes.append((a, net, c, o, s, v))
        leaves.append(leaf_for_node(a, net, c, o, s, v))
        t = net_totals.setdefault(net, {"collateralRpl": 0, "oracleDaoRpl": 0, "smoothingPoolEth": 0})
        t["collateralRpl"] += c
        t["oracleDaoRpl"] += o
        # §5.5.5: voter ETH is paid through the smoothing-pool channel, so it is
        # folded into the per-network SmoothingPoolEth total (it stays a separate
        # field in the per-node leaf).
        t["smoothingPoolEth"] += s + v

    print(f"  [tree] building Merkle tree over {len(leaves)} leaves + per-node proofs...", flush=True)
    tree = build_rewards_tree(leaves)
    leaf_index = {h: i for i, h in enumerate(tree.leaves)}

    node_rewards = {}
    for (a, net, c, o, s, v), leaf in zip(nodes, leaves):
        proof = tree.proof(leaf_index[leaf])
        node_rewards[a] = {
            "rewardNetwork": net,
            "collateralRpl": str(c),
            "oracleDaoRpl": str(o),
            "smoothingPoolEth": str(s),
            "voterShareEth": str(v),
            "merkleProof": ["0x" + p.hex() for p in proof],
        }

    sp_balance = sp["sp_balance"]
    true_node_op = sp["true_node_op"]
    pool_staker = sp["true_pool_staker"]  # (SP + Vpend) - nodeOp - pdao - voter (§5.5.8)

    total_rewards = {
        "protocolDaoRpl": str(rpl["pdao"]),
        "totalCollateralRpl": str(rpl["total_collat"]),
        "totalOracleDaoRpl": str(rpl["total_odao"]),
        "totalSmoothingPoolEth": str(sp_balance),
        "poolStakerSmoothingPoolEth": str(pool_staker),
        "nodeOperatorSmoothingPoolEth": str(true_node_op),
        "totalNodeWeight": str(rpl["total_weight"]),
        "totalVoterShareEth": str(sp["true_voter_eth"]),
        "smoothingPoolVoterShareEth": str(sp["voter_eth_from_sp"]),
        "totalPdaoShareEth": str(sp["pdao_eth"]),
    }
    network_rewards = {
        str(net): {k: str(val) for k, val in net_totals[net].items()}
        for net in sorted(net_totals)
    }

    out = {
        "rewardsFileVersion": d["rewardsFileVersion"],
        "rulesetVersion": d["rulesetVersion"],
        "network": cfg.network,
        "index": interval,
        "startTime": iso(bnd.start_time),
        "endTime": iso(bnd.end_time),
        "consensusStartBlock": bnd.consensus_start_block,
        "consensusEndBlock": bnd.consensus_end_block,
        "executionStartBlock": bnd.execution_start_block,
        "executionEndBlock": bnd.execution_end_block,
        "intervalsPassed": d["intervalsPassed"],
        "merkleRoot": "0x" + tree.root.hex(),
        "totalRewards": total_rewards,
        "networkRewards": network_rewards,
        "nodeRewards": node_rewards,
        "invalidNetworkNodes": invalid_network_nodes,
    }

    out_path = Path(args.out) if args.out else ROOT / "data" / "generated" / cfg.canonical_filename(interval)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, indent=2))
    print(f"\nwrote {out_path}")
    print(f"  merkleRoot {out['merkleRoot']}  ({len(node_rewards)} nodes)")

    if not args.no_verify:
        verify(out, d)


def verify(out: dict, pub: dict):
    ok = True
    if out["merkleRoot"].lower() != pub["merkleRoot"].lower():
        ok = False
        print(f"  ROOT MISMATCH: ours {out['merkleRoot']} != published {pub['merkleRoot']}")
    pn, on = out["nodeRewards"], pub["nodeRewards"]
    if set(pn) != set(on):
        ok = False
        print(f"  NODE SET differs: ours {len(pn)} published {len(on)}")
    field_mismatch = proof_mismatch = 0
    for a, nr in on.items():
        ours = pn.get(a)
        if ours is None:
            continue
        for k in ("rewardNetwork", "collateralRpl", "oracleDaoRpl", "smoothingPoolEth", "voterShareEth"):
            if str(ours[k]) != str(nr[k]):
                field_mismatch += 1
                break
        if [p.lower() for p in ours["merkleProof"]] != [p.lower() for p in nr["merkleProof"]]:
            proof_mismatch += 1
    for k, val in pub["totalRewards"].items():
        if str(out["totalRewards"].get(k)) != str(val):
            ok = False
            print(f"  totalRewards.{k}: ours {out['totalRewards'].get(k)} != {val}")
    if field_mismatch or proof_mismatch:
        ok = False
        print(f"  per-node amount mismatches: {field_mismatch}; proof mismatches: {proof_mismatch}")
    print("\n  *** VERIFY PASS ***" if ok else "\n  !!! VERIFY FAILED")
    if not ok:
        sys.exit(1)


if __name__ == "__main__":
    main()
