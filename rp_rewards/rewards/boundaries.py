"""§5.2 interval boundary derivation from on-chain `RewardSnapshot` events.

The generator fixes each interval's consensus/execution start and end blocks
before any reward math runs (`getBlocksAndTimesForInterval`). Rather than trust
published metadata, these are read from chain:

  * **End snapshot (§5.2.2)** — the `RewardSnapshot` the oDAO submitted for this
    interval supplies `ConsensusEndBlock` / `ExecutionEndBlock` (the last
    non-missed slot of the interval and its EL block). For an interval not yet
    submitted, the caller passes `snapshot_end` instead (the spec feeds the end
    snapshot into the generator as an input).
  * **Start (§5.2.1)** — derived from the *previous* interval's `RewardSnapshot`:

        previousEpoch       = previousIntervalEvent.ConsensusBlock / slotsPerEpoch
        ConsensusStartBlock = (previousEpoch + 1) · slotsPerEpoch

    advanced slot-by-slot over any missed start slot to the first proposed block,
    which fixes `ExecutionStartBlock`. `StartTime`/`EndTime` are the wall-clock
    times of the start/end consensus blocks.

The event is read from whichever rewards-pool contract executed each interval
(`getClaimIntervalExecutionAddress` / `-Block`), which may be a *previous*
rewards-pool deployment across upgrades (`previousRewardsPoolAddresses`). The
submission tuple's leading fields (`rewardIndex`, `executionBlock`,
`consensusBlock`) are stable across ruleset versions, so they are decoded
positionally — agnostic to the trailing, version-specific array fields and to the
event's full-signature topic0.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..clients.beacon import BeaconClient
from ..clients.el import ELClient
from ..config import Config
from ..contracts.storage import ContractResolver

SLOTS_PER_EPOCH = 32


@dataclass(frozen=True)
class Boundaries:
    consensus_start_block: int
    consensus_end_block: int
    execution_start_block: int
    execution_end_block: int
    snapshot_end_slot: int  # §5.2.2 SnapshotEnd.Slot (interval's last slot)
    start_time: int
    end_time: int


def interval_end_slot(consensus_end_block: int) -> int:
    """§5.2.2 SnapshotEnd.Slot derived from ConsensusEndBlock: the last slot of the
    epoch containing it. Intervals are epoch-aligned (the next interval starts at
    the first slot of the following epoch), so the interval's true last slot is the
    epoch's last slot — which equals ConsensusEndBlock when that slot was proposed
    and exceeds it (by the missed-slot gap) when the final slot(s) were missed."""
    return (consensus_end_block // SLOTS_PER_EPOCH + 1) * SLOTS_PER_EPOCH - 1


def _snapshot_event(el: ELClient, resolver: ContractResolver, rewards_pool: str,
                    interval: int) -> tuple[int, int]:
    """Decode the `RewardSnapshot` event for `interval`, returning
    `(consensusBlock, executionBlock)`. Reads the rewards-pool contract that
    executed the interval (possibly a prior deployment) around its recorded
    execution block."""
    addr = resolver.call_address(
        rewards_pool, "getClaimIntervalExecutionAddress(uint256)", [interval], ["address"])
    blk = resolver.call_address(
        rewards_pool, "getClaimIntervalExecutionBlock(uint256)", [interval], ["uint256"])
    # Match by the indexed rewardIndex only — topic0 (the full submission-tuple
    # signature) differs across ruleset versions, but rewardIndex is topic1.
    topic1 = "0x" + interval.to_bytes(32, "big").hex()
    logs = el.get_logs(addr, [None, topic1], blk - 4, blk + 4)
    for lg in logs:
        data = bytes.fromhex(lg["data"][2:])
        off = int.from_bytes(data[0:32], "big")  # offset to the dynamic submission tuple
        if off + 96 > len(data):
            continue
        if int.from_bytes(data[off:off + 32], "big") != interval:  # rewardIndex
            continue
        execution_block = int.from_bytes(data[off + 32:off + 64], "big")
        consensus_block = int.from_bytes(data[off + 64:off + 96], "big")
        return consensus_block, execution_block
    raise RuntimeError(
        f"RewardSnapshot event for interval {interval} not found near block {blk} on {addr}")


def derive_boundaries(cfg: Config, el: ELClient, bc: BeaconClient,
                      resolver_latest: ContractResolver, interval: int,
                      snapshot_end: tuple[int, int] | None = None) -> Boundaries:
    """Derive interval boundaries per §5.2. `resolver_latest` must be bound to a
    recent block so the `getClaimIntervalExecution*` getters resolve. Pass
    `snapshot_end = (consensusEndBlock, executionEndBlock)` for an interval whose
    `RewardSnapshot` has not been submitted yet."""
    rewards_pool = resolver_latest.get_address("rocketRewardsPool")

    if snapshot_end is None:
        cons_end, exec_end = _snapshot_event(el, resolver_latest, rewards_pool, interval)
    else:
        cons_end, exec_end = snapshot_end

    prev_cons, _ = _snapshot_event(el, resolver_latest, rewards_pool, interval - 1)
    # The interval's nominal start slot is the first slot of the next epoch. StartTime
    # is its wall-clock time even when that slot is missed — symmetric to EndTime,
    # which uses SnapshotEnd.Slot (the epoch's last slot), not ConsensusEndBlock.
    start_slot = (prev_cons // SLOTS_PER_EPOCH + 1) * SLOTS_PER_EPOCH
    cons_start = start_slot
    blk = bc.block(cons_start)
    while blk is None:  # missed start slot: advance to the first proposed block
        cons_start += 1
        blk = bc.block(cons_start)
    exec_start = int(blk["message"]["body"]["execution_payload"]["block_number"])

    # §5.2.2: EndTime is the wall-clock time of SnapshotEnd.Slot — the interval's
    # last slot — NOT of ConsensusEndBlock (the last *non-missed* slot ≤ Slot).
    snapshot_end_slot = interval_end_slot(cons_end)

    return Boundaries(
        consensus_start_block=cons_start,
        consensus_end_block=cons_end,
        execution_start_block=exec_start,
        execution_end_block=exec_end,
        snapshot_end_slot=snapshot_end_slot,
        start_time=cfg.slot_time(start_slot),
        end_time=cfg.slot_time(snapshot_end_slot),
    )


def load_boundaries(cfg: Config, el: ELClient, bc: BeaconClient, interval: int,
                    snapshot_end: tuple[int, int] | None = None) -> Boundaries:
    """Convenience wrapper: build a resolver at the latest block and derive."""
    resolver = ContractResolver(el, cfg.rocket_storage, el.block_number())
    return derive_boundaries(cfg, el, bc, resolver, interval, snapshot_end)
