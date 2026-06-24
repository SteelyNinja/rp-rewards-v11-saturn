"""M4 phase 1: fetch + cache beacon committees for all interval epochs.

Builds, per epoch: committee sizes for every (slot, committee) and the duty
(slot, committee, position) of every RP validator. Cached to disk; resumable.

Run: .venv/bin/python scripts/scan_committees.py [interval]
"""

from __future__ import annotations

import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import requests

try:
    import orjson  # optional: ~2-3x faster parse of the large /committees payloads
    _loads = orjson.loads
except ImportError:
    _loads = json.loads

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from rp_rewards.clients.beacon import BeaconClient  # noqa: E402
from rp_rewards.clients.cache import Cache  # noqa: E402
from rp_rewards.clients.el import ELClient  # noqa: E402
from rp_rewards.clients.multicall import Multicall  # noqa: E402
from rp_rewards.config import load_config  # noqa: E402
from rp_rewards.contracts.storage import ContractResolver  # noqa: E402
from rp_rewards.rewards.boundaries import load_boundaries  # noqa: E402

STAKING = 2

# per-worker globals (set once via the pool initializer; avoids re-pickling the
# RP validator set for every one of the ~6,300 tasks)
_W: dict = {}


# getValidatorInfo tuple (RocketMegapoolManager, public ABI). Bool flags start at
# index 4: staked, exited, inQueue, inPrestake, expressUsed, dissolved, exiting, locked.
MEGAPOOL_VALIDATOR_INFO = (
    "(uint32,uint32,uint32,uint32,bool,bool,bool,bool,bool,bool,bool,bool,uint64,uint64)"
)


def _minipool_pubkeys(mc, r):
    """Pubkeys of all Staking minipools."""
    nm, mm = r.get_address("rocketNodeManager"), r.get_address("rocketMinipoolManager")
    node_count = r.call("rocketNodeManager", "getNodeCount()", [], ["uint256"])
    addrs = [a.lower() for a in mc.call_many([(nm, "getNodeAt(uint256)", [i]) for i in range(node_count)], ["address"])]
    vcounts = mc.call_many([(mm, "getNodeValidatingMinipoolCount(address)", [a]) for a in addrs], ["uint256"])
    calls = []
    for a, c in zip(addrs, vcounts):
        calls += [(mm, "getNodeValidatingMinipoolAt(address,uint256)", [a, i]) for i in range(c)]
    minipools = [m.lower() for m in mc.call_many(calls, ["address"])]
    status = mc.call_many([(m, "getStatus()", []) for m in minipools], ["uint8"])
    pubkey = mc.call_many([(mm, "getMinipoolPubkey(address)", [m]) for m in minipools], ["bytes"])
    return {"0x" + (pk.hex() if isinstance(pk, (bytes, bytearray)) else pk)
            for st, pk in zip(status, pubkey) if st == STAKING and pk and len(pk) == 48}


def _megapool_pubkeys(mc, r):
    """Pubkeys of megapool validators that have reached the Beacon chain (staked,
    exiting, or exited). Pending/prestake/queued/dissolved validators have no
    Beacon duties, so they are excluded. The WasActive activation/exit gate
    (§5.5.1, against the real Beacon activation_epoch) is applied later at scoring
    time -- over-including here is harmless (no committee duties to capture)."""
    mgr = r.get_address("rocketMegapoolManager")
    vcount = r.call("rocketMegapoolManager", "getValidatorCount()", [], ["uint256"])
    recs = mc.call_many([(mgr, "getValidatorInfo(uint256)", [i]) for i in range(vcount)],
                        ["bytes", MEGAPOOL_VALIDATOR_INFO, "address", "uint32"])
    out = set()
    for rec in recs:
        if rec is None:
            continue
        pk, info = rec[0], rec[1]
        staked, exited, exiting = info[4], info[5], info[10]
        if not (staked or exited or exiting):
            continue
        h = "0x" + (pk.hex() if isinstance(pk, (bytes, bytearray)) else pk)
        if len(h) == 98:
            out.add(h)
    return out


def load_rp_validator_indices(interval, cfg, el, mc, r, bc, cache, slot):
    """Return {beacon_index: pubkey} for the RP validator set: staking minipools
    plus Beacon-present megapool validators (§5.5.1)."""
    key = f"rp_validators:{interval}:v2"  # v2: now includes megapool validators
    cached = cache.get(key)
    if cached is not None:
        return {int(k): v for k, v in cached.items()}
    pubkeys = sorted(_minipool_pubkeys(mc, r) | _megapool_pubkeys(mc, r))
    recs = bc.validators_by_pubkeys(slot, pubkeys)
    out = {int(v["index"]): v["validator"]["pubkey"] for v in recs}
    cache.set(key, {str(k): v for k, v in out.items()})
    return out


def _init_worker(beacon_url: str, rp_set_str: set[str]):
    """Pool initializer: one Session + the RP validator set (as strings) per worker."""
    _W["url"] = beacon_url
    _W["rp"] = rp_set_str
    _W["s"] = requests.Session()


def fetch_epoch(epoch: int):
    s, beacon_url, rp_set = _W["s"], _W["url"], _W["rp"]
    r = s.get(f"{beacon_url}/eth/v1/beacon/states/{epoch * 32}/committees",
              params={"epoch": epoch}, timeout=180)
    r.raise_for_status()
    sizes: dict[str, dict[str, int]] = {}
    duties: dict[str, list[int]] = {}
    # validator indices are kept as the raw JSON strings — membership against the
    # string set avoids int() on every one of the ~1M validators per epoch.
    for c in _loads(r.content)["data"]:
        slot, cidx = c["slot"], int(c["index"])
        vals = c["validators"]
        sizes.setdefault(slot, {})[str(cidx)] = len(vals)
        for pos, v in enumerate(vals):
            if v in rp_set:
                duties[v] = [int(slot), cidx, pos]
    return epoch, {"sizes": sizes, "duties": duties}


def main():
    interval = int(sys.argv[1]) if len(sys.argv) > 1 else 46
    cfg = load_config()
    el = ELClient(cfg.el_url)
    bc = BeaconClient(cfg.beacon_url)
    bnd = load_boundaries(cfg, el, bc, interval)  # §5.2 boundaries from chain
    block, start_slot, end_slot = bnd.execution_end_block, bnd.consensus_start_block, bnd.consensus_end_block
    start_epoch, end_epoch = start_slot // 32, end_slot // 32

    cache = Cache(cfg.cache_dir / "el_calls.sqlite")
    comcache = Cache(cfg.cache_dir / f"committees_{interval}.sqlite")
    r = ContractResolver(el, cfg.rocket_storage, block)
    mc = Multicall(el, cfg.multicall3, block, cache)

    rp = load_rp_validator_indices(interval, cfg, el, mc, r, bc, cache, end_slot)
    rp_set = {str(i) for i in rp}  # match raw JSON index strings (no per-validator int())
    print(f"interval {interval}: RP validators {len(rp_set)}, epochs {start_epoch}..{end_epoch} "
          f"({end_epoch - start_epoch + 1})", flush=True)

    if len(sys.argv) > 2:  # test cap: only the first N epochs
        end_epoch = start_epoch + int(sys.argv[2]) - 1
    epochs = [e for e in range(start_epoch, end_epoch + 1) if comcache.get(f"c:{e}") is None]
    print(f"epochs to fetch: {len(epochs)}", flush=True)
    # JSON parse + membership scan is CPU-bound and holds the GIL, so parse in
    # parallel processes (one core each); extra workers overlap beacon/network wait.
    # Override with COMMITTEE_WORKERS when the beacon node is the bottleneck.
    workers = int(os.environ.get("COMMITTEE_WORKERS", (os.cpu_count() or 4) + 2))
    t0 = time.time()
    done = 0
    with ProcessPoolExecutor(max_workers=workers,
                             initializer=_init_worker,
                             initargs=(cfg.beacon_url, rp_set)) as ex:
        for epoch, data in ex.map(fetch_epoch, epochs, chunksize=4):
            comcache.set(f"c:{epoch}", data)
            done += 1
            if done % 100 == 0:
                rate = done / (time.time() - t0)
                print(f"  {done}/{len(epochs)} epochs ({rate:.1f}/s, ETA {(len(epochs)-done)/rate/60:.0f}m)", flush=True)
    print(f"committee phase complete with {workers} workers in {(time.time()-t0)/60:.1f}m", flush=True)


if __name__ == "__main__":
    main()
