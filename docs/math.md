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

# The concentrated-liquidity pool, derived

## Liquidity on a price range

A constant-product pool spreads its reserves over every price from zero to infinity. A concentrated position puts them
on one range `[p_a, p_b]` instead, so the same tokens give much more depth near the current price.

Write the curve in terms of liquidity `L` and the square root of the price, `s = sqrt(p)` (price is Y per X). On the
plain curve `x * y = L^2` with `p = y / x`:

    x = L / s        y = L * s

Moving the price from `s` to `s'` therefore changes the reserves by

    dx = L * (1/s' - 1/s)        dy = L * (s' - s)

Both are linear in `L` and in `s` or `1/s`. That's why the pool tracks `sqrt(p)` instead of `p`: every amount is one
product and at most one division.

A position only needs the tokens the curve uses between its own bounds `s_a < s_b`. With the pool price at `s`:

- below the range (`s <= s_a`): all X, `x = L * (1/s_a - 1/s_b)`, `y = 0`;
- inside (`s_a < s < s_b`): `x = L * (1/s - 1/s_b)`, `y = L * (s - s_a)`;
- above (`s >= s_b`): all Y, `x = 0`, `y = L * (s_b - s_a)`.

## Ticks

Range bounds sit on ticks: tick `t` is the price `1.0001^t`, so its square root is `1.0001^(t/2)`. Neighbouring ticks
differ by 0.01% in price. A position's bounds must be multiples of the tier's tick spacing (1, 10, 60 or 200 for the 1,
5, 30 and 100 bps tiers). This lab allows ticks from -100,000 to 100,000, about 4.5e-5 to 22,000.

Prices are stored as `S = sqrt(p) * 2^96`, an integer (fixed point with 96 fraction bits). To get `S` for a tick, write
`|t|` in binary. For each bit `i`, the constant `sqrt(1.0001^(2^i)) * 2^128` is computed once, exactly, with an integer
square root. The tick's root is the product of the constants for its set bits, and a negative tick takes the
reciprocal. That's 17 multiplications instead of a 100,000-th power. The test checks the result is the exact root
rounded up, to within one unit of `2^-96`, and that it strictly increases with the tick. The inverse (the tick at or
below a price) is a binary search over that increasing function.

## Amounts in integers

With `Q = 2^96` and prices `S_a < S_b`, the formulas above become one division each:

    dx = L * Q * (S_b - S_a) / (S_a * S_b)
    dy = L * (S_b - S_a) / Q

## A swap step

Between two initialized ticks the liquidity `L` is constant, so a swap moves along one plain curve. Paying `dx` of X
lowers the price. From `x = L / s`, the new X reserve is `L / s + dx`, so

    s' = L / (L / s + dx) = L * s / (L + dx * s)

Paying `dy` of Y raises it. From `y = L * s`:

    s' = s + dy / L

The output is then `dy = L * (s - s')` or `dx = L * (1/s - 1/s')`.

A swap is a loop of steps. Each step targets the next initialized tick in the direction of travel:

1. Take the fee off the remaining input: `rest = remaining * (10000 - f) / 10000`, rounded down.
2. Find the input needed to reach the target. If `rest` covers it, the step ends exactly at the target. The fee is
   then the input used times `f / (10000 - f)`, rounded up.
3. Otherwise the step spends `rest` and stops between ticks, using the price formula above. Whatever input is left,
   including rounding dust, is the fee.
4. On reaching a tick, cross it: add its net liquidity when moving up, subtract it when moving down.

## Positions and crossing ticks

Each tick stores `liquidity_net`: the liquidity that becomes active when the price crosses it upward. A position
`[lower, upper)` with liquidity `L` adds `+L` at `lower` and `-L` at `upper`. The pool's active liquidity is the sum of
`liquidity_net` over all ticks at or below the current tick. Crossing a tick upward adds its net; crossing downward
subtracts it. The pool keeps one number up to date instead of re-summing positions.

The current tick is the largest tick whose price is at or below the pool price. When a downward swap lands exactly on a
tick, it crosses it at once and the current tick becomes one below. So a position counts as active when its range
covers the price just above the pool price (when moving up) or just below it (when moving down). The tests check that
rule against every swap step.

## Fee growth

When a step charges fee `F` with active liquidity `L`, every active unit of liquidity earns `F / L`. Adding that to
each active position on every step would cost one update per position per step. Instead the pool keeps a running total
`G`, the fee per unit of liquidity earned since the start (in `2^128` fixed point, rounded down), and each tick keeps
`G_out`, the part of `G` earned on the far side of it from the current price.

When the price crosses a tick, the near side and far side swap, so `G_out` becomes `G - G_out`. A tick created below or
at the current tick starts with `G_out = G` (as if all past growth happened below it). One created above starts at 0.
Either choice works, because only differences are ever used.

For a range `[lower, upper)`:

    below = G_out(lower)       if the current tick >= lower, else G - G_out(lower)
    above = G_out(upper)       if the current tick <  upper, else G - G_out(upper)
    inside = G - below - above

A position remembers `inside` from its last update. When it's next touched (a deposit, withdrawal or collect), it's
owed `L * (inside_now - inside_then) / 2^128`, rounded down. That's its exact share of every fee since then, less
rounding under one unit per collection plus `L / 2^128` per step. The tests compare every position's fees with that
exact sum, and check that fees paid out never exceed fees taken.

## No free value, again

At a fixed price `p`, each position's holdings are worth least when the pool price is `p` itself. That's the same
argument as for the constant-product curve, applied to each range. Fees only add to what the pool holds. So, as with
the constant-product pool, no sequence of swaps gains value at the starting price, and the tests check that too. They
also check that after any swaps every position can withdraw everything and collect its fees without the pool's balance
of either token going negative.

## The simulator's starting layout

When a run uses the concentrated pool (`--pool concentrated`), it starts at the same price as the constant-product pool
would, `reserve_y / reserve_x`. Let `D = sqrt(reserve_x * reserve_y)`, the constant-product pool's liquidity. One
position covers the full tick range with `D / 2`, and four nested ranges around the price, 10, 40, 160 and 640 tick
spacings each side, add `D / 4` each. At the starting price all five are in range, so the active liquidity is
`1.5 * D`. Further out only the full-range position is left, at `D / 2`. Narrow ranges need far fewer tokens per unit of
liquidity, so at the 30 bps tier the whole layout holds about 82% of the constant-product pool's tokens. The layout is
`concentrated_pool` in `dexlab/sim.py`, and `tests/test_chain_and_sim.py` checks the liquidity at the price.

## Rounding contract for the concentrated pool

Every result is one division, rounded in the pool's favour:

| Quantity | Rounds |
|---|---|
| tokens the pool receives: a deposit, a swap's input, the input needed to reach a tick | up |
| tokens the pool pays: a withdrawal, a swap's output | down |
| the price after X in (it falls) | up: falls as little as possible |
| the price after Y in (it rises) | down: rises as little as possible |
| the fee when a step reaches its target | up |
| fee growth per unit of liquidity, and a position's fees | down |
