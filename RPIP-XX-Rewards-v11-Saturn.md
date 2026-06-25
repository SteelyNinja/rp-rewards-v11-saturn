# RPIP-XX: Rewards Calculation Specification, Ruleset v11 (Saturn)

| | |
|---|---|
| **RPIP** | XX |
| **Title** | Rewards Calculation Specification, Ruleset v11 (Saturn) |
| **Description** | Code-exact specification of the v11 rewards tree generator, adding megapools and a node/voter/pDAO smoothing-pool split. |
| **Author** | Reverse-engineered from `smartnode` v1.20.5 |
| **Discussion** | *(link)* |
| **Status** | Informational (reverse-engineered; not yet ratified) |
| **Type** | Protocol |
| **Category** | Core |
| **Created** | 2026-06-23 |
| **Requires** | RPIP-30 (node-weight curve), RPIP-51 (rewards calc v8), RPIP-52 (tree v9), RPIP-53 (tree v10) |

---

## Update

This document is **reverse-engineered**, not a ratified RPIP. No official
*rewards-calculation-spec* has been published for ruleset v11. It was
reconstructed by reading the generator and its supporting code in `smartnode`
tag **v1.20.5**; **the implementation is the source of truth, and where this
document and the code disagree, the code wins.** It is written here in the exact
form of RPIP-53 so that it can serve as a build-to specification and, if
desired, be promoted to a formal RPIP.

---

## Abstract

This proposal specifies, to the wei, how Rocket Pool computes node-operator
rewards for **ruleset v11 ("Saturn")**. Each interval (≈ one month) the protocol
distributes two independent pools:

1. **RPL inflation** — newly minted RPL split into a *collateral (node operator)*
   share weighted by the RPIP-30 curve, an *Oracle DAO* time-weighted share, and
   a *Protocol DAO* residual.
2. **Smoothing Pool ETH** — accumulated priority fees / MEV split into a
   *node-operator attestation* share, a *megapool voter* share, a *Protocol DAO*
   share, *consensus-income bonuses*, and a *pool-staker (rETH)* residual.

The output is two files: a consensus-critical **rewards file** (SSZ, version 4)
carrying per-claimer amounts and a Merkle root, and a non-consensus
**performance file** carrying per-validator statistics.

This builds on top of v10 specified in RPIP-53 and v9 specified in RPIP-52; those
proposals are **required** to be accepted prior to / at the same time as this
one. v11 is a strict superset of v10: it adds first-class megapool support and a
three-way smoothing-pool revenue split (node / voter / pDAO) layered on top of
the v10 consensus-income bonus and the v8/RPIP-30 node-weight curve.

| Field | Value |
|---|---|
| Ruleset version | 11 (`getRulesetVersion()` returns `11`) |
| Rewards file version | 4 (`SSZFile_v2`, `RewardsFileVersion = 4`) |
| Performance file version | `PerformanceFile_v1` |
| Derived from | `smartnode` tag v1.20.5 |

---

## Motivation

Every interval Rocket Pool hands out **two completely separate pots**: a pot of
**new RPL** (inflation) and a pot of **ETH** (tips/MEV that piled up in the
Smoothing Pool). The generator's job is to compute exactly how much of each pot
every node operator gets, then write it into a claimable Merkle tree. The v11
ruleset must additionally account for **megapools** (Saturn), which did not exist
under v9/v10.

### Pot 1 — the new RPL

Sliced into three groups by governance-set percentages: **node operators**, the
**Oracle DAO**, and the **Protocol DAO** (treasury).

1. **Node operators' slice** is split by a *weight* score that rewards staking
   RPL, but with **diminishing returns** (RPIP-30). Compare your staked RPL's ETH
   value to the ETH you've borrowed from the pool:
   - At or under **15 %**: weight rises linearly with RPL staked.
   - Over 15 %: a **logarithmic curve** — still more reward for more RPL, but each
     extra RPL does less (stops whales dominating).
   - Registered partway through? Weight scaled down by time present.
   - Your RPL = node slice × (your weight ÷ total weight).
2. **Oracle DAO slice** is split by **time served** in the interval.
3. **Protocol DAO slice** gets **everything left over** — including all rounding
   crumbs — so the three slices sum to the pot exactly.

### Pot 2 — the ETH (Smoothing Pool)

Skipped on interval 0 or if the pot is empty. Otherwise split into **five**
groups: node operators, **voters**, the Protocol DAO, **bonuses**, and rETH
holders (passive stakers, who get the leftovers).

1. **Score every successful attestation.** Each time a validator does its job it
   earns a *score* based on its bond and commission. Megapool validators also
   generate a separate **voter score** and **pDAO score** (from the borrowed
   portion); old-style minipools generate neither.
2. **Turn score totals into ETH:** node-operator ETH, voter ETH (+ any voter ETH
   that already left megapools), and pDAO ETH — each = pot × (that score total ÷
   number of attestations).
3. **Node-operator ETH** is shared out **by attestation performance**.
4. **Voter ETH — the twist:** shared out **by RPL staked**, not by validation.
   Your "vote-eligible RPL" is your stake **capped at 150 %** of your bonded ETH's
   RPL value. The *size* of the voter pot comes from validators attesting, but
   *who gets it* is decided by who holds RPL.
5. **Bonuses** (newer minipools only): qualifying minipools get an extra reward
   (commission capped at 14 %); if there isn't enough ETH for all bonuses they're
   scaled down to fit.
6. **rETH holders** get whatever remains — a pure leftover that absorbs all
   rounding so everything balances perfectly.

### The golden rule

Both pots always reconcile to the original total **down to the last wei**.
Rounding dust is deliberately pushed into the leftover buckets (Protocol DAO for
RPL, rETH holders for ETH). For ETH:

> rETH holders + node operators + voters + treasury = whole ETH pot (+ pending voter ETH)

**One sentence:** validation work decides *how big* the node-operator and voter
pots are; the node-operator pot is then shared by *performance*, the voter pot by
*RPL staked*, and the treasury / rETH holders absorb the rounding so the books
balance to the penny.

### Comparison: v9 / v10 vs. v11

`generator-impl-v9-v10.go` (rulesets 9 and 10) predates megapools. v11 is a
strict superset; the material changes:

| Area | v9 / v10 | v11 |
|---|---|---|
| **Megapools** | Not modeled | First-class: megapool index map, per-validator scoring, normalized bond, `GetMegapoolEligibleBorrowedEth` |
| **Voter share** | Does not exist | §5.5 — sized by megapool attestations + voter TWA, distributed by vote-eligible RPL |
| **pDAO ETH share** | Does not exist (pDAO gets RPL only) | §5.6 — `pdaoEth` carved from the SP by `totalPdaoScore` |
| **Pending voter ETH** | n/a | `Vpend` folded into the distributable total and conservation identity |
| **RPL stake in weight** | Legacy staked RPL only | `LegacyStakedRPL + MegapoolStakedRPL` |
| **`calculateNodeRewards` return** | `(poolStaker, nodeOp, bonusScalar)` | `nodeRewards{poolStaker, nodeOp, pdao, voter, bonusScalar}` |
| **Conservation identity** | `poolStaker + nodeOp = SP` | `poolStaker + nodeOp + voter + pdao = SP + Vpend` |
| **Performance file** | Minipool performance only | Adds `MegapoolPerformance` (per-validator + `VoterShare`) |
| **ε (epsilon)** | `2·max(nodeCount, minipoolCount)` | adds `+ Σ megapool validator counts` |

**v9 vs. v10** (both in `generator-impl-v9-v10.go`, gated by `RulesetVersion >= 10`):
v10 introduced the **consensus-income bonus** (§5.7: `GetMinipoolFeeWithBonus`,
`calculateNodeBonuses`, `BonusScalar`, the 14 % fee cap, per-slot withdrawal
accumulation). v9 has none of this. v11 carries the v10 bonus logic forward
unchanged for legacy minipools (megapools do not receive the minipool consensus
bonus).

**Unchanged across v9 → v11:** the RPIP-30 node-weight function (§5.4.2), Oracle
DAO time-weighting (§5.4.4), pDAO-as-RPL-residual (§5.4.5), the minipool
per-attestation pseudo-score `((1−φ)·b/32) + φ` (§5.4.7), and the `index = 0` /
zero-SP-balance short circuits.

---

## Important Clarification

This proposal specifies **how the rewards tree is computed**, not the on-chain
claim mechanics, the inflation schedule, or the revenue-split governance.

1. **Determinism is mandatory.** The Oracle DAO reaches consensus on rewards by
   each member independently regenerating the tree and submitting the Merkle
   root. Every member must produce **bit-identical** trees. All ordering (map →
   slice conversions, missed-attestation slot lists) is explicitly sorted before
   hashing (`generateTree`, lines 200–209) for exactly this reason.
2. **Single end snapshot.** Scoring inputs that vary over the interval (megapool
   revenue-split shares, node fees, bonds, RPL price, oDAO membership) are read
   from one *end-of-interval snapshot* and applied uniformly across the whole
   interval, **except** where a value is explicitly evaluated **at block time**
   (the Smoothing-Pool opt-in window, minipool `Staking` state, and per-slot
   withdrawal bonus gates). See §5.4.6.
3. **Truncation sinks.** Integer division loses dust. The dust is deliberately
   routed to two residual buckets so totals reconcile exactly: the **Protocol
   DAO** for RPL (§5.4.5) and **rETH holders** for ETH (§5.5.8).
4. **Two output files.** A consensus-critical **rewards file** (SSZ, version 4)
   carries the per-claimer reward amounts and the Merkle proofs; a non-consensus
   **performance file** carries per-validator attestation statistics for display.
5. **No floating point.** All arithmetic on the consensus path is integer
   arithmetic.

---

## Specification

The specification builds on top of v10 specified in RPIP-53 and v9 specified in
RPIP-52. Those proposals are **required** to be accepted prior to / at the same
time as this one.

### 5.1 Notation and conventions

- All quantities are non-negative integers in **wei** (1 ETH = 1 RPL unit =
  `1e18`) unless noted. Fixed-point values carry an implicit `1e18` scale; a
  `1e18`-scaled "one" is the *unit*.
- `a · b` is integer multiplication; `a / b` is **truncating** integer division
  (Go `big.Int.Div`/`Quo`; all operands here are non-negative so both floor).
  **Division order is significant** — this spec preserves the code's order.
- Contract / state accessors are written `Object.Field` or `Method()` and refer
  to values captured from the network state at the interval-end EL snapshot
  block, unless a *block-time-local* value is explicitly indicated.
- An **interval** is one rewards period. `index` is the interval number. Interval
  0 has no smoothing-pool rewards (no discrete start time).
- `ε` (epsilon) is the permitted rounding slack from integer truncation. In
  `generateTree`:
  - if `nodeCount > minipoolCount`: `ε = nodeCount`
  - else: `ε = 2 · ( minipoolCount + Σ_nodes |megapool.Validators| )`

  (`generateTree`, lines 153–169). The approximation path computes an analogous
  `ε` using `megapool.ActiveValidatorCount`.

**Constants:**

| Symbol | Value | Source |
|---|---|---|
| `1E` | `1e18` | `oneEth` |
| `32E` | `32e18` | `thirtyTwoEth` |
| `16E` | `16e18` | `sixteenEth` |
| `10E` | `1e19` | `tenEth` |
| `1.5E` | `15e17` | inline (`15e17`) |
| `0.10E` | `1e17` | `pointOneEth` |
| `0.04E` | `4e16` | `pointOhFourEth` |
| `0.14E` | `14e16` | `fourteenPercentEth` |
| `13E` | `13e18` | `_13_Eth` |
| `13.6137E` | `136137·1e14` | `_13_6137_Eth` |
| `15E` | `15e18` | `fifteenEth` (used as the *15 %* threshold) |
| `100` | `100` | `oneHundred` |
| `100E` | `100e18` | `oneHundredEth` |

### 5.2 Scheduling and target blocks

Each interval is bounded by two consensus-layer slots and their corresponding
execution-layer blocks, fixed before any reward math runs
(`getBlocksAndTimesForInterval`, `calculateEthRewards`).

#### 5.2.1 Interval start

Derived from the **previous interval's** `RewardSnapshot` event
(`GetRewardSnapshotEvent(previousRewardsPoolAddresses, index-1)`):

```
previousEpoch       = previousIntervalEvent.ConsensusBlock / slotsPerEpoch
ConsensusStartBlock = (previousEpoch + 1) · slotsPerEpoch        // first slot of the next epoch
```

The slot `(previousEpoch + 1) · slotsPerEpoch` is the interval's **nominal start
slot**. If it is a **missed slot** (no beacon block), advance it slot by slot
until a proposed block is found; that block fixes `ConsensusStartBlock` /
`ExecutionStartBlock` (`getBlocksAndTimesForInterval`, lines 1750–1783). A
pre-merge start instead uses `previousIntervalEvent.ExecutionBlock + 1`.
`StartTime` = wall-clock time of the **nominal start slot** (not of the advanced
`ConsensusStartBlock`) — symmetric to `EndTime`, which uses `SnapshotEnd.Slot`
(the epoch's last slot) rather than `ConsensusEndBlock` (§5.2.2).

#### 5.2.2 Interval end (the snapshot)

The end is supplied to the generator as a `SnapshotEnd` (`generator.go:100`):

```
SnapshotEnd.Slot           = last slot of the interval
SnapshotEnd.ConsensusBlock = last *non-missed* slot ≤ Slot   (the snapshot CL block)
SnapshotEnd.ExecutionBlock = EL block number of ConsensusBlock

ConsensusEndBlock = SnapshotEnd.ConsensusBlock
ExecutionEndBlock = SnapshotEnd.ExecutionBlock
EndTime           = wall-clock time of SnapshotEnd.Slot
```

The interval-end **epoch** used for several eligibility tests is
`intervalEndEpoch = BeaconSlotNumber / slotsPerEpoch` (the snapshot slot's epoch).
`intervalSeconds = elEndTime − elStartTime` is used only for logging; the RPL
participation scalers use `IntervalDuration` from the network state (§5.4).

#### 5.2.3 Timing of state collection (finality)

The generator operates on a finalized snapshot block. The attestation scan walks
every epoch from `ConsensusStartBlock/slotsPerEpoch` to
`ConsensusEndBlock/slotsPerEpoch` **inclusive**, then scans **one additional
epoch** (`endEpoch + 1`) to capture attestations whose duty slot fell in the
interval but which were *included* in the first epoch after it
(`processAttestationsBalancesAndWithdrawalsForInterval`, lines 1082–1102). The
extra epoch is processed with `duringInterval = false`: no new duties are
assigned and no withdrawals are accumulated in it — it only resolves late
inclusions of in-interval duties.

### 5.3 Reward categories

Each interval distributes two independent pools, computed in this order
(`generateTree`):

1. **RPL inflation rewards** (`calculateRplRewards`, §5.4) — newly minted RPL,
   split into *collateral (node)*, *Oracle DAO*, and *Protocol DAO* shares.
2. **Smoothing Pool ETH rewards** (`calculateEthRewards(true)`, §5.5) —
   accumulated priority fees / MEV ETH, split into *node-operator attestation
   share*, *megapool voter share*, *pDAO share*, *consensus-income bonuses*, and
   the *pool-staker (rETH)* residual.

Then the per-node and per-network reward maps are serialized and the **Merkle
tree** is built (§5.6).

### 5.4 RPL inflation rewards

Let `P` = `NetworkDetails.PendingRPLRewards` (newly minted RPL pending for the
interval). It is an **error** if `P = 0` (the interval cannot be used for a
submission).

Protocol percentages (all `1e18`-scaled fractions, from on-chain settings):
`pNode` = `NodeOperatorRewardsPercent`, `pODao` =
`TrustedNodeOperatorRewardsPercent`, `pPdao` = `ProtocolDaoRewardsPercent`.

Nominal pool sizes:

```
nodePool  = P · pNode / 1E          // total collateral RPL
oDaoPool  = P · pODao / 1E          // total Oracle DAO RPL
pdaoPool  = P · pPdao / 1E          // baseline; recomputed as residual below
```

#### 5.4.1 Collateral (node operator) RPL — RPIP-30 weighted

Each node `i` has a **weight** `W_i` (§5.4.2) and `Wtot = Σ_i W_i`.

If `Wtot > 0`:

```
For each node i:  nodeRpl_i = nodePool · W_i / Wtot        (= 0 if W_i ≤ 0)
totalCollateral = Σ_i nodeRpl_i
```

(`calculateNodeRplRewards`: returns `0` when `W_i ≤ 0`; otherwise
`nodePool · W_i / Wtot`.) `TotalNodeWeight` is recorded in the rewards file.
Sanity: `|nodePool − totalCollateral| ≤ ε`, else abort. If `Wtot = 0` (no
eligible nodes): `totalCollateral = 0` and the entire `nodePool` rolls into the
pDAO (§5.4.5).

#### 5.4.2 Node weight `W_i` (RPIP-30)

Per node, computed in `GetNodeWeight` / `CalculateNodeWeights`
(`network-state.go:424`, `:453`).

Inputs:
- `B_i` = **eligible borrowed ETH** = `GetMinipoolEligibleBorrowedEth` +
  `GetMegapoolEligibleBorrowedEth` (§5.4.3).
- `S_i` = `LegacyStakedRPL + MegapoolStakedRPL` (both count toward RPL rewards).
- `ρ` = `RplPrice` (ETH per RPL, `1e18`-scaled).

Staked-RPL value in ETH and its ratio to borrowed ETH
(`GetStakedRplValueInEthAndPercentOfBorrowedEth`):

```
stakedRplValueInEth  = S_i · ρ / 1E
percentOfBorrowedEth = stakedRplValueInEth · 100E / B_i      (0 if B_i = 0)
```

Weight (piecewise; `percentOfBorrowedEth` is `1e18`-scaled where `15E` ≡ 15 %):

```
if percentOfBorrowedEth ≤ 15E:
    W_i = stakedRplValueInEth · 100
else:
    W_i = ( (13.6137E + 2 · ln(percentOfBorrowedEth − 13E)) · B_i ) / 1E
```

`ln` is the fixed-point natural log in `math.go`:
`ln(x) = (1E · log2(x)) / log2(e)`, with `log2(e) = 1_442695040888963407` and
`log2` computed by MSB + 60 iterations of binary fractional refinement.

If `B_i ≤ 0` then `W_i = 0` (computed before `GetNodeWeight` is even called).

**Participation scaling:** if the node registered partway through the interval
(`eligibleDuration = slotTime − registrationTime < IntervalDuration`, where
`slotTime` is the snapshot slot's wall-clock time):

```
W_i = W_i · eligibleSeconds / intervalDurationSeconds
```

#### 5.4.3 Eligible borrowed ETH

**Minipools** (`GetMinipoolEligibleBorrowedEth`, `network-state.go:516`): sum of
`UserDepositBalance` over minipools that *exist*, are `Staking`, exist on Beacon
(`MinipoolValidatorDetails` present), and have **not** exited as of the
interval-end epoch (`ExitEpoch > intervalEndEpoch`).

**Megapools** (`GetMegapoolEligibleBorrowedEth`, `network-state.go:546`): start
from megapool `UserCapital`, then **subtract** the user (borrowed) ETH of every
validator still `InPrestake`:

```
validatorUserEth = mEthToWei(LastRequestedValue) − mEthToWei(LastRequestedBond)
```

Returns `0` if no megapool is deployed or the megapool is unknown.

#### 5.4.4 Oracle DAO RPL — time-weighted

Each oDAO member's reward is proportional to its **participation time**:

```
participationTime_m = min(IntervalDuration, snapshotBlockTime − JoinedTime_m)   [seconds]
totalODaoTime       = Σ_m participationTime_m
oDaoRpl_m           = participationTime_m · oDaoPool / totalODaoTime
```

(`snapshotBlockTime` = `elSnapshotHeader.Time`.) Sanity:
`|oDaoPool − Σ_m oDaoRpl_m| ≤ ε`, else abort.

#### 5.4.5 Protocol DAO RPL — residual (truncation sink)

The pDAO absorbs all integer-division dust so the three shares sum exactly to `P`:

```
if Wtot > 0:
    pdaoRpl = P − totalCollateral − totalCalculatedOdao
else:
    pdaoRpl = pdaoPool + nodePool − totalCalculatedOdao     # nodePool rolled in
```

Invariant: `totalCollateral + totalCalculatedOdao + pdaoRpl = P` exactly.

### 5.5 Smoothing Pool ETH rewards

Skipped entirely if `index = 0` (interval 0 has no discrete start) or if
`SmoothingPoolBalance = 0`. (The interval start blocks/times are still computed
even when skipped, so they appear in the output files.)

Let:
- `SP` = `NetworkDetails.SmoothingPoolBalance` (ETH held by the SP contract).
- `Vpend` = `NetworkDetails.PendingVoterShareEth` (voter ETH that already left
  megapools, outside the SP, during the interval — folded back in for
  distribution). This value is sourced directly from the
  `RocketRewardsPool.getPendingVoterShare()` contract call, evaluated at the
  rewards snapshot execution-layer block; the generator does not derive it.

Megapool revenue split (time-weighted averages over the interval, from
`RocketNetworkRevenues`, all `1e18`-scaled commission fractions):
`f_node` = `MegapoolRevenueSplitTimeWeightedAverages.NodeShare`, `f_voter` =
`…VoterShare`, `f_pdao` = `…PdaoShare`.

These three TWA fractions are sourced directly from the zero-argument
`RocketNetworkRevenues.getCurrentNodeShare()`, `getCurrentVoterShare()`, and
`getCurrentProtocolDAOShare()` contract calls, evaluated at the rewards snapshot
execution-layer block. The smartnode passes no `_sinceTime`/`sinceBlock`
argument; the contract computes each time-weighted average internally against its
own on-chain checkpoint as of the call block. (This is distinct from
`RocketNetworkRevenues.calculateSplit(sinceBlock)`, which is used only for live
megapool ETH distribution outside the rewards tree and is **not** part of tree
generation.)

#### 5.5.1 Node eligibility, duty assignment, and block-time gates

Eligibility is determined per node in `getSmoothingPoolNodeDetails`
(lines 1547–1700), and per validator-attestation in `getDutiesForEpoch` /
`checkAttestations`.

**Node-level eligibility (`IsEligible`):**
- Eligible iff it has at least one `Staking` minipool **or** a deployed megapool
  with at least one validator.
- **Cheater exclusion:** if *any* of the node's minipools has `PenaltyCount ≥ 3`,
  the **entire node** is ineligible and all its minipools are dropped (lines
  1595–1602). All-or-nothing, not per-minipool.
- A minipool is included only if it `Exists` and is `Staking` at snapshot time.

**Opt-in window.** Each node carries an `OptInTime` / `OptOutTime` derived from
`SmoothingPoolRegistrationState` and `SmoothingPoolRegistrationChanged` (a single
timestamp; the unset side is set to far-past/far-future). The window is checked
**at block time** in three places: assigning duties (`getDutiesForEpoch`, lines
1377–1382), scoring an attestation (`checkAttestations`, line 1253), and
accumulating withdrawals (§5.7). An attestation only scores if the block fell
within `[OptInTime, OptOutTime]`.

**Validator activation/exit window.** `createMinipoolIndexMap` /
`createMegapoolIndexMap` mark a validator `WasActive = false` (excluded) if it:
- has no Beacon index yet, or is `PendingInitialized` / `PendingQueued`; or
- has `ActivationEpoch == FarEpoch` (never scheduled); or
- activates **after** `ConsensusEndBlock`; or
- exited **before** `ConsensusStartBlock` (`ExitEpoch ≠ FarEpoch` and
  `endSlot < ConsensusStartBlock`).

**Staking-state gate at duty time.** For a minipool duty to be assigned at a
slot, the minipool must be `Staking` and its status-change time at or before the
block (`getDutiesForEpoch`, lines 1385–1390). For a megapool validator, the
validator must be `Staked` at duty time (lines 1409–1411).

**Megapool normalized bond.** Megapool scoring uses a **per-validator normalized
bond**:

```
b = GetMegapoolBondNormalized() = NodeBond / ActiveValidatorCount     (0 if ActiveValidatorCount = 0)
```

(`megapool.go:47`.) This spreads the megapool's single aggregate node bond evenly
across its active validators.

#### 5.5.2 Per-attestation pseudo-scores

For **every successful attestation** during the interval (resolved in
`checkAttestations`) a score is accrued. Scores are dimensionless `1e18`-scaled
"fraction of a full validator". A counter `N` = `successfulAttestations` tracks
the number of scored attestations.

**Legacy minipool** with bond `b` and effective fee `φ` (§5.5.3), evaluated at the
attestation's block time:

```
minipoolScore          = ((1E − φ) · b / 32E) + φ
totalAttestationScore += minipoolScore
N                     += 1
```

**Megapool validator** with normalized bond `b` (§5.5.1):

```
megapoolScore = (b·1E + 32E·f_node − f_node·b) / 32E
              ≡ ( b + f_node·(32 − b) ) / 32        (conceptually)
totalAttestationScore += megapoolScore

voterScore    = (32E·f_voter − f_voter·b) / 32E     ≡ f_voter·(32 − b)/32
totalVoterScore += voterScore

pdaoScore     = (32E·f_pdao − f_pdao·b) / 32E       ≡ f_pdao·(32 − b)/32
totalPdaoScore += pdaoScore
N             += 1
```

The numerators are multiplied through by `1E` before the final `/32E` to remove
integer-division inaccuracy (code comment, lines 1296–1307).

Economic reading: of a 32-ETH validator, the **bonded** part `b` plus a
commission `f_node` on the **borrowed** part `(32 − b)` accrues to the node
operator; the voter and pDAO commissions are each taken on the borrowed part
only; the remainder is rETH yield. Legacy minipools accrue **no** voter/pDAO
score.

**Time-resolution asymmetry between minipools and megapools.** Scores accrue
**per attestation**, so a validator that activates (or opts in) part-way through
the interval is naturally pro-rated — it simply has fewer scored attestations.
But the *weight* of each attestation differs in how its inputs are resolved:

- **Minipools** evaluate bond and effective fee **as of each attestation's block
  time** (`GetMinipoolBondAndNodeFee(blockTime)`, `minipool.go:257`), so the
  per-attestation score is time-accurate.
- **Megapools** evaluate the normalized bond and the `f_node/f_voter/f_pdao`
  fees from the **end snapshot** — `GetMegapoolBondNormalized()` takes no block
  time (`megapool.go:47`) and the fees are the interval-end TWA — and that single
  value is applied to **every** attestation of every megapool validator across
  the interval.

Consequence: if a megapool **adds or exits validators mid-interval**, the
normalized bond `NodeBond / ActiveValidatorCount` is computed only from
end-of-interval counts and then applied retroactively to all of that megapool's
attestations, including those made before the composition changed. Megapool
within-interval composition/activation timing therefore affects only the
**count** of scored attestations, not their per-attestation weight. This is a
deliberate single-end-snapshot approximation (see Appendix B); minipools do not
have it because their bond/fee are per-minipool and time-resolved.

The same formulas are used in the no-Beacon approximation path
(`approximateStakerShareOfSmoothingPool`, `calculateEthRewards(false)`), which
gives every active validator **one synthetic perfect attestation** — used only to
estimate the rETH ratio, not to mint rewards.

##### 5.5.2.1 Attestation scoring is participation-only (yes/no inclusion)

A "successful attestation" means **only** that the validator's duty was *included
on-chain at all* during the interval. The scorer does **not** evaluate
attestation quality — no head-vote correctness, no target/source checkpoint
correctness, and no inclusion-delay / timeliness penalty.

Evidence in code:
- The attestation record (`beacon/client.go`, `AttestationInfo`) carries only
  `{AggregationBits, SlotIndex, Committees}`. It has **no** `beacon_block_root`
  (head), no target/source checkpoints, and no inclusion-slot field.
- The sole success test is `ValidatorAttested(...) = AggregationBits.BitAt(offset)`
  (`checkAttestations`, line 1237) — "was this validator's bit set in an
  attestation that landed in some block?" Pass → full fixed score; never seen →
  scored 0 (missed).

Consequences:
- Every successful attestation contributes the **same** fixed score (§5.5.2),
  determined by the validator's *bond and commission only*. The SP split is a
  stake/commission-weighted **participation rate**, not a Beacon-style
  performance score.
- **Inclusion window, not timeliness:** blocks are scanned for the whole interval
  **plus one extra epoch** (§5.2.3) purely to catch late-included attestations;
  *how* late does not affect the score.
- The only additional gate is Smoothing-Pool **opt-in at the block's time**
  (§5.5.1) — a membership check.
- The only way to lose SP score is for an attestation to **fail to be included at
  all** within the interval+1-epoch window (offline, or a genuinely missed slot).

#### 5.5.3 Effective minipool commission `φ` (consensus bonus floor)

`φ = GetMinipoolFeeWithBonus(b, fee, percentOfBorrowedEth)` (ruleset ≥ 10;
`fees/fees.go`):

```
if b ≥ 16E:                       φ = fee                # no bonus for ≥16-ETH bonds
else:
    floor = 0.10E + 0.04E · min(10E, percentOfBorrowedEth) / 10E
    φ = max(fee, floor)
```

where `percentOfBorrowedEth` is the node-level ratio from §5.4.2 (computed from
`MinipoolEligibleBorrowedEth` and `LegacyStakedRpl`).

#### 5.5.4 Node-operator attestation share

```
totalNodeOpShare = SP · totalAttestationScore / N / 1E
```

Distributed pro-rata by attestation score:

```
Per minipool:           minipoolShare  = totalNodeOpShare · attScore_mp / totalAttestationScore
Per megapool validator: validatorShare = totalNodeOpShare · attScore_v  / totalAttestationScore
node.SmoothingPoolEth  = Σ its minipool + megapool validator shares
```

Minipools/validators with zero recorded attestations or that were inactive
(`!WasActive`) are skipped (share = 0). Define
`trueNodeOperatorAmount = totalEthForMinipools + totalEthForMegapools`; require
`|trueNodeOperatorAmount − totalNodeOpShare| ≤ ε`, else abort. (Bonuses are added
to `trueNodeOperatorAmount` *after* this check — §5.7.)

#### 5.5.5 Voter share (megapool only) — two stages

**Stage A — size of the voter pot** (`calculateNodeRewards`, lines 864–875):

```
if totalVoterScore > 0:
    voterEthFromSP = SP · totalVoterScore / N / 1E
    totalVoterEth  = voterEthFromSP + Vpend
else:
    voterEthFromSP = 0 ; totalVoterEth = 0
```

`voterEthFromSP` is recorded as `SmoothingPoolVoterShareEth`.

**Stage B — distribution by vote-eligible RPL** (not by attestations):

Per node with a megapool, vote-eligible RPL is staked RPL **capped at 150 % of
the RPL-value of bonded ETH** (`getSmoothingPoolNodeDetails`, lines 1656–1673):

```
bondedEthRplValue = MegapoolEthBonded · 1.5E / RplPrice
VoteEligibleRpl_i = min(MegapoolStakedRPL_i, bondedEthRplValue)     (0 if MegapoolStakedRPL = 0)
```

Then:

```
totalVoteRpl = Σ_i VoteEligibleRpl_i          (megapool nodes)
For each megapool node with VoteEligibleRpl_i > 0:
    voterShareEth_i = VoteEligibleRpl_i · totalVoterEth / totalVoteRpl
trueVoterEth = Σ_i voterShareEth_i
```

Each `voterShareEth_i` is added to the node's payout and recorded in the
performance file under `MegapoolPerformance.VoterShare`. **On-chain it is paid
through the same smoothing-pool ETH channel** (added into
`networkRewards.SmoothingPoolEth`), not as a separate claim.

#### 5.5.6 pDAO ETH share

```
if totalPdaoScore > 0:
    pdaoEth = SP · totalPdaoScore / N / 1E
else:
    pdaoEth = 0
```

#### 5.5.7 Consensus-income bonuses (ruleset ≥ 10, eligible intervals only)

Bonuses are computed only when `RulesetVersion ≥ 10` **and** `isEligibleInterval`
(an RPIP-62 bonus interval, passed into the generator).

`isEligibleInterval` is **not** an on-chain read or an explicit list — it is a
per-network interval window computed in `generator.go` as:

```
isEligibleInterval = (intervalIndex - 4) < <Network>V11Interval
                   ⟺ intervalIndex < V11Interval + 4
```

where `<Network>V11Interval` is the interval at which the v11/Saturn ruleset
activates on that network (`MainnetV11Interval = 46`, `TestnetV11Interval = 140`).
This means consensus bonuses apply only to the **4 intervals**
`[V11Interval, V11Interval + 3]` immediately following v11 activation:

| Network | V11 activation | Bonus-eligible intervals | First non-eligible |
| --- | --- | --- | --- |
| Mainnet | 46 | 46, 47, 48, 49 | 50 |
| Testnet (Hoodi) | 140 | 140, 141, 142, 143 | 144 |
| Devnet | n/a | always eligible (`true`) | — |

Outside this window `isEligibleInterval` is false and **no** consensus bonuses are
paid (the node-operator total equals the attestation-only total exactly). For
example, Hoodi testnet interval 205 is well past 143, so canonical pays zero
bonuses there.

**Withdrawal accumulation (the bonus input).** During the in-interval scan
(`processEpoch` with `duringInterval = true`, ruleset ≥ 10), every EL withdrawal
to an RP minipool validator is summed into `minipoolWithdrawals[minipool]`, but
only if, **at that slot's time**: the node was opted into the SP
(`WasOptedInAt(slotTime)`), and the minipool was bonus-eligible
(`IsEligibleForBonuses(slotTime)`, §6). If the withdrawal occurs in or after the
validator's withdrawable epoch (`slot ≥ FirstSlotOfEpoch(WithdrawableEpoch)`),
`32E` is subtracted from that withdrawal (floored at 0) so the principal is not
counted as income (lines 1165–1175).

**Per-minipool bonus** (`calculateNodeBonuses`, lines 778–838) for each eligible
node and bonus-eligible minipool:

```
b   = NodeDepositBalance (bond)
φ   = GetMinipoolFeeWithBonus(b, NodeFee, percentOfBorrowedEth)   // evaluated at eligibleEnd
if φ ≤ NodeFee: skip (no bonus)
require φ ≤ 0.14E, else abort
bonusFee        = φ − NodeFee
consensusIncome = minipoolWithdrawals[minipool]    (0 if none)
bonusShare      = bonusFee · (32E − b) / 32E
minipoolBonus   = max(0, consensusIncome · bonusShare / 1E)
node.BonusEth  += minipoolBonus
totalConsensusBonus += minipoolBonus
```

**Affordability / scaling** (`calculateNodeRewards`, lines 968–1003). Bonuses are
paid from the pool-staker residual. Define:

```
remaining = SP + Vpend − totalEthForMinipools − totalEthForMegapools − pdaoEth − trueVoterEth
```

If `totalConsensusBonus > remaining`, scale every node's (and every minipool's)
bonus down by `remaining / totalConsensusBonus` and set
`bonusScalar = remaining·1E / totalConsensusBonus`; otherwise pay in full
(`bonusScalar = 1E`). Bonuses are then added into each node's `SmoothingPoolEth`;
`totalEthForBonuses = Σ node.BonusEth`, folded into `trueNodeOperatorAmount`.

#### 5.5.8 Pool-staker (rETH) residual

The rETH share is the exact remainder, absorbing all truncation:

```
trueNodeOperatorAmount = totalEthForMinipools + totalEthForMegapools + totalEthForBonuses
truePoolStakerAmount   = (SP + Vpend) − trueNodeOperatorAmount − pdaoEth − trueVoterEth
```

**Degenerate case** (`totalAttestationScore = 0` or `N = 0`): everything except
voter/pDAO goes to pool stakers — `poolStakerEth = SP − voterEthFromSP − pdaoEth`,
`nodeOpEth = 0`, `voterEth = trueVoterEth` (bonuses are not computed in this
path).

#### 5.5.9 Smoothing-pool conservation invariant

```
truePoolStakerAmount + trueNodeOperatorAmount + trueVoterEth + pdaoEth = SP + Vpend
```

(The `+ Vpend` reflects that pending megapool voter ETH is distributed alongside
the SP balance.)

Recorded totals (`TotalRewards`):
- `PoolStakerSmoothingPoolEth = truePoolStakerAmount`
- `NodeOperatorSmoothingPoolEth = trueNodeOperatorAmount`
- `TotalSmoothingPoolEth = SP`
- `SmoothingPoolVoterShareEth = voterEthFromSP`
- `TotalVoterShareEth = trueVoterEth`
- `TotalPdaoShareEth = pdaoEth`
- `BonusScalar = bonusScalar` (performance file)

### 5.6 Constructing the tree and output files

#### 5.6.1 Per-node reward leaf

For each node, a `NodeReward_v2` accumulates across all reward types:
- `CollateralRpl` — §5.4.1
- `OracleDaoRpl` — §5.4.4
- `SmoothingPoolEth` — §5.5.4 attestation share **+** §5.7 bonuses
- `VoterShareEth` — §5.5.5 (also added into the network-level `SmoothingPoolEth`)

Each node leaf records its `Network` (the reward network it elected).

#### 5.6.2 Network remapping

A node's declared `RewardNetwork` is validated against on-chain
`GetNetworkEnabled` (cached). If invalid, the node is remapped to network `0` and
recorded in `invalidNetworkNodes`. Network-level running totals (`NetworkRewards`)
mirror the per-node sums.

#### 5.6.3 Merkle tree and file versions

After the per-node and per-network maps are populated they are appended to the
SSZ rewards file (sorted for determinism, §Important Clarification) and
`GenerateMerkleTree()` builds the tree (`rewards-file-v4.go`). Output:
- **Rewards file:** `SSZFile_v2`, `RewardsFileVersion = 4`, `RulesetVersion = 11`
  — consensus-critical; the Merkle root is what the oDAO submits.
- **Performance file:** `PerformanceFile_v1` — per-minipool
  `MinipoolPerformance_v2` (successful/missed attestations, attestation score,
  ETH earned, bonus earned, consensus income, effective commission, missing
  slots) and per-megapool `MegapoolPerformance_v1` (per-validator stats + node
  `VoterShare`).

Minipools/validators with `successful + missed == 0` are omitted from the
performance file.

### 5.7 Eligibility predicates (summary)

| Quantity | Node/validator must… |
|---|---|
| Collateral RPL weight | have `eligibleBorrowedEth > 0`; weight scaled by registration time |
| Minipool eligible borrowed ETH | exist, be `Staking`, exist on Beacon, not exited by interval-end epoch |
| Megapool eligible borrowed ETH | megapool deployed; subtract still-`InPrestake` validator user ETH |
| Node SP eligibility | have a `Staking` minipool or a deployed megapool with a validator; **no** minipool with `PenaltyCount ≥ 3` |
| Validator scored | `WasActive` (has index, activated ≤ end, not exited < start), `Staking`/`Staked` at duty time, opted-in at block time |
| Voter share | node has a megapool **and** `VoteEligibleRpl_i > 0` |
| oDAO RPL | be an oDAO member; pro-rated by time since `JoinedTime` |
| Node bonus eligibility | `SmoothingPoolRegistrationChanged ≠ 0`; was in SP for part of interval |
| Minipool bonus eligibility | `Staking`, `NodeDepositBalance < 16E`, bond reduced before/during interval; ruleset ≥ 10; eligible interval; `φ > NodeFee`; `φ ≤ 14%` |

### 5.8 Invariants checklist

1. `totalCollateralRpl + totalOracleDaoRpl + protocolDaoRpl = PendingRPLRewards` (exact).
2. `|nodePool − Σ nodeRpl_i| ≤ ε` and `|oDaoPool − Σ oDaoRpl_m| ≤ ε`.
3. `|trueNodeOperatorAmount − totalNodeOpShare| ≤ ε` (checked before bonuses).
4. `poolStaker + nodeOp + voter + pdao = SP + Vpend` (exact, residual-balanced).
5. All scaled scores divide by `N` (= total scored attestations) and `1E` in the
   stated order; pDAO/residual absorb truncation dust.
6. Output ordering is fully sorted before hashing so all oDAO members produce
   identical Merkle roots.

---

## Rationale

- **Why a logarithmic weight curve above 15 % (§5.4.2)?** RPIP-30's curve gives
  diminishing returns once staked-RPL value exceeds 15 % of borrowed ETH, so a
  node that doubles its RPL does not double its reward. This discourages whale
  concentration while still rewarding additional collateral. Below 15 %, weight
  is linear so that under-collateralised nodes have a clean incentive to top up.

- **Why route dust to the pDAO (RPL) and rETH holders (ETH)?** Integer division
  truncates. Computing the residual buckets as *exact remainders* rather than
  from their own percentage means the per-claimer sums always reconcile to the
  pending amount / SP balance to the wei, which is mandatory for oDAO consensus
  (no member can disagree on a dust split).

- **Why is the voter pot sized by attestations but distributed by RPL (§5.5.5)?**
  The *amount* of ETH owed to "voters" is a commission on borrowed capital, which
  only accrues while validators are actually attesting — hence it scales with
  attestation count. *Who* the voters are, however, is defined by RPL stake (the
  governance-weight proxy), capped at 150 % of bonded ETH value to prevent buying
  unbounded voter rewards with RPL alone.

- **Why participation-only attestation scoring (§5.5.2.1)?** Re-deriving
  Beacon-style head/target/source correctness and inclusion timeliness for every
  validator across an entire interval would be expensive and a large divergence
  surface for independent oDAO regeneration. A binary "was it included at all"
  test over a fixed interval+1-epoch window is cheap, deterministic, and trivial
  for any challenger to reproduce from public beacon data.

- **Why a single end-of-interval snapshot (§Important Clarification)?** Using one
  finalized snapshot for slowly-varying inputs (fees, bonds, RPL price, oDAO
  membership, revenue-split TWAs) keeps the canonical tree a deterministic
  function of one block's state plus the public attestation stream, minimising
  the inputs every oracle must agree on. Block-time-local evaluation is reserved
  for the few gates where mid-interval changes materially affect correctness
  (SP opt-in, staking state, bonus withdrawal accounting).

- **Why all-or-nothing cheater exclusion (§5.5.1)?** A `PenaltyCount ≥ 3` on any
  minipool disqualifies the whole node from SP rewards, making the penalty for
  cheating the smoothing pool severe and unambiguous rather than per-minipool.

---

## Reference Implementation

Primary sources in `smartnode` tag v1.20.5:

- `shared/services/rewards/generator-impl-v11.go` — the v11 generator.
- `shared/services/rewards/generator-impl-v9-v10.go` — the predecessor (v9/v10).
- `shared/services/state/network-state.go` — node weight, eligible borrowed ETH.
- `shared/services/state/math.go` — fixed-point `ln`.
- `shared/services/rewards/fees/fees.go` — minipool commission bonus.
- `bindings/utils/state/node.go`, `minipool.go`, `megapool.go` — eligibility & bond.
- `shared/services/beacon/client.go` — `AttestationInfo`, `ValidatorAttested`.
- `shared/services/rewards/ssz_types/rewards-file-v4.go` — output file & Merkle tree.
- `rocketpool/watchtower/submit-rewards-tree-stateless.go` — the live watchtower
  path (`submitRewardsTree_Stateless`).

A conforming tool must reproduce the rewards file's Merkle root bit-identically;
the performance file is informational and not consensus-critical.

---

## Appendix A: Worked numerical examples

Values shown in human ETH/RPL units (drop the implicit `1e18` scale). These
illustrate the formulas; real intervals have thousands of attestations, but the
per-attestation scores and `N` scale together so the pot sizes are unaffected.

### Scenario 1 — Smoothing Pool ETH, two megapool nodes

**Setup**
- `SP = 10 ETH`, `Vpend = 0`.
- Revenue-split TWAs: `f_node = 0.10`, `f_voter = 0.05`, `f_pdao = 0.05`.
- Two megapool nodes **A**, **B**, each one validator, identical normalized bond
  `b = 4 ETH`, both attesting perfectly for the same count `n` (so `N = 2n`).
- Vote-eligible RPL: `A = 100`, `B = 300` → `totalVoteRpl = 400`.

**Per-attestation scores** (§5.5.2)
```
megapoolScore = (b + f_node·(32−b))/32 = (4 + 0.10·28)/32 = 6.8/32 = 0.21250
voterScore    = f_voter·(32−b)/32      = 0.05·28/32        = 1.4/32 = 0.04375
pdaoScore     = f_pdao·(32−b)/32       = 0.05·28/32        = 0.04375
```
Totals: `totalAttestationScore = 2n·0.21250 = 0.425n`,
`totalVoterScore = totalPdaoScore = 2n·0.04375 = 0.0875n`, `N = 2n`.

**Pot sizes** (§5.5.4–5.5.6) — note `n` cancels:
```
totalNodeOpShare = 10 · 0.425n / 2n = 2.125 ETH
voterEthFromSP   = 10 · 0.0875n / 2n = 0.4375 ETH ;  totalVoterEth = 0.4375
pdaoEth          = 10 · 0.0875n / 2n = 0.4375 ETH
```

**Node-operator attestation share** (split by equal att-score):
```
A: 2.125 · 0.2125n/0.425n = 1.0625 ETH      B: 1.0625 ETH
trueNodeOperatorAmount = 2.125 ETH  ✓
```

**Voter share** (split by RPL, §5.5.5 Stage B):
```
A: 0.4375 · 100/400 = 0.109375 ETH          B: 0.4375 · 300/400 = 0.328125 ETH
trueVoterEth = 0.4375  ✓
```

**Pool-staker residual** (§5.5.8):
```
truePoolStaker = (10 + 0) − 2.125 − 0.4375 − 0.4375 = 7.0000 ETH
```

**Per-node payout (`SmoothingPoolEth` + `VoterShareEth`)** and conservation:
```
A    = 1.0625 + 0.109375 = 1.171875 ETH
B    = 1.0625 + 0.328125 = 1.390625 ETH
pool stakers     = 7.000000 ETH
pDAO             = 0.437500 ETH
-------------------------------------------------
TOTAL            = 10.000000 ETH = SP + Vpend  ✓
```

Key observation: A and B earn **identical** node-operator attestation share (same
validators/performance) but **different** voter share — B gets 3× A's voter slice
purely because it staked 3× the vote-eligible RPL.

### Scenario 2 — Collateral RPL, the RPIP-30 weight curve

**Setup**: `P = 1000 RPL`, `pNode = 0.70`, `pODao = 0.15`, `pPdao = 0.15`,
`RplPrice ρ = 0.01 ETH/RPL`. `nodePool = 700 RPL`. Two nodes, each borrowing
`B = 8 ETH`, registered for the full interval.

**Node A — at/under 15 %** (linear branch):
```
staked 100 RPL → stakedRplValueInEth = 100·0.01 = 1 ETH
percentOfBorrowedEth = 1·100/8 = 12.5 %   ( ≤ 15 % )
W_A = stakedRplValueInEth · 100 = 100
```

**Node B — over 15 %** (logarithmic branch):
```
staked 200 RPL → stakedRplValueInEth = 2 ETH
percentOfBorrowedEth = 2·100/8 = 25 %     ( > 15 % )
W_B = (13.6137 + 2·ln(25 − 13)) · B = (13.6137 + 2·ln(12)) · 8
    ≈ (13.6137 + 2·2.4849) · 8 = 18.5835 · 8 ≈ 148.67
```

**Distribution** (`Wtot = 248.67`):
```
A: 700 · 100/248.67    ≈ 281.5 RPL
B: 700 · 148.67/248.67 ≈ 418.5 RPL
```

B staked 2× the RPL of A but earns only ~1.49× the rewards — the log branch gives
**diminishing returns above 15 %**, the whole point of RPIP-30. oDAO (`150 RPL`,
by time) and pDAO (residual) are computed separately per §5.4.4–5.4.5.

### Scenario 3 — No eligible nodes (RPL)

`Wtot = 0` (no node has `eligibleBorrowedEth > 0`). Then `totalCollateral = 0`
and the whole `nodePool` rolls into the pDAO: `pdaoRpl = pdaoPool + nodePool −
totalCalculatedOdao`. The three shares still sum to `P` exactly (§5.4.5).

### Scenario 4 — Empty Smoothing Pool / interval 0

If `index = 0` or `SmoothingPoolBalance = 0`, the entire ETH calculation (§5.5)
is skipped: all SP-related totals are zero and only RPL rewards (§5.4) populate
the tree. The interval start/end blocks and times are still computed and written
to the output files.

### Scenario 5 — Degenerate SP (no scored attestations)

If `totalAttestationScore = 0` or `N = 0` (e.g. every opted-in validator was
offline the whole interval) but `SP > 0`: bonuses are not computed,
`nodeOpEth = 0`, voter ETH is still distributed (`voterEth = trueVoterEth`), and
pool stakers absorb the rest: `poolStakerEth = SP − voterEthFromSP − pdaoEth`
(§5.5.8). Conservation (§5.5.9) still holds.

---

## Appendix B: Incrementalisation — the rolling-record prototype and why today's path is "stateless"

### B.1 How the tree is generated today (stateless, full-scan)

The live watchtower path is `submit-rewards-tree-stateless.go` (type
`submitRewardsTree_Stateless`). It builds the tree by calling `NewTreeGenerator(...)`
→ `GenerateTree()`, which runs the **entire interval scan from scratch** at
interval end (`processAttestationsBalancesAndWithdrawalsForInterval`, ~6,300
epochs / ~200k slots for a 28-day interval). It carries **no** state between
intervals — hence "stateless".

### B.2 Why the heavy work is inherently incremental-friendly

The scan is already a pure epoch-by-epoch **accumulation**: `processEpoch` is
called independently per epoch and only ever *adds* to running totals
(`totalAttestationScore`, `totalVoterScore`, `totalPdaoScore`,
`successfulAttestations`, per-validator `AttestationScore`, `minipoolWithdrawals`).
Nothing in a per-epoch step needs to know where the interval ends. The cheap
**finalization** (§5.5 score→ETH conversion, all of §5.4 RPL, Merkle build) is
O(nodes) and is the only part that genuinely needs the end-of-interval snapshot.

### B.3 The shelved prototype

`rocketpool/watchtower/alt/rolling-manager-with-balances.go` contains a complete
but **fully commented-out** `RollingRecordManager_MergedDuties` (1,037 lines). Its
companion accumulator type `rewards.RollingRecord` has been **removed** from the
codebase entirely — only the manager survives, disabled.

**Accumulator interface (visible via call sites; body deleted):**
`NewRollingRecord(...)`, `UpdateToSlot(targetSlot, finalizedState)` (advances
duties forward — the core), fields `StartSlot` / `LastDutiesSlot` /
`RewardsInterval`, `Serialize()` / `DeserializeRollingRecord()`.

**Persistence model:** checkpoints as `{slot}-{epoch}.json.zst` under
`GetRecordsPath()`; a `checksums.sha384` table indexes every checkpoint and loads
are SHA-384-verified; `RecordCheckpointInterval` (epochs) = save cadence,
`CheckpointRetentionLimit` caps retained checkpoints.

**Update loop (`ProcessNewHeadState`):** starts a fresh record at each interval
rollover; **finality-safe** (advances only to the latest *finalized* block);
single-flight background goroutine walking forward in `RecordCheckpointInterval`
chunks, saving after each.

**Finalization handoff (`runRewardsIntervalReport`):** resolve the true snapshot
slot; if the record hasn't passed the target, `UpdateToSlot(rewardsSlot)`
processes only the small tail then submits (the latency win); if it overshot,
fall back to `LoadBestRecordFromDisk`; hand off to the prototype's stateful
`submitRewardsTree.run(...)`.

### B.4 What the prototype solved vs. what it didn't

| Concern | Status in prototype |
|---|---|
| Scan as running accumulation | Solved — `UpdateToSlot` per chunk |
| Reorg / non-finality | Solved — finalized-only advance |
| Persistence across restarts | Solved — zstd checkpoints + checksum index |
| Crash recovery | Solved — load best earlier checkpoint, roll forward |
| Integrity | Solved — SHA-384 per checkpoint |
| End-of-interval latency | Solved — only the tail is processed at submission |
| **Snapshot-end scoring inputs** (TWA, normalized bond, node fees applied uniformly) | **Not addressed** — still depends on a single end snapshot |
| **Verifiability / challenge model** | **Not addressed** — a rolling record is trusted local state; a stateless regenerate-from-scratch tree is what any oracle/challenger can independently reproduce |

### B.5 Why rolling records were disabled for v10

Rolling records were **always experimental and off by default**
(`UseRollingRecords` defaulted to `false`). The reason they could never be more
than experimental is a **consensus constraint**: the rolling generator and the
stateless generator had to produce **bit-identical** trees; any divergence breaks
consensus. Evidence: CHANGELOG v1.13.2 (2024-05-15) *"Fixed the attestation
distance divergence between regular and rolling records implementations"*; commit
`fefdca5eb` reverting network balances out of records "to maintain consensus with
non-rolling records"; v10's consensus-income bonus widened the bit-identical
surface (per-minipool balance/withdrawal accounting); commits `c5867339e` ("remove
RR, add fgprof, support v10") and `5f017d71e` ("Remove rolling records", ~3,971
lines deleted) in lockstep with adding v10.

### B.6 Conclusion

Incremental computation is **feasible and was prototyped**. The current code
instead chose the **stateless full-scan** generator. The deciding factor is not
performance but **trust**: the oDAO consensus/challenge process is far simpler
when the canonical tree is a deterministic function of public beacon data that
anyone can recompute from scratch. Making incrementalisation canonical would also
require the snapshot-end scoring inputs (B.4) to be made block-time-local — a
consensus-rule change, not just an implementation change.

---

## Copyright

Copyright and related rights waived via [CC0](https://creativecommons.org/publicdomain/zero/1.0/).
