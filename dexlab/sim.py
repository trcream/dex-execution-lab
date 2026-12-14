"""Generated traders swapping against one pool through the chain, recording quoted against realized fills.

A trader quotes against the pool as it is when they submit, sets a minimum output from a slippage tolerance, and pays a
priority fee. The swap executes against the pool as it is when the transaction lands, which may be slots later and
after other swaps moved the price. That gap between the quote and the fill is what the lab measures.

Every landed transaction records `landing_out`, what the pool offered when it landed. A fill receives it; a
`failed_min_out` transaction was refused because it fell below the minimum. Shortfall is measured against `landing_out`
for both, so the trades the slippage limit rejected still count (see `summary`).
"""

from __future__ import annotations

import csv
import io
import json
from fractions import Fraction
from dataclasses import asdict, dataclass, fields

from dexlab.amm import ConstantProductPool, PoolError
from dexlab.chain import Chain, Outcome, Tx
from dexlab.rng import Rng

FILL_COLUMNS = [
    "tx_id",
    "trader",
    "direction",
    "amount_in",
    "submit_slot",
    "landing_slot",
    "status",
    "quoted_out",
    "min_out",
    "landing_out",
    "realized_out",
    "shortfall_bps",
    "priority_fee",
]


@dataclass(frozen=True)
class SimConfig:
    """Everything a run depends on. The same config gives the same fills, byte for byte.

    Priority fees are drawn uniformly from [0, priority_fee_max]. From `spike_start_slot` to `spike_end_slot`
    (inclusive; -1 means no spike) demand surges: traders submit with `spike_submit_chance_per_mille` and bid up to
    `spike_priority_fee_max`. With `drain_bps_per_slot` above zero, a liquidity provider withdraws that share of both
    reserves at the start of every slot. Trade sizes are a share of the pool's current reserve, or of its starting
    reserve when `size_from_start_reserves` is set, so traders keep their size while the pool thins.
    """

    seed: int
    slots: int
    traders: int
    reserve_x: int = 1_000_000_000_000
    reserve_y: int = 50_000_000_000_000
    fee_bps: int = 30
    compute_limit: int = 1_200_000
    submit_chance_per_mille: int = 300
    max_trade_bps_of_reserve: int = 50
    slippage_bps: int = 100
    ttl_slots: int = 4
    priority_fee_max: int = 10_000
    spike_start_slot: int = -1
    spike_end_slot: int = -1
    spike_submit_chance_per_mille: int = 300
    spike_priority_fee_max: int = 10_000
    drain_bps_per_slot: int = 0
    size_from_start_reserves: bool = False

    def __post_init__(self) -> None:
        if self.seed < 0 or self.slots < 0 or self.traders < 0:
            raise ValueError("seed, slots and traders must not be negative")
        for name in ("submit_chance_per_mille", "spike_submit_chance_per_mille"):
            if not 0 <= getattr(self, name) <= 1000:
                raise ValueError(f"{name} must be in [0, 1000]")
        if not 0 <= self.drain_bps_per_slot < 10_000:
            raise ValueError("drain_bps_per_slot must be in [0, 10000)")
        if self.priority_fee_max < 0 or self.spike_priority_fee_max < 0:
            raise ValueError("priority fee maxima must not be negative")

    def in_spike(self, slot: int) -> bool:
        return self.spike_start_slot <= slot <= self.spike_end_slot and self.spike_start_slot >= 0

    def to_json(self) -> str:
        """Every field, sorted, so a saved config states the whole run."""
        return json.dumps(asdict(self), indent=2, sort_keys=True) + "\n"

    @classmethod
    def from_json(cls, text: str) -> SimConfig:
        data = json.loads(text)
        unknown = set(data) - {f.name for f in fields(cls)}
        if unknown:
            raise ValueError(f"unknown config keys: {sorted(unknown)}")
        return cls(**data)


@dataclass(frozen=True)
class Order:
    trader: int
    x_to_y: bool
    amount_in: int
    quoted_out: int
    min_out: int


def run(cfg: SimConfig) -> tuple[list[dict[str, object]], ConstantProductPool]:
    """Run the simulation and return one row per transaction plus the final pool."""
    rng = Rng(cfg.seed)
    pool = ConstantProductPool(cfg.reserve_x, cfg.reserve_y, cfg.fee_bps)
    chain = Chain(compute_limit=cfg.compute_limit)
    results: dict[int, dict[str, object]] = {}
    next_id = 0

    def execute(tx: Tx, slot: int) -> None:
        order: Order = tx.payload  # type: ignore[assignment]
        row = results[tx.tx_id]
        row["landing_slot"] = slot
        offered = pool.quote_exact_in(order.amount_in, x_to_y=order.x_to_y)
        row["landing_out"] = offered
        row["shortfall_bps"] = shortfall_bps(order.quoted_out, offered)
        k_before = pool.k
        try:
            out = pool.swap_exact_in(order.amount_in, x_to_y=order.x_to_y, min_out=order.min_out)
        except PoolError:
            row["status"] = "failed_min_out"
            return
        if pool.k < k_before:
            raise AssertionError(f"tx {tx.tx_id}: a swap lowered k")
        row["status"] = "filled"
        row["realized_out"] = out

    for _ in range(cfg.slots):
        if cfg.drain_bps_per_slot:
            pool.remove_liquidity(cfg.drain_bps_per_slot)
        spike = cfg.in_spike(chain.slot)
        submit_chance = cfg.spike_submit_chance_per_mille if spike else cfg.submit_chance_per_mille
        fee_max = cfg.spike_priority_fee_max if spike else cfg.priority_fee_max
        for trader in range(cfg.traders):
            if not rng.chance(submit_chance, 1000):
                continue
            x_to_y = rng.chance(1, 2)
            if cfg.size_from_start_reserves:
                reserve_in = cfg.reserve_x if x_to_y else cfg.reserve_y
            else:
                reserve_in = pool.reserve_x if x_to_y else pool.reserve_y
            amount_in = rng.between(1, max(1, reserve_in * cfg.max_trade_bps_of_reserve // 10_000))
            quoted = pool.quote_exact_in(amount_in, x_to_y=x_to_y)
            min_out = quoted * (10_000 - cfg.slippage_bps) // 10_000
            order = Order(trader, x_to_y, amount_in, quoted, min_out)
            tx = Tx(
                tx_id=next_id,
                priority_fee=rng.between(0, fee_max),
                compute_units=rng.between(60_000, 160_000),
                submit_slot=chain.slot,
                expiry_slot=chain.slot + cfg.ttl_slots,
                payload=order,
            )
            results[next_id] = {
                "tx_id": next_id,
                "trader": trader,
                "direction": "x_to_y" if x_to_y else "y_to_x",
                "amount_in": amount_in,
                "submit_slot": chain.slot,
                "landing_slot": "",
                "status": "pending",
                "quoted_out": quoted,
                "min_out": min_out,
                "landing_out": "",
                "realized_out": "",
                "shortfall_bps": "",
                "priority_fee": tx.priority_fee,
            }
            chain.submit(tx)
            next_id += 1
        _record_expiries(chain.produce_slot(execute), results)
    return [results[i] for i in sorted(results)], pool


def shortfall_bps(quoted: int, got: int) -> int:
    """How far `got` fell below `quoted`, in basis points of the quote, rounded half to even (exact, no float).

    Positive is worse than quoted; negative means the pool moved in the trader's favour. A zero quote gives 0.
    """
    if quoted == 0:
        return 0
    return round(Fraction((quoted - got) * 10_000, quoted))


def _mean(values: list[int]) -> float | None:
    return round(sum(values) / len(values), 3) if values else None


def _record_expiries(outcomes: list[Outcome], results: dict[int, dict[str, object]]) -> None:
    for outcome in outcomes:
        if not outcome.landed:
            results[outcome.tx.tx_id]["status"] = "expired"


def fills_csv(rows: list[dict[str, object]]) -> str:
    """Return the rows as CSV text with a fixed column order and Unix newlines."""
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=FILL_COLUMNS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue()


def summary(rows: list[dict[str, object]], pool: ConstantProductPool, start_k: int) -> dict[str, object]:
    """Return counts by status, landing delay, shortfall and the growth of k.

    `k_never_fell` compares the end with the start, so it is false when liquidity was withdrawn; swaps alone never
    lower k (the run checks that on every fill). Shortfall is reported twice. `mean_shortfall_bps_filled` covers fills only, which flatters the result: the trades
    whose price moved most against them failed their minimum and drop out. `mean_shortfall_bps_landed` also counts each
    `failed_min_out` trade at what the pool offered it when it landed, so it shows what traders actually faced.
    """
    counts: dict[str, int] = {}
    for row in rows:
        counts[str(row["status"])] = counts.get(str(row["status"]), 0) + 1
    filled = [r for r in rows if r["status"] == "filled"]
    landed = [r for r in rows if r["status"] in ("filled", "failed_min_out")]
    return {
        "transactions": len(rows),
        "by_status": dict(sorted(counts.items())),
        "mean_landing_delay_slots": _mean([int(r["landing_slot"]) - int(r["submit_slot"]) for r in landed]),
        "mean_shortfall_bps_filled": _mean([int(r["shortfall_bps"]) for r in filled]),
        "mean_shortfall_bps_landed": _mean([int(r["shortfall_bps"]) for r in landed]),
        "k_start": start_k,
        "k_end": pool.k,
        "k_never_fell": pool.k >= start_k,
        "reserve_x_end": pool.reserve_x,
        "reserve_y_end": pool.reserve_y,
    }
