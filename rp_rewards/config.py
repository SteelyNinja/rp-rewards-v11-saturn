"""Configuration loading.

Reads config.toml from the project root if present, otherwise falls back to
config.example.toml so the tool works out of the box against the known nodes.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Config:
    el_url: str
    beacon_url: str
    rocket_storage: str
    multicall3: str
    network: str
    genesis_time: int  # beacon genesis unix time (mainnet 1606824023, hoodi 1742213400)
    v11_interval: int  # interval at which v11/Saturn activates (mainnet 46, testnet 140)
    cache_dir: Path
    canonical_dir: Path
    canonical_base_url: str

    def canonical_filename(self, interval: int) -> str:
        """Reward-tree filename for this network, e.g. rp-rewards-mainnet-46.json."""
        return f"rp-rewards-{self.network}-{interval}.json"

    def slot_time(self, slot: int) -> int:
        """Unix time at the start of a beacon slot (12s slots)."""
        return self.genesis_time + slot * 12

    def is_eligible_interval(self, interval: int) -> bool:
        """RPIP-62 consensus-bonus window (§5.5.7): the 4 intervals
        [v11_interval, v11_interval + 3] following Saturn activation."""
        return interval < self.v11_interval + 4


def load_config(path: str | Path | None = None) -> Config:
    """Load config. With no explicit path, RP_NETWORK=<net> selects
    config.<net>.toml; otherwise config.toml, falling back to config.example.toml."""
    if path is None:
        net = os.environ.get("RP_NETWORK")
        candidate = PROJECT_ROOT / (f"config.{net}.toml" if net else "config.toml")
        path = candidate if candidate.exists() else PROJECT_ROOT / "config.example.toml"
    path = Path(path)
    with path.open("rb") as fh:
        raw = tomllib.load(fh)

    def resolve(p: str) -> Path:
        pp = Path(p)
        return pp if pp.is_absolute() else PROJECT_ROOT / pp

    return Config(
        el_url=raw["nodes"]["el_url"],
        beacon_url=raw["nodes"]["beacon_url"],
        rocket_storage=raw["network"]["rocket_storage"],
        multicall3=raw["network"]["multicall3"],
        network=raw["network"]["name"],
        genesis_time=int(raw["network"]["genesis_time"]),
        v11_interval=int(raw["network"]["v11_interval"]),
        cache_dir=resolve(raw["paths"]["cache_dir"]),
        canonical_dir=resolve(raw["paths"]["canonical_dir"]),
        canonical_base_url=raw["canonical"]["base_url"],
    )
