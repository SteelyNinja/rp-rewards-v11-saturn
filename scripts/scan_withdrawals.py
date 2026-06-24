"""M5 phase: scan EL withdrawals to RP minipool validators across the interval
(§5.7 bonus input).

Single forward pass over EL blocks [executionStartBlock, executionEndBlock] (the
in-interval scan only; the extra late-inclusion epoch is `duringInterval=false`
and accumulates no withdrawals, §5.2.3). Each block's `withdrawals[]` are filtered
to RP validator indices and recorded per beacon epoch as [idx, slot, amount_gwei]
(slot derived exactly from the block timestamp). Per-epoch lists are cached;
resumable per run.

Run: .venv/bin/python scripts/scan_withdrawals.py [interval]
"""

from __future__ import annotations

import itertools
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
from rp_rewards.rewards.boundaries import load_boundaries  # noqa: E402
from rp_rewards.config import load_config  # noqa: E402

SPE = 32
_local = threading.local()


def _session() -> requests.Session:
    s = getattr(_local, "s", None)
    if s is None:
        s = requests.Session()
        _local.s = s
    return s


def make_fetch(el_url):
    ids = itertools.count(1)

    def fetch(block):
        payload = {"jsonrpc": "2.0", "id": next(ids), "method": "eth_getBlockByNumber",
                   "params": [hex(block), False]}
        r = _session().post(el_url, json=payload, timeout=120)
        r.raise_for_status()
        return r.json()["result"]
    return fetch


def main():
    interval = int(sys.argv[1]) if len(sys.argv) > 1 else 46
    cfg = load_config()
    bnd = load_boundaries(cfg, ELClient(cfg.el_url), BeaconClient(cfg.beacon_url), interval)
    exec_start, exec_end = bnd.execution_start_block, bnd.execution_end_block
    start_slot, end_slot = bnd.consensus_start_block, bnd.consensus_end_block
    start_epoch, end_epoch = start_slot // SPE, end_slot // SPE

    cache = Cache(cfg.cache_dir / "el_calls.sqlite")
    wcache = Cache(cfg.cache_dir / f"withdrawals_{interval}.sqlite")

    rpv = cache.get(f"rp_validators:{interval}:v2")
    if not rpv:
        raise RuntimeError("rp_validators cache missing (run scan_committees first)")
    rp_indices = {int(i) for i in rpv}
    print(f"RP validator set: {len(rp_indices)} indices", flush=True)

    fetch = make_fetch(cfg.el_url)
    blocks = list(range(exec_start, exec_end + 1))
    by_epoch: dict[int, list] = defaultdict(list)
    t0 = time.time()
    CHUNK = 2048
    n_withdrawals = 0

    with ThreadPoolExecutor(max_workers=32) as ex:
        for ci in range(0, len(blocks), CHUNK):
            chunk = blocks[ci:ci + CHUNK]
            for blk in ex.map(fetch, chunk):
                ts = int(blk["timestamp"], 16)
                slot = (ts - cfg.genesis_time) // 12
                e = slot // SPE
                for w in blk.get("withdrawals") or []:
                    vi = int(w["validatorIndex"], 16)
                    if vi in rp_indices:
                        by_epoch[e].append([vi, slot, int(w["amount"], 16)])
                        n_withdrawals += 1
            done = chunk[-1]
            print(f"  block {done}/{exec_end} withdrawals={n_withdrawals} "
                  f"({(time.time()-t0)/60:.1f}m)", flush=True)

    for e in range(start_epoch, end_epoch + 1):
        wcache.set(f"w:{e}", by_epoch.get(e, []))
    print(f"withdrawal phase complete: {n_withdrawals} RP withdrawals across "
          f"{end_epoch - start_epoch + 1} epochs in {(time.time()-t0)/60:.1f}m", flush=True)


if __name__ == "__main__":
    main()
