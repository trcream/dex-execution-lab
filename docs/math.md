# The constant-product pool, derived

## The invariant

The pool holds two reserves, `x` and `y`. Without fees, a swap must leave their product unchanged:

    x * y = k

## A swap with no fee

A trader pays `a` of X and receives `o` of Y. After the swap the reserves are `x + a` and `y - o`, and the product must
still be `k`:

    (x + a) * (y - o) = x * y

Solving for `o`:

    y - o = x * y / (x + a)
    o = y - x * y / (x + a)
    o = y * a / (x + a)

So the output grows with `a` but never reaches `y`: the pool can't be emptied.

## Adding a fee

With a fee of `f` basis points, only part of the input moves the price. The effective input is:

    a_eff = a * (10000 - f) / 10000

The output uses `a_eff` in the formula above:

    o = y * a_eff / (x + a_eff)

The whole input `a`, fee included, is added to the X reserve. So after the swap:

    (x + a) * (y - o) >= (x + a_eff) * (y - o) = x * y

Because `a >= a_eff`, `k` never falls, and with a nonzero fee it grows. That growth is the fee earned by liquidity.

A pool is created with one of four fee tiers: `f` = 1, 5, 30 or 100 basis points. For the same reserves and input, a
higher `f` means a smaller `a_eff` and so a smaller output: `o` falls as `f` rises, because `y * a_eff / (x + a_eff)`
grows with `a_eff`.

## Doing it in integers

Token amounts are whole numbers of the smallest unit, so the output has to be an integer. To avoid rounding twice, both
the numerator and the denominator are multiplied by 10000 before the one division:

    o = floor( y * a * (10000 - f) / (x * 10000 + a * (10000 - f)) )

Rounding down is in the pool's favour: the trader gets at most the exact answer, and at most one unit less. Rounding the
fee or the effective input separately first could round in the trader's favour, so the code never does that.

## Exact output: how much to pay for a given amount

Sometimes the trader fixes the output `o` and asks for the input. Solve the fee-free curve for the effective input:

    (x + a_eff) * (y - o) = x * y
    a_eff = x * o / (y - o)

then undo the fee, since `a_eff = a * (10000 - f) / 10000`:

    a = x * o * 10000 / ((y - o) * (10000 - f))

`o` must be below `y`: as `o` approaches `y` the price goes to infinity, so the curve never gives up a whole reserve.
In integers this is one division, rounded up:

    a = ceil( x * o * 10000 / ((y - o) * (10000 - f)) )

The exact-input output grows with the input, so this `a` is the smallest whole input whose exact-input quote reaches
`o`, and one unit less falls short.

## The rounding contract

Every quote and swap rounds once, at the end, in the pool's favour:

| Operation | Trader fixes | Pool computes | Rounds | Error against the exact answer |
|---|---|---|---|---|
| `quote_exact_in`, `swap_exact_in` | input `a` | output `o` | down | `0 <= exact - o < 1` |
| `quote_exact_out`, `swap_exact_out` | output `o` | input `a` | up | `0 <= a - exact < 1` |

So a trader never receives more than the curve gives, and never pays less than it asks. Rounding the fee, the effective
input or any partial product separately could round in the trader's favour, so the code never does.

## No free value

Claim: whatever sequence of swaps a trader runs against one pool, their net change in tokens, valued at the pool's
starting price, is never positive.

Let the pool start at `(x0, y0)` with `k0 = x0 * y0` and price `p = y0 / x0` (Y per X). Every swap leaves `k` no lower
(the fee stays in, and every rounding favours the pool), so the pool ends at some `(x1, y1)` with `x1 * y1 >= k0`.

Value a pool's holdings at the fixed price `p`: `V(x, y) = p * x + y`. On a curve `x * y = k`, `V` is smallest where the
curve's slope equals `-p`, and that minimum is `2 * sqrt(k * p)` (by AM-GM: `p * x + y >= 2 * sqrt(p * x * y)`). The
starting point is exactly that point on its own curve, since `p * x0 = y0`, so `V(x0, y0) = 2 * sqrt(k0 * p)`. Then

    V(x1, y1) >= 2 * sqrt(x1 * y1 * p) >= 2 * sqrt(k0 * p) = V(x0, y0)

The pool's holdings are worth no less at the starting price, so the trader's net change `(dx, dy) = (x0 - x1, y0 - y1)`
is worth no more than zero: `p * dx + dy <= 0`, or in integers, `dx * y0 + dy * x0 <= 0`. In particular a trader can
never end with more of one token and no less of the other.

Valued at the final price instead, a trader can come out ahead: moving the price and holding the other token is worth
more at the new price. That's why the claim fixes the starting price.

## Measuring shortfall

A trader is quoted `q` when they submit and offered `o` when the transaction lands. The shortfall in basis points is

    shortfall = (q - o) * 10000 / q

computed as an exact fraction and rounded half to even to a whole basis point. Rounding down instead would shift every
negative shortfall one point further from zero, so the mean would lean toward the trader. The offer `o` is recorded for
every landed transaction, including those refused for falling below their minimum output, so the average over all
landed transactions isn't flattered by dropping the worst ones.

## What the tests check

- The output equals the exact rational answer rounded down: `0 <= exact - o < 1` (`tests/test_cpmm.py`, against
  `tests/reference.py`, which uses `fractions.Fraction`).
- The exact-output input equals the exact answer rounded up, and is the smallest input that reaches the output.
- `k` never decreases over thousands of random swaps.
- A round trip (X to Y, then all of that Y back to X) never returns more X than was paid.
- Shortfall rounds half to even (`tests/test_chain_and_sim.py`), and failed trades count in the landed mean.
- No sequence of swaps (either direction, exact input or output, any tier) gains value at the starting price
  (`tests/test_no_free_value.py`): a seeded loop always, plus a hypothesis search when hypothesis is installed.
