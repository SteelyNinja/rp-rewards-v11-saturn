# rp-rewards-v11-saturn

A **clean-room** generator for Rocket Pool **ruleset v11 ("Saturn")** reward trees.
It computes each interval's reward tree — per-node RPL and Smoothing-Pool ETH, the
network totals, and the Merkle root — entirely from the reverse-engineered
specification in [`RPIP-XX-Rewards-v11-Saturn.md`](./RPIP-XX-Rewards-v11-Saturn.md),
reading only public on-chain state and the public beacon chain.

**Success criterion:** reproduce the officially published reward trees
**bit-identically** — the same Merkle root, the same per-node amounts, and the same
`totalRewards` — for every interval it builds.

---

## Clean-room methodology

This project is a deliberate *clean-room* reimplementation:

- **Spec is the only blueprint.** All reward logic is implemented from
  `RPIP-XX-Rewards-v11-Saturn.md` (a code-exact spec reconstructed from `smartnode`
  v1.20.5). **No `smartnode` source code is consulted while writing this generator.**
  The spec is the contract; this code is an independent second implementation of it.
- **On-chain interface, not vendored bindings.** Contract addresses are resolved
  from `RocketStorage`, and ABIs are taken from the public verified-source mirror
  (Sourcify). The tool hand-writes only the exact function signatures it calls — no
  generated or copied bindings.
- **Published trees are the test oracle, not an input.** The canonical reward trees
  (from the public `rocket-pool/rewards-trees` repo) are downloaded and used *only*
  to verify the output. The two things the spec leaves implicit — the exact Merkle
  **leaf encoding** and tree-construction rule — were reverse-engineered from those
  published trees by recomputing published proofs against their known roots, then
  locked behind unit checks.
- **Determinism.** Every input that affects the root is a deterministic function of
  one finalized snapshot block plus the public attestation/withdrawal stream, so any
  party can regenerate the tree and get the same root.

Where this generator and the published tree disagree, that is a bug in this
generator: the on-chain result is authoritative.

---

## What it produces

For an interval `N`, the generator writes `data/generated/rp-rewards-mainnet-N.json`
containing per-node `collateralRpl` / `oracleDaoRpl` / `smoothingPoolEth` /
`voterShareEth` + Merkle proofs, the per-network sub-totals, the `totalRewards`
block, and the `merkleRoot`. By default it then diffs the result against the
published canonical tree and prints `*** VERIFY PASS ***` on an exact match.

> **Status / scope.** The RPL inflation split (§5.4) and the full Smoothing-Pool ETH
> split (§5.5 attestation share, voter share, pDAO share, consensus-income bonuses,
> §5.7) are implemented and reproduce mainnet intervals **46–49 bit-for-bit**
> (Merkle root + every per-node amount + all totals). Megapool voter/pDAO
> distribution is implemented to spec but not yet exercised by a published interval
> (intervals 46–49 have `totalVoterShareEth = 0`). The output is the JSON reward
> tree; the consensus-critical SSZ rewards-file container and the (non-consensus)
> performance file are **not yet emitted**.

---

## Requirements

- **Python ≥ 3.12**
- An **archive execution-layer** node (JSON-RPC) and an **archive consensus-layer**
  (beacon) node with the REST API, both covering the interval you want to build.
  Historical state and the full attestation history are required, so the nodes must
  be archival. *(Bring your own node — none is bundled.)*

---

## Setup

```bash
python3 -m venv .venv
.venv/bin/pip install -e .

cp config.example.toml config.toml      # then edit the node URLs
```

`config.toml` is gitignored. Point `el_url` / `beacon_url` at your nodes:

```toml
[nodes]
el_url     = "http://localhost:8545"
beacon_url = "http://localhost:5052"
```

The `[network]` / `[paths]` / `[canonical]` sections are pre-filled for mainnet
(RocketStorage address, Multicall3, beacon genesis time, the v11 activation interval,
and the published-tree base URL). You normally only edit the node URLs.

### Hoodi testnet

A template is provided in `config.hoodi.example.toml`:

```bash
cp config.hoodi.example.toml config.hoodi.toml   # then fill in node URLs + RocketStorage
RP_NETWORK=hoodi .venv/bin/python scripts/build_interval.py <interval>
```

Setting `RP_NETWORK=<net>` selects `config.<net>.toml`.

---

## Running

```bash
.venv/bin/python scripts/build_interval.py 46
```

`build_interval.py` runs the whole pipeline for interval `N` and verifies it:

1. **Derive interval boundaries** from chain (§5.2) — the consensus/execution
   start & end blocks and times, from the `RewardSnapshot` events — and check them
   against the published metadata.
2. **Scan stages** (each cached to `data/cache/`, auto-run only if its cache is
   missing):
   - `scan_committees.py`  — beacon committees + each RP validator's attestation duty
   - `scan_attestations.py` — which duties were included on-chain (participation)
   - `scan_withdrawals.py`  — EL withdrawals to RP validators (bonus input)
3. **Assemble** RPL inflation (§5.4) + Smoothing-Pool ETH (§5.5/§5.7), build the
   Merkle tree (§5.6), write the JSON, and diff against the canonical tree.

The published canonical tree for `N` is downloaded automatically (used only as the
verification oracle).

**Runtime.** The first build of an interval is dominated by the committee scan
(~6,300 epochs / ~200k slots for a 28-day interval — roughly **1.5–2 hours** cold,
bounded by your beacon node). All stages are cached, so re-runs and the assembly/
verify step take minutes. Useful flags: `--no-verify` (skip the canonical diff),
`--out PATH` (write elsewhere).

---

## The pipeline, script by script

The whole job is: recompute "who gets paid what this interval" straight from chain
data, then check it matches the officially published tree. **One script drives
everything, three go fetch raw chain data, two do the reward maths, and the tree is
built from the result.**

**`scripts/build_interval.py` — the conductor.** The one command you run. It derives
the interval boundaries from chain, makes sure the three scans have run (auto-running
any whose cache is missing), calls the two maths engines, reads each node's reward
network, builds the Merkle tree, writes the output JSON, and verifies the root + every
per-node amount + every proof against the published tree. Everything is cached on
disk, so re-runs are fast and resumable.

### Gathering the raw chain data

These three scans exist because the maths needs to know which validators actually did
their job — and the only place that truth lives is the beacon and execution chains
(millions of records), so each scan is parallelised and cached.

- **`scripts/scan_committees.py`** *(the slow one, ~1.5–2 hr cold).* For every epoch in
  the interval it asks the beacon node *who was assigned to which attestation
  committee, and how big was each committee*. For each Rocket Pool validator it records
  exactly which slot / committee / position it was supposed to attest in. This is the
  roster of duties.
- **`scripts/scan_attestations.py`** *(~7 min).* Walks every block and reads the
  attestation bitfields to see which of those assigned duties were *actually included
  on-chain*. Output per epoch: the set of RP validators who successfully attested —
  i.e. who showed up and did the work.
- **`scripts/scan_withdrawals.py`** *(~3 min).* Walks every execution block and records
  beacon withdrawals going to RP validators (index, slot, amount). This feeds the §5.7
  consensus-income bonus, which ties extra reward to income actually earned.

### Turning the data into rewards

- **`scripts/check_rpl_full.py` (`compute_rpl`)** computes the **RPL token pot** (§5.4).
  RPL inflation is split three ways: *collateral RPL* to node operators (weighted by
  each node's staked RPL, borrowed ETH, RPL price and registration age), *oracle-DAO
  RPL* split among oDAO members by time served, and *pDAO RPL* — whatever is left. It
  checks each split lands within a tiny tolerance of its pot and that the three parts
  sum exactly to the total.
- **`scripts/compute_sp.py` (`compute_sp`)** computes the **Smoothing-Pool ETH** split
  (§5.5/§5.7) — the harder one. Each validator earns an attestation *score* per
  included attestation (depending on bond, fee and bonuses), summed across the
  interval; the pool balance is shared out by score. It also handles the Saturn paths:
  the *voter share* (paid to megapool nodes by vote-eligible RPL), the *pDAO share*,
  and *consensus-income bonuses* (using the withdrawals scan), with affordability
  scaling so bonuses can't exceed the pool-staker residual. Exclusions are applied —
  "cheater" nodes (any minipool with ≥3 penalties) are dropped, and per-node
  opt-in/opt-out windows gate which attestations count — and conservation is enforced
  exactly (node-op + pool-staker + voter + pDAO == pool balance).

### Building the tree

`build_interval.py` turns those two results into one leaf per node
(`rp_rewards/rewards/tree.py` does the leaf encoding and tree/proof construction),
builds the Merkle root, and — the whole point — checks it reproduces the officially
published root exactly, without ever consulting Rocket Pool's own code.

In one line:

```
boundaries → [scan_committees → scan_attestations → scan_withdrawals]
           → compute_rpl (RPL pot) + compute_sp (smoothing ETH)
           → build leaves → Merkle tree → verify vs published
```

The scans tell you *what happened on chain*; the two engines turn that into *who is
owed what*; the tree turns that into the *cryptographic commitment* the protocol
actually publishes.

---

## How it works (architecture)

```
rp_rewards/                 reusable library (pure, integer-only reward math)
  config.py                 TOML config + slot/time helpers
  clients/                  EL JSON-RPC, beacon REST, Multicall3, on-disk cache
  contracts/                RocketStorage resolver + minimal ABI encode/decode
  math/fixed.py             fixed-point ln / log2 for the RPIP-30 weight curve
  rewards/
    boundaries.py           §5.2 interval boundary derivation (RewardSnapshot)
    rpl.py                  §5.4 RPIP-30 node weight, collateral / oDAO / pDAO
    smoothing.py            §5.5 per-attestation scores + score→ETH pots
    scan.py                 §5.5.2 Electra (EIP-7549) attestation bit-decoding
    invariants.py           §5.1 rounding-slack bound ε
    tree.py                 Merkle leaf encoding + tree (reverse-engineered)

scripts/                    the runnable pipeline
  build_interval.py         entry point: boundaries → scans → assemble → verify
  check_rpl_full.py         §5.4 RPL pot assembly
  compute_sp.py             §5.5/§5.7 Smoothing-Pool ETH assembly
  scan_committees.py        phase 1: committees + RP duties
  scan_attestations.py      phase 2: attestation inclusion
  scan_withdrawals.py       phase 3: EL withdrawals (bonus input)
```

The spec section numbers in the source comments map directly to
`RPIP-XX-Rewards-v11-Saturn.md`, which is the authoritative reference for every
formula and eligibility rule.

---

## The specification

[`RPIP-XX-Rewards-v11-Saturn.md`](./RPIP-XX-Rewards-v11-Saturn.md) is the full,
code-exact specification this generator implements: scheduling (§5.2), RPL inflation
(§5.4), the Smoothing-Pool split and bonuses (§5.5/§5.7), tree construction (§5.6),
the eligibility predicates and invariants (§5.7/§5.8), and worked numerical examples
(Appendix A). It is informational/reverse-engineered and not (yet) a ratified RPIP.

---

## License

[MIT](./LICENSE). The specification document is dedicated to the public domain (CC0),
as noted in the spec itself.
