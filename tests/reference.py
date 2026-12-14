"""High-precision reference for the constant-product pool, in exact rationals (`fractions.Fraction`), with no rounding."""

from __future__ import annotations

from fractions import Fraction

BPS = 10_000


def exact_out(reserve_in: int, reserve_out: int, amount_in: int, fee_bps: int) -> Fraction:
    """The exact output of a swap: the amount that keeps (x + a_eff) * (y - out) equal to x * y."""
    effective_in = Fraction(amount_in) * Fraction(BPS - fee_bps, BPS)
    return Fraction(reserve_out) * effective_in / (Fraction(reserve_in) + effective_in)
