"""M4 phase 2: scan block attestations once and record, per interval epoch, the
set of RP validators whose attestation duty was included on-chain (§5.5.2.1).

Single forward pass over blocks [start_slot+1, end_slot+1+32] (the one-epoch
late-inclusion window, §5.2.3). A sliding 2-epoch committee window keeps memory
bounded; each block is fetched exactly once (persistent pool, thread-local
sessions). Per-epoch attested sets are cached; resumable per run.

Run: .venv/bin/python scripts/scan_attestations.py [interval]
"""

from __future__ import annotations

import sys
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from rp_rewards.clients.beacon import BeaconClient  # noqa: E402
from rp_rewards.clients.cache import Cache  # noqa: E402
from rp_rewards.clients.el import ELClient  # noqa: E402
from rp_rewards.config import load_config  # noqa: E402
from rp_rewards.rewards.boundaries import load_boundaries  # noqa: E402
from rp_rewards.rewards.scan import bit, present_committees  # noqa: E402

SPE = 32
_local = threading.local()


def _session() -> requests.Session:
    s = getattr(_local, "s", None)
    if s is None:
        s = requests.Session()
        _local.s = s
    return s


def make_fetch(beacon_url):
    def fetch(slot):
        r = _session().get(f"{beacon_url}/eth/v1/beacon/blocks/{slot}/attestations", timeout=60)
        if r.status_code == 404:
            return slot, None
        r.raise_for_status()
        return slot, r.json()["data"]
    return fetch


def main():
    interval = int(sys.argv[1]) if len(sys.argv) > 1 else 46
    cfg = load_config()
    bnd = load_boundaries(cfg, ELClient(cfg.el_url), BeaconClient(cfg.beacon_url), interval)
    start_slot, end_slot = bnd.consensus_start_block, bnd.consensus_end_block
    start_epoch, end_epoch = start_slot // SPE, end_slot // SPE
    if len(sys.argv) > 2:  # test cap: only the first N epochs
        end_epoch = start_epoch + int(sys.argv[2]) - 1
        end_slot = end_epoch * SPE + (SPE - 1)
    comcache = Cache(cfg.cache_dir / f"committees_{interval}.sqlite")
    attcache = Cache(cfg.cache_dir / f"attest_{interval}.sqlite")

    # sliding committee window: epoch -> (rp_at, sizes)
    com_mem: dict[int, tuple[dict, dict]] = {}

    def get_com(e):
        cm = com_mem.get(e)
        if cm is None:
            com = comcache.get(f"c:{e}")
            if com is None:
                raise RuntimeError(f"committees for epoch {e} not cached (run phase 1)")
            rp_at: dict[tuple[int, int], dict[int, int]] = defaultdict(dict)
            for idx, (slot, cidx, pos) in com["duties"].items():
                rp_at[(slot, cidx)][pos] = int(idx)
            cm = (rp_at, com["sizes"])
            com_mem[e] = cm
            com_mem.pop(e - 2, None)  # evict
        return cm

    attested: dict[int, dict] = defaultdict(dict)  # epoch -> {attested idx: duty_slot}
    fetch = make_fetch(cfg.beacon_url)
    slots = list(range(start_slot + 1, end_slot + 1 + SPE + 1))
    t0, last_finalized = time.time(), start_epoch - 1
    CHUNK = 2048

    with ThreadPoolExecutor(max_workers=32) as ex:
        for ci in range(0, len(slots), CHUNK):
            chunk = slots[ci:ci + CHUNK]
            for slot, atts in ex.map(fetch, chunk):
                if not atts:
                    continue
                for att in atts:
                    dd = int(att["data"]["slot"])
                    e = dd // SPE
                    if e < start_epoch or e > end_epoch:
                        continue
                    rp_at, sizes = get_com(e)
                    sizes_d = sizes[str(dd)]
                    agg = bytes.fromhex(att["aggregation_bits"][2:])
                    offset = 0
                    for c in present_committees(att["committee_bits"]):
                        size = sizes_d[str(c)]
                        here = rp_at.get((dd, c))
                        if here:
                            for pos, idx in here.items():
                                if bit(agg, offset + pos):
                                    attested[e][idx] = dd  # duty slot
                        offset += size
            # finalize epochs whose inclusion window has fully closed
            max_slot_done = chunk[-1]
            ready = (max_slot_done - SPE) // SPE - 1  # epochs with window end < max_slot_done
            while last_finalized < min(ready, end_epoch):
                last_finalized += 1
                attcache.set(f"a:{last_finalized}", {str(k): v for k, v in attested.pop(last_finalized, {}).items()})
            print(f"  slot {max_slot_done}/{slots[-1]} finalized<= {last_finalized} "
                  f"({(time.time()-t0)/60:.1f}m)", flush=True)

    while last_finalized < end_epoch:
        last_finalized += 1
        attcache.set(f"a:{last_finalized}", {str(k): v for k, v in attested.pop(last_finalized, {}).items()})
    print(f"attestation phase complete in {(time.time()-t0)/60:.1f}m", flush=True)


if __name__ == "__main__":
    main()
