"""Multicall3 batching for many eth_call reads at one historical block.

Results are cached per (block, target, calldata) so repeated runs are instant.
"""

from __future__ import annotations

import sys
import time

from ..contracts.abis import decode_result, encode_call
from .cache import Cache
from .el import ELClient

AGGREGATE3_SIG = "aggregate3((address,bool,bytes)[])"


class Multicall:
    def __init__(self, el: ELClient, address: str, block: int, cache: Cache | None = None,
                 batch_size: int = 800, progress: bool = True):
        self.el = el
        self.address = address
        self.block = block
        self.cache = cache
        self.batch_size = batch_size
        self.progress = progress

    def _cache_key(self, target: str, calldata: str) -> str:
        return f"call:{self.block}:{target.lower()}:{calldata}"

    def aggregate(self, calls: list[tuple[str, str]]) -> list[bytes | None]:
        """calls: list of (target, calldata_hex). Returns list of return-bytes
        (or None on failure / cache miss resolved by multicall)."""
        out: list[bytes | None] = [None] * len(calls)
        pending: list[int] = []
        # serve from cache first
        for i, (target, calldata) in enumerate(calls):
            if self.cache is not None:
                hit = self.cache.get(self._cache_key(target, calldata))
                if hit is not None:
                    out[i] = bytes.fromhex(hit) if hit else b""
                    continue
            pending.append(i)

        # only worth reporting when there are several network batches to run
        report = self.progress and len(pending) > self.batch_size
        n_batches = (len(pending) + self.batch_size - 1) // self.batch_size
        t0 = last = time.time()
        for bi, start in enumerate(range(0, len(pending), self.batch_size)):
            idxs = pending[start:start + self.batch_size]
            payload = [(calls[i][0], True, bytes.fromhex(calls[i][1][2:])) for i in idxs]
            data = encode_call(AGGREGATE3_SIG, [payload])
            (results,) = decode_result(["(bool,bytes)[]"], self.el.call(self.address, data, self.block))
            for j, i in enumerate(idxs):
                success, ret = results[j]
                val = ret if success else None
                out[i] = val
                if self.cache is not None and success:
                    self.cache.set(self._cache_key(*calls[i]), ret.hex())
            # throttle: report at most ~once/1.5s, and always the final batch
            now = time.time()
            if report and (now - last >= 1.5 or bi + 1 == n_batches):
                last = now
                done = min(start + self.batch_size, len(pending))
                print(f"      multicall {done}/{len(pending)} uncached "
                      f"(batch {bi + 1}/{n_batches}, {now - t0:.0f}s)",
                      file=sys.stderr, flush=True)
        return out

    def call_many(self, target_sig_args: list[tuple[str, str, list]], returns: list[str]):
        """Convenience: each item is (target_address, signature, args).
        Returns decoded scalar (returns has len 1) or tuple per call; None on revert."""
        calls = [(t, encode_call(sig, args)) for (t, sig, args) in target_sig_args]
        raws = self.aggregate(calls)
        decoded = []
        for raw in raws:
            if not raw:
                decoded.append(None)
            else:
                d = decode_result(returns, "0x" + raw.hex())
                decoded.append(d[0] if len(returns) == 1 else d)
        return decoded
