"""A minimal slot-based chain: transactions compete on priority fee for a fixed compute budget per slot.

Each slot the scheduler drops expired transactions, then includes the pending ones in order of priority fee (highest
first, ties broken by submit slot then id, so the order is fully deterministic) until the next one would exceed the
compute limit. Anything left over waits for a later slot or expires.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Tx:
    """One transaction. `expiry_slot` is the last slot it may land in."""

    tx_id: int
    priority_fee: int
    compute_units: int
    submit_slot: int
    expiry_slot: int
    payload: object = None


@dataclass(frozen=True)
class Outcome:
    """What happened to a transaction: landed in `slot`, or expired after `slot`."""

    tx: Tx
    slot: int
    landed: bool


@dataclass
class Chain:
    """The scheduler. `execute` runs a landed transaction's payload and its result is kept on the outcome's record."""

    compute_limit: int
    pending: list[Tx] = field(default_factory=list)
    slot: int = 0

    def submit(self, tx: Tx) -> None:
        if tx.compute_units > self.compute_limit:
            msg = f"tx {tx.tx_id} needs {tx.compute_units} units, more than a whole slot ({self.compute_limit})"
            raise ValueError(msg)
        self.pending.append(tx)

    def produce_slot(self, execute: Callable[[Tx, int], None]) -> list[Outcome]:
        """Build the current slot, run each landed transaction through `execute` in order, then advance the slot."""
        outcomes: list[Outcome] = []
        live: list[Tx] = []
        for tx in self.pending:
            if tx.expiry_slot < self.slot:
                outcomes.append(Outcome(tx, self.slot, landed=False))
            else:
                live.append(tx)
        live.sort(key=lambda t: (-t.priority_fee, t.submit_slot, t.tx_id))
        used = 0
        waiting: list[Tx] = []
        for tx in live:
            if used + tx.compute_units <= self.compute_limit:
                used += tx.compute_units
                execute(tx, self.slot)
                outcomes.append(Outcome(tx, self.slot, landed=True))
            else:
                waiting.append(tx)
        self.pending = waiting
        self.slot += 1
        return outcomes
